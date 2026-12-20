"""Day 2: ingest metadata, ASR text and keyframe paths into SQLite.

Only the Python standard library and Pillow-free logic are used here.  Existing
human annotations (gt_clickbait / gt_ai_slop / gt_reason) are never overwritten
once present.
"""

from __future__ import annotations

import csv
import io
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = PROJECT_ROOT / "data"
DB_PATH = DATA_DIR / "governance.db"
RAW_ASR_DIR = DATA_DIR / "raw_asr"
KEYFRAMES_DIR = DATA_DIR / "keyframes"
RAW_VIDEOS_DIR = DATA_DIR / "raw_videos"
METADATA_PATH = DATA_DIR / "metadata.csv"
TEMPLATE_PATH = DATA_DIR / "metadata_template.csv"

KEYFRAME_FILENAMES = (
    "cover.jpg",
    "frame_01.jpg",
    "frame_02.jpg",
    "frame_03.jpg",
    "frame_04.jpg",
    "frame_05.jpg",
)

METADATA_HEADER = (
    "video_id",
    "vertical",
    "platform",
    "source_url",
    "title",
    "sample_group",
    "gt_clickbait",
    "gt_ai_slop",
    "gt_reason",
)

SAMPLE_METADATA_ROW = {
    "video_id": "sample_0001",
    "vertical": "tech_digital",
    "platform": "douyin",
    "source_url": "https://example.com/video/sample_0001",
    "title": "示例视频标题（请替换为真实标题）",
    "sample_group": "normal",
    "gt_clickbait": "0",
    "gt_ai_slop": "0",
    "gt_reason": "示例标注说明（请替换或删除本行）",
}

YELLOW = "\033[33m"
RESET = "\033[0m"


_TRANSCRIPT_MARKER_RE = re.compile(r"文字记录\s*[:：]")
_TIMESTAMP = r"\d{1,2}:\d{2}(?::\d{2})?(?:[.,]\d{1,3})?"
_TIMESTAMP_RANGE = rf"{_TIMESTAMP}\s*[-–—~～至]\s*{_TIMESTAMP}"
_LONE_TIMESTAMP_LINE_RE = re.compile(
    rf"^(?:\[\s*(?:{_TIMESTAMP_RANGE}|{_TIMESTAMP})\s*\]"
    rf"|【\s*(?:{_TIMESTAMP_RANGE}|{_TIMESTAMP})\s*】"
    rf"|(?:{_TIMESTAMP_RANGE}|{_TIMESTAMP}))$"
)
_LONE_SPEAKER_LINE_RE = re.compile(
    r"^(?:(?:说话人|发言人)\s*\d*|Speaker\s*\d*)\s*[:：]?$",
    re.IGNORECASE,
)
_SPEAKER_TIME_LINE_RE = re.compile(
    rf"^(?:(?:说话人|发言人)\s*\d*|Speaker\s*\d*)\s*[:：]?\s*"
    rf"[\[【]?\s*(?:{_TIMESTAMP_RANGE}|{_TIMESTAMP})\s*[\]】]?$",
    re.IGNORECASE,
)


UPSERT_SQL = """
INSERT INTO videos_dataset (
    video_id,
    vertical,
    platform,
    source_url,
    title,
    duration_sec,
    asr_text,
    keyframe_paths,
    sample_group,
    gt_clickbait,
    gt_ai_slop,
    gt_reason
) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
ON CONFLICT(video_id) DO UPDATE SET
    vertical = excluded.vertical,
    platform = excluded.platform,
    source_url = excluded.source_url,
    title = excluded.title,
    duration_sec = COALESCE(excluded.duration_sec, videos_dataset.duration_sec),
    asr_text = excluded.asr_text,
    keyframe_paths = excluded.keyframe_paths,
    sample_group = excluded.sample_group,
    gt_clickbait = CASE
        WHEN videos_dataset.gt_clickbait IS NULL
             OR TRIM(CAST(videos_dataset.gt_clickbait AS TEXT)) = ''
        THEN COALESCE(excluded.gt_clickbait, videos_dataset.gt_clickbait)
        ELSE videos_dataset.gt_clickbait
    END,
    gt_ai_slop = CASE
        WHEN videos_dataset.gt_ai_slop IS NULL
             OR TRIM(CAST(videos_dataset.gt_ai_slop AS TEXT)) = ''
        THEN COALESCE(excluded.gt_ai_slop, videos_dataset.gt_ai_slop)
        ELSE videos_dataset.gt_ai_slop
    END,
    gt_reason = CASE
        WHEN videos_dataset.gt_reason IS NULL
             OR TRIM(videos_dataset.gt_reason) = ''
        THEN COALESCE(excluded.gt_reason, videos_dataset.gt_reason)
        ELSE videos_dataset.gt_reason
    END
"""


def configure_utf8_output() -> None:
    """Make Windows console output UTF-8 without failing on unsupported streams."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except (AttributeError, OSError, ValueError):
            pass


def warn(message: str) -> None:
    print(f"{YELLOW}[WARNING]{RESET} {message}")


def find_binary(name: str) -> str | None:
    """Find ffmpeg/ffprobe, including winget's Links directory."""
    found = shutil.which(name)
    if found:
        return found

    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data:
        winget_candidate = (
            Path(local_app_data) / "Microsoft" / "WinGet" / "Links" / f"{name}.exe"
        )
        if winget_candidate.is_file():
            return str(winget_candidate)
    return None


def ensure_raw_asr_dir(asr_dir: Path | None = None) -> Path:
    directory = RAW_ASR_DIR if asr_dir is None else Path(asr_dir)
    directory.mkdir(parents=True, exist_ok=True)
    return directory


def ensure_metadata_template(template_path: Path | None = None) -> bool:
    """Create the UTF-8-SIG template once; never overwrite user edits."""
    path = TEMPLATE_PATH if template_path is None else Path(template_path)
    if path.exists():
        return False

    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=METADATA_HEADER)
        writer.writeheader()
        writer.writerow(SAMPLE_METADATA_ROW)
    return True


def read_metadata_csv(path: Path) -> list[dict[str, str]]:
    """Read metadata.csv as utf-8-sig, falling back to GBK on decode errors."""
    try:
        text = path.read_text(encoding="utf-8-sig")
    except UnicodeDecodeError:
        text = path.read_text(encoding="gbk")

    reader = csv.DictReader(io.StringIO(text, newline=""))
    records: list[dict[str, str]] = []
    for raw_row in reader:
        row: dict[str, str] = {}
        for key, value in raw_row.items():
            if key is None:
                continue
            row[key.strip()] = (value or "").strip()
        records.append(row)
    return records


def read_asr_file(path: Path) -> str:
    """Read an ASR txt file with utf-8 -> utf-8-sig -> gbk fallback."""
    path = Path(path)
    last_error: UnicodeDecodeError | None = None
    text = ""
    for encoding in ("utf-8", "utf-8-sig", "gbk"):
        try:
            text = path.read_text(encoding=encoding)
            break
        except UnicodeDecodeError as exc:
            last_error = exc
    else:
        if last_error is not None:
            raise last_error
        raise UnicodeDecodeError("utf-8", b"", 0, 1, "无法解码 ASR 文件")
    return text.lstrip("\ufeff")


def parse_and_clean_asr(text: str) -> tuple[str, bool]:
    """Parse transcript body and return (cleaned_text, has_transcript_marker).

    Everything up to and including the ``文字记录:`` marker is discarded so that
    dates, durations and auto-generated keyword blocks do not enter the body.
    Remaining body lines only have surrounding whitespace stripped; internal
    Chinese/English spaces and natural line breaks are preserved.
    """
    if not text:
        return "", False

    normalized = (
        text.replace("\r\n", "\n")
        .replace("\r", "\n")
        .replace("\ufeff", "")
    )

    marker = _TRANSCRIPT_MARKER_RE.search(normalized)
    if marker is None:
        has_transcript_marker = False
        body = normalized
    else:
        has_transcript_marker = True
        body = normalized[marker.end():]

    cleaned_lines: list[str] = []
    for raw_line in body.split("\n"):
        line = raw_line.strip()
        if not line:
            continue
        if _SPEAKER_TIME_LINE_RE.fullmatch(line):
            continue
        if _LONE_TIMESTAMP_LINE_RE.fullmatch(line):
            continue
        if _LONE_SPEAKER_LINE_RE.fullmatch(line):
            continue
        cleaned_lines.append(line)

    return "\n".join(cleaned_lines), has_transcript_marker


def clean_asr_text(text: str) -> str:
    """Return only the cleaned transcript text from *text*."""
    return parse_and_clean_asr(text)[0]


def probe_duration(ffprobe: str, video_path: Path) -> float:
    """Return the exact duration in seconds using ffprobe JSON output."""
    command = [
        ffprobe,
        "-v",
        "error",
        "-show_entries",
        "format=duration:stream=duration",
        "-of",
        "json",
        str(video_path),
    ]
    result = subprocess.run(
        command,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
        check=False,
    )
    if result.returncode != 0:
        detail = result.stderr.strip() or f"ffprobe 退出码 {result.returncode}"
        raise RuntimeError(detail)

    try:
        payload = json.loads(result.stdout or "{}")
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"无法解析 ffprobe 输出：{exc}") from exc

    candidates: list[object] = []
    format_info = payload.get("format")
    if isinstance(format_info, dict):
        candidates.append(format_info.get("duration"))
    streams = payload.get("streams")
    if isinstance(streams, list):
        candidates.extend(
            stream.get("duration")
            for stream in streams
            if isinstance(stream, dict)
        )

    for candidate in candidates:
        if candidate in (None, "", "N/A"):
            continue
        try:
            duration = float(candidate)
        except (TypeError, ValueError):
            continue
        if duration > 0:
            return duration

    raise RuntimeError("ffprobe 未返回有效视频时长")


def parse_gt_value(value: str, field_name: str) -> int | None:
    """Parse a 0/1 CSV annotation; empty stays NULL."""
    text = (value or "").strip()
    if not text:
        return None

    lowered = text.casefold()
    if lowered in {"0", "false", "no", "n", "否", "正常"}:
        return 0
    if lowered in {"1", "true", "yes", "y", "是", "违规"}:
        return 1

    try:
        number = float(text)
    except ValueError:
        number = None
    if number in (0.0, 1.0):
        return int(number)

    warn(f"{field_name} 的值 {text!r} 不是 0/1，已按空值处理。")
    return None


def build_keyframe_paths(
    video_id: str,
    *,
    root: Path | None = None,
    keyframes_dir: Path | None = None,
) -> str:
    """Serialize the six fixed relative POSIX paths in cover..frame_05 order."""
    project_root = PROJECT_ROOT if root is None else Path(root)
    frames_root = KEYFRAMES_DIR if keyframes_dir is None else Path(keyframes_dir)

    paths: list[str] = []
    for filename in KEYFRAME_FILENAMES:
        absolute = frames_root / video_id / filename
        if not (absolute.is_file() and absolute.stat().st_size > 0):
            continue
        try:
            relative = absolute.relative_to(project_root)
        except ValueError:
            relative = Path("data") / "keyframes" / video_id / filename
        paths.append(relative.as_posix())
    return json.dumps(paths, ensure_ascii=False)


def count_valid_keyframes(video_id: str, keyframes_dir: Path | None = None) -> int:
    frames_root = KEYFRAMES_DIR if keyframes_dir is None else Path(keyframes_dir)
    count = 0
    for filename in KEYFRAME_FILENAMES:
        path = frames_root / video_id / filename
        if path.is_file() and path.stat().st_size > 0:
            count += 1
    return count


def upsert_video(conn: sqlite3.Connection, record: dict[str, object]) -> None:
    """Insert or update a video while preserving existing ground-truth labels."""
    conn.execute(
        UPSERT_SQL,
        (
            record["video_id"],
            record.get("vertical") or "tech_digital",
            record.get("platform"),
            record.get("source_url"),
            record.get("title") or record["video_id"],
            record.get("duration_sec"),
            record.get("asr_text") or "",
            record.get("keyframe_paths") or "[]",
            record.get("sample_group"),
            record.get("gt_clickbait"),
            record.get("gt_ai_slop"),
            record.get("gt_reason"),
        ),
    )


def _format_video_ids(video_ids: list[str]) -> str:
    unique = sorted(set(video_ids))
    return "、".join(unique) if unique else "无"


def run_asr_format_acceptance(asr_dir: Path | None = None) -> None:
    """Inspect every raw ASR txt file and print format warnings."""
    directory = RAW_ASR_DIR if asr_dir is None else Path(asr_dir)
    print("\n" + "=" * 50)
    print("ASR 自动格式验收")
    if not directory.is_dir():
        print(f"未找到 ASR 目录：{directory}")
        return

    asr_files = sorted(
        (
            path
            for path in directory.iterdir()
            if path.is_file() and path.suffix.casefold() == ".txt"
        ),
        key=lambda path: path.name,
    )
    if not asr_files:
        print(f"未在 {directory} 找到 *.txt 文件。")
        return

    for path in asr_files:
        video_id = path.stem
        try:
            cleaned, has_transcript_marker = parse_and_clean_asr(
                read_asr_file(path)
            )
        except (UnicodeDecodeError, OSError) as exc:
            warn(f"{video_id}：读取 ASR 文件失败：{exc}")
            continue

        char_count = len(re.sub(r"\s+", "", cleaned))
        marker_text = "有" if has_transcript_marker else "无"
        print(
            f"[ASR] {video_id}：清洗后 {char_count} 字"
            f"（文字记录标记：{marker_text}）"
        )

        if not has_transcript_marker:
            warn(f"{video_id}：缺失“文字记录:”/“文字记录：”标记。")
        if char_count < 50:
            warn(
                f"{video_id}：清洗后字数 {char_count} < 50，"
                "疑似纯 BGM 无口播。"
            )
        residual_terms = [
            term for term in ("关键词", "说话人") if term in cleaned
        ]
        if residual_terms:
            warn(
                f"{video_id}：清洗后仍残留 {'、'.join(residual_terms)} 字样。"
            )


def print_asr_manual_check(
    db_path: Path | None = None,
    video_ids: tuple[str, ...] = ("H_001", "V_001"),
) -> None:
    """Print selected cleaned ASR texts from the database for visual review."""
    path = DB_PATH if db_path is None else Path(db_path)
    print("\n" + "=" * 50)
    print("入库后 ASR 肉眼终验")
    if not path.is_file():
        print(f"未找到数据库：{path}")
        return

    conn = sqlite3.connect(path)
    try:
        for video_id in video_ids:
            row = conn.execute(
                "SELECT asr_text FROM videos_dataset WHERE video_id = ?",
                (video_id,),
            ).fetchone()
            if row is None:
                print(f"\n----- {video_id}：未找到该视频记录 -----")
                continue
            asr_text = row[0] or ""
            char_count = len(re.sub(r"\s+", "", asr_text))
            print(
                f"\n----- {video_id}（清洗后 ASR，共 {char_count} 字）-----"
            )
            print(asr_text if asr_text else "（空）")
            print(f"----- {video_id} 结束 -----")
    except sqlite3.Error as exc:
        print(f"读取数据库失败：{exc}", file=sys.stderr)
    finally:
        conn.close()


def main() -> int:
    configure_utf8_output()

    raw_asr_dir = ensure_raw_asr_dir(RAW_ASR_DIR)
    if ensure_metadata_template(TEMPLATE_PATH):
        print(f"已生成元数据模板：{TEMPLATE_PATH}")
    else:
        print(f"元数据模板已存在，保留现有内容：{TEMPLATE_PATH}")

    run_asr_format_acceptance(raw_asr_dir)

    if not METADATA_PATH.is_file():
        print(f"\n未找到 {METADATA_PATH}。")
        print(
            f"请参考模板 {TEMPLATE_PATH}，复制为 metadata.csv 并填写后重新运行。"
        )
        return 0

    try:
        records = read_metadata_csv(METADATA_PATH)
    except UnicodeDecodeError as exc:
        print(
            f"错误：无法以 UTF-8-SIG 或 GBK 解码 {METADATA_PATH}：{exc}",
            file=sys.stderr,
        )
        return 1
    except OSError as exc:
        print(f"错误：读取 {METADATA_PATH} 失败：{exc}", file=sys.stderr)
        return 1

    if not records:
        print(f"{METADATA_PATH} 没有数据行，无需入库。")
        return 0

    if not DB_PATH.is_file():
        print(
            f"错误：数据库不存在：{DB_PATH}\n"
            "请先运行 scripts/init_db.py 初始化数据库。",
            file=sys.stderr,
        )
        return 1

    ffprobe = find_binary("ffprobe")
    if ffprobe is None:
        warn("未找到 ffprobe，存在 mp4 时 duration_sec 将写入 NULL。")

    success_count = 0
    failed_count = 0
    missing_asr: list[str] = []
    missing_keyframes: list[str] = []
    ingested_ids: list[str] = []

    conn = sqlite3.connect(DB_PATH)
    try:
        try:
            conn.execute("SELECT 1 FROM videos_dataset LIMIT 1").fetchone()
        except sqlite3.OperationalError as exc:
            print(
                f"错误：videos_dataset 表不可用，请先运行 scripts/init_db.py：{exc}",
                file=sys.stderr,
            )
            return 1

        for row in records:
            video_id = (row.get("video_id") or "").strip()
            if not video_id:
                warn("跳过 video_id 为空的记录。")
                continue

            asr_path = raw_asr_dir / f"{video_id}.txt"
            if asr_path.is_file():
                try:
                    asr_text = clean_asr_text(read_asr_file(asr_path))
                except (UnicodeDecodeError, OSError) as exc:
                    warn(f"{video_id}：读取 ASR 文件失败：{exc}")
                    asr_text = ""
            else:
                warn(
                    f"{video_id}：未找到 ASR 文件 {asr_path}，"
                    "asr_text 暂存为空字符串。"
                )
                asr_text = ""
                missing_asr.append(video_id)

            keyframe_count = count_valid_keyframes(video_id, KEYFRAMES_DIR)
            if keyframe_count < len(KEYFRAME_FILENAMES):
                missing_keyframes.append(video_id)
                warn(
                    f"{video_id}：关键帧不足 6 张"
                    f"（当前 {keyframe_count} 张）。"
                )

            duration_sec: float | None = None
            video_path = RAW_VIDEOS_DIR / f"{video_id}.mp4"
            if video_path.is_file() and ffprobe is not None:
                try:
                    duration_sec = probe_duration(ffprobe, video_path)
                except Exception as exc:
                    warn(f"{video_id}：ffprobe 获取时长失败：{exc}")
            elif video_path.is_file() and ffprobe is None:
                warn(f"{video_id}：存在视频但缺少 ffprobe，duration_sec 写入 NULL。")

            record = {
                "video_id": video_id,
                "vertical": row.get("vertical") or "tech_digital",
                "platform": row.get("platform") or None,
                "source_url": row.get("source_url") or None,
                "title": row.get("title") or video_id,
                "duration_sec": duration_sec,
                "asr_text": asr_text,
                "keyframe_paths": build_keyframe_paths(video_id),
                "sample_group": row.get("sample_group") or None,
                "gt_clickbait": parse_gt_value(
                    row.get("gt_clickbait", ""), "gt_clickbait"
                ),
                "gt_ai_slop": parse_gt_value(
                    row.get("gt_ai_slop", ""), "gt_ai_slop"
                ),
                "gt_reason": row.get("gt_reason") or None,
            }

            try:
                upsert_video(conn, record)
            except sqlite3.Error as exc:
                warn(f"{video_id}：写入数据库失败：{exc}")
                failed_count += 1
                continue

            success_count += 1
            if video_id not in ingested_ids:
                ingested_ids.append(video_id)

        conn.commit()
    except sqlite3.Error as exc:
        conn.rollback()
        print(f"错误：数据库操作失败：{exc}", file=sys.stderr)
        return 1
    finally:
        conn.close()

    image_sizes: list[int] = []
    for video_id in ingested_ids:
        for filename in KEYFRAME_FILENAMES:
            path = KEYFRAMES_DIR / video_id / filename
            if path.is_file() and path.stat().st_size > 0:
                image_sizes.append(path.stat().st_size)
    average_kb = (
        sum(image_sizes) / len(image_sizes) / 1024 if image_sizes else 0.0
    )

    print("\n" + "=" * 50)
    print("入库汇总")
    print(f"成功入库条数：{success_count}")
    print(f"缺失 ASR 的 video_id：{_format_video_ids(missing_asr)}")
    print(
        "缺失关键帧（不足 6 张）的 video_id："
        f"{_format_video_ids(missing_keyframes)}"
    )
    if image_sizes:
        print(
            f"平均单张图片大小：{average_kb:.2f} KB"
            f"（共 {len(image_sizes)} 张）"
        )
    else:
        print("平均单张图片大小：0.00 KB（未找到关键帧图片）")
    if failed_count:
        print(f"写入失败条数：{failed_count}")
    print_asr_manual_check(DB_PATH)
    return 0 if failed_count == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
