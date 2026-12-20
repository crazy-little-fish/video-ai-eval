#!/usr/bin/env python3
"""B 站极速采集脚本。

依赖仅限 Python 标准库、yt-dlp 与 Pillow。
"""
from __future__ import annotations

import argparse
import csv
import io
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from PIL import Image

SCRIPT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPT_DIR.parent
DATA_DIR = PROJECT_ROOT / "data"
TODO_PATH = DATA_DIR / "todo_bilibili.csv"
METADATA_PATH = DATA_DIR / "metadata.csv"
RAW_VIDEOS_DIR = DATA_DIR / "raw_videos"

TODO_HEADER = ["sample_group", "source_url"]
METADATA_FIELDS = ["video_id", "title", "sample_group", "platform", "source_url"]

MIN_DURATION = 30.0
MAX_DURATION = 150.0
YELLOW_SKIP = "\033[33m[SKIP-DURATION]\033[0m"

# 仅前缀 bv 忽略大小写，后续 Base58 字符严格区分大小写。
BV_PATTERN = re.compile(
    r"(?<![0-9A-Za-z])(?i:bv)(?P<id>[1-9A-HJ-NP-Za-km-z]{10})(?![0-9A-Za-z])"
)
VID_PATTERN = re.compile(r"VID_(\d+)")


@dataclass(frozen=True)
class ProjectPaths:
    project_root: Path
    data_dir: Path
    todo_path: Path
    metadata_path: Path
    raw_videos_dir: Path
    cookies_path: Path


@dataclass
class CollectResult:
    added: int = 0
    dedup_skipped: int = 0
    duration_skipped: int = 0
    failures: list[tuple[str, str]] = field(default_factory=list)


def configure_console() -> None:
    """Windows 控制台安全地切换到 UTF-8。"""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except (AttributeError, OSError, ValueError):
            pass


def build_paths(
    project_root: Path | None = None,
    cookies_file: str | Path | None = None,
) -> ProjectPaths:
    root = (Path(project_root) if project_root is not None else PROJECT_ROOT).resolve()
    data_dir = root / "data"
    if cookies_file is None:
        cookies_path = root / "cookies.txt"
    else:
        candidate = Path(cookies_file).expanduser()
        cookies_path = (
            candidate if candidate.is_absolute() else (Path.cwd() / candidate)
        )
    return ProjectPaths(
        project_root=root,
        data_dir=data_dir,
        todo_path=data_dir / "todo_bilibili.csv",
        metadata_path=data_dir / "metadata.csv",
        raw_videos_dir=data_dir / "raw_videos",
        cookies_path=cookies_path,
    )


def read_text_fallback(path: Path) -> str:
    """优先 UTF-8-SIG，解码失败时回退 GBK。"""
    raw = path.read_bytes()
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return raw.decode("gbk")


def _is_ignorable_todo_line(line: str) -> bool:
    stripped = line.strip()
    return not stripped or stripped.startswith("#")


def load_todo_items(todo_path: Path) -> tuple[list[tuple[str, str]], list[str]]:
    """读取 todo CSV，返回有效条目与无效条目说明。"""
    if not todo_path.is_file():
        raise FileNotFoundError(f"找不到 todo 文件: {todo_path}")
    text = read_text_fallback(todo_path)
    items: list[tuple[str, str]] = []
    invalid_items: list[str] = []
    for line_no, line in enumerate(text.splitlines(), start=1):
        if _is_ignorable_todo_line(line):
            continue
        try:
            parsed = next(csv.reader([line]))
        except csv.Error as exc:
            message = f"第 {line_no} 行 CSV 解析失败: {exc}"
            print(f"WARNING: {message}")
            invalid_items.append(message)
            continue
        sample_group = parsed[0].strip() if len(parsed) >= 1 else ""
        source_url = parsed[1].strip() if len(parsed) >= 2 else ""
        if sample_group == TODO_HEADER[0] and source_url == TODO_HEADER[1]:
            continue
        if not sample_group or not source_url:
            message = (
                f"第 {line_no} 行缺少 sample_group 或 source_url，已跳过: "
                f"{line.strip()}"
            )
            print(f"WARNING: {message}")
            invalid_items.append(message)
            continue
        items.append((sample_group, source_url))
    return items, invalid_items


def canonicalize_url(url: str) -> str:
    """无 BV 号时，去除查询参数、片段与尾部斜杠。"""
    parts = urlsplit(url.strip())
    scheme = parts.scheme.lower()
    netloc = parts.netloc.lower()
    path = parts.path.rstrip("/")
    return urlunsplit((scheme, netloc, path, "", ""))


def dedup_key(url: str) -> str:
    """提取规范 BV 号；不存在时回退到规范 URL。"""
    raw = url.strip()
    match = BV_PATTERN.search(raw)
    if match:
        return "BV" + match.group("id")
    return canonicalize_url(raw)


def _read_metadata_table(metadata_path: Path) -> tuple[list[str], list[list[str]]]:
    if not metadata_path.is_file():
        return [], []
    text = read_text_fallback(metadata_path)
    if not text.strip():
        return [], []
    reader = csv.reader(io.StringIO(text))
    rows = [row for row in reader if any(cell.strip() for cell in row)]
    if not rows:
        return [], []
    header = [cell.strip() for cell in rows[0]]
    return header, rows[1:]


def _column_index(
    header: list[str], name: str, default: int | None = None
) -> int | None:
    for index, column in enumerate(header):
        if column == name:
            return index
    return default


def existing_dedup_keys(metadata_path: Path) -> set[str]:
    header, rows = _read_metadata_table(metadata_path)
    if not header:
        return set()
    url_index = _column_index(header, "source_url")
    if url_index is None:
        return set()
    keys: set[str] = set()
    for row in rows:
        if url_index >= len(row):
            continue
        url = row[url_index].strip()
        if url:
            keys.add(dedup_key(url))
    return keys


def allocate_video_id(metadata_path: Path, raw_videos_dir: Path) -> str:
    header, rows = _read_metadata_table(metadata_path)
    max_number = 0
    if header:
        id_index = _column_index(header, "video_id", default=0)
        if id_index is not None:
            for row in rows:
                if id_index >= len(row):
                    continue
                for match in VID_PATTERN.finditer(row[id_index]):
                    max_number = max(max_number, int(match.group(1)))
    number = max_number + 1
    while (raw_videos_dir / f"VID_{number:03d}.mp4").exists():
        number += 1
    return f"VID_{number:03d}"


def resolve_cookies_path(cookies_path: Path | None) -> Path | None:
    """仅检查 cookies 文件是否存在，不读取内容。"""
    if cookies_path is not None and cookies_path.is_file():
        return cookies_path
    return None


def find_ffmpeg() -> str | None:
    found = shutil.which("ffmpeg")
    if found:
        return found
    local_app_data = os.environ.get("LOCALAPPDATA")
    if not local_app_data:
        return None
    fallback = (
        Path(local_app_data)
        / "Microsoft"
        / "WinGet"
        / "Links"
        / "ffmpeg.exe"
    )
    if fallback.is_file():
        return str(fallback)
    return None


def run_ytdlp(args: list[str]) -> subprocess.CompletedProcess[str]:
    command = [sys.executable, "-m", "yt_dlp", *args]
    return subprocess.run(
        command,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )


def extract_error(stderr: str | None, fallback: str) -> str:
    if stderr:
        lines = [line.strip() for line in stderr.splitlines() if line.strip()]
        for line in lines:
            marker = line.find("ERROR:")
            if marker != -1:
                return line[marker:].strip()
        if lines:
            return lines[-1]
    return fallback


def precheck_video(
    source_url: str, cookies_path: Path | None
) -> dict[str, Any]:
    args = ["--dump-json", "--no-playlist", "--skip-download"]
    cookies = resolve_cookies_path(cookies_path)
    if cookies is not None:
        args.extend(["--cookies", str(cookies)])
    args.append(source_url)

    proc = run_ytdlp(args)
    if proc.returncode != 0:
        raise RuntimeError(
            extract_error(
                proc.stderr, f"yt-dlp 预检失败 (returncode={proc.returncode})"
            )
        )

    stdout = (proc.stdout or "").strip()
    if not stdout:
        raise RuntimeError("yt-dlp 预检未返回 JSON")

    info: Any = None
    try:
        info = json.loads(stdout)
    except json.JSONDecodeError:
        for line in reversed(stdout.splitlines()):
            candidate_text = line.strip()
            if not candidate_text:
                continue
            try:
                candidate = json.loads(candidate_text)
            except json.JSONDecodeError:
                continue
            if isinstance(candidate, dict):
                info = candidate
                break
    if not isinstance(info, dict):
        raise RuntimeError("yt-dlp 预检输出不是有效 JSON 对象")
    return info


def normalize_title(raw_title: Any) -> str:
    if raw_title is None:
        return ""
    title = re.sub(r"[\r\n]+", " ", str(raw_title))
    return title.strip()


def parse_duration(raw_duration: Any) -> float | None:
    if raw_duration is None or raw_duration == "":
        return None
    try:
        value = float(raw_duration)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(value):
        return None
    return value


def duration_skip_reason(duration: float | None) -> str | None:
    if duration is None:
        return "duration 缺失"
    if duration < MIN_DURATION:
        return f"duration={duration:g}s < 30s"
    if duration > MAX_DURATION:
        return f"duration={duration:g}s > 150s"
    return None


def build_download_args(
    source_url: str,
    video_id: str,
    raw_videos_dir: Path,
    cookies_path: Path | None,
    ffmpeg_path: str | None,
) -> list[str]:
    args = [
        "-f",
        "bv*[height<=1080]+ba/b[height<=1080]/b",
        "-S",
        "res:720,ext:mp4:m4a",
        "--merge-output-format",
        "mp4",
        "--no-playlist",
        "-o",
        str(raw_videos_dir / f"{video_id}.%(ext)s"),
        "--write-thumbnail",
        "--convert-thumbnails",
        "jpg",
    ]
    if ffmpeg_path:
        args.extend(["--ffmpeg-location", ffmpeg_path])
    cookies = resolve_cookies_path(cookies_path)
    if cookies is not None:
        args.extend(["--cookies", str(cookies)])
    args.append(source_url)
    return args


def download_video(
    source_url: str,
    video_id: str,
    raw_videos_dir: Path,
    cookies_path: Path | None,
    ffmpeg_path: str | None,
) -> None:
    raw_videos_dir.mkdir(parents=True, exist_ok=True)
    args = build_download_args(
        source_url, video_id, raw_videos_dir, cookies_path, ffmpeg_path
    )
    proc = run_ytdlp(args)
    if proc.returncode != 0:
        raise RuntimeError(
            extract_error(
                proc.stderr, f"yt-dlp 下载失败 (returncode={proc.returncode})"
            )
        )


def organize_cover(raw_videos_dir: Path, video_id: str) -> Path | None:
    final_path = raw_videos_dir / f"{video_id}_cover.jpg"
    candidates = [
        (".jpg", raw_videos_dir / f"{video_id}.jpg"),
        (".jpeg", raw_videos_dir / f"{video_id}.jpeg"),
        (".webp", raw_videos_dir / f"{video_id}.webp"),
        (".png", raw_videos_dir / f"{video_id}.png"),
    ]
    for extension, source_path in candidates:
        if not source_path.is_file():
            continue
        if extension in (".jpg", ".jpeg"):
            if source_path != final_path:
                source_path.replace(final_path)
            return final_path
        with Image.open(source_path) as image:
            rgb_image = image.convert("RGB")
            rgb_image.save(final_path, format="JPEG")
        source_path.unlink()
        return final_path
    return None


def append_metadata_row(metadata_path: Path, record: dict[str, str]) -> None:
    """按原表头顺序追加记录，并通过临时文件原子替换。"""
    metadata_path.parent.mkdir(parents=True, exist_ok=True)
    existing_text = (
        read_text_fallback(metadata_path) if metadata_path.is_file() else ""
    )
    if existing_text.strip():
        first_line = existing_text.splitlines()[0]
        try:
            header = [cell.strip() for cell in next(csv.reader([first_line]))]
        except (StopIteration, csv.Error):
            header = METADATA_FIELDS[:]
        base_text = existing_text
        if not base_text.endswith(("\n", "\r")):
            base_text += "\n"
    else:
        header = METADATA_FIELDS[:]
        header_buffer = io.StringIO()
        csv.writer(header_buffer, lineterminator="\n").writerow(header)
        base_text = header_buffer.getvalue()

    values = [record.get(column, "") for column in header]
    row_buffer = io.StringIO()
    csv.writer(row_buffer, lineterminator="\n").writerow(values)
    new_text = base_text + row_buffer.getvalue()

    fd, temp_name = tempfile.mkstemp(
        prefix=f".{metadata_path.name}.",
        suffix=".tmp",
        dir=str(metadata_path.parent),
    )
    os.close(fd)
    temp_path = Path(temp_name)
    try:
        with temp_path.open("w", encoding="utf-8-sig", newline="") as handle:
            handle.write(new_text)
            handle.flush()
            os.fsync(handle.fileno())
        temp_path.replace(metadata_path)
    except BaseException:
        try:
            temp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def metadata_stats(metadata_path: Path) -> tuple[int, Counter[str]]:
    header, rows = _read_metadata_table(metadata_path)
    if not header:
        return 0, Counter()
    group_index = _column_index(header, "sample_group")
    counts: Counter[str] = Counter()
    for row in rows:
        group = ""
        if group_index is not None and group_index < len(row):
            group = row[group_index].strip()
        if not group:
            group = "(未填写)"
        counts[group] += 1
    return len(rows), counts


def print_summary(paths: ProjectPaths, result: CollectResult) -> None:
    total, group_counts = metadata_stats(paths.metadata_path)
    print("\n========== 采集汇总 ==========")
    print(f"本次新增成功: {result.added} 条")
    print(f"去重跳过: {result.dedup_skipped} 条")
    print(f"时长超限拦截: {result.duration_skipped} 条")
    print(f"失败: {len(result.failures)} 条")
    if result.failures:
        for index, (source_url, reason) in enumerate(
            result.failures, start=1
        ):
            print(f"  {index}. {source_url}: {reason}")
    print(f"当前总样本数: {total}")
    print("sample_group 分布:")
    if group_counts:
        for group, count in sorted(group_counts.items()):
            print(f"  {group}: {count}")
    else:
        print("  (无样本)")


def collect(paths: ProjectPaths) -> CollectResult:
    result = CollectResult()
    todo_items, invalid_items = load_todo_items(paths.todo_path)
    for message in invalid_items:
        result.failures.append(("todo_bilibili.csv", message))

    seen_keys = existing_dedup_keys(paths.metadata_path)
    for sample_group, source_url in todo_items:
        key = dedup_key(source_url)
        if key in seen_keys:
            result.dedup_skipped += 1
            print(f"[DEDUP] 已存在或重复链接，跳过: {source_url} (key={key})")
            continue
        seen_keys.add(key)

        try:
            info = precheck_video(source_url, paths.cookies_path)
            title = normalize_title(info.get("title"))
            duration = parse_duration(info.get("duration"))
            skip_reason = duration_skip_reason(duration)
            if skip_reason is not None:
                result.duration_skipped += 1
                print(f"{YELLOW_SKIP} {source_url} {skip_reason}")
                continue

            assert duration is not None
            new_id = allocate_video_id(
                paths.metadata_path, paths.raw_videos_dir
            )
            ffmpeg_path = find_ffmpeg()
            if ffmpeg_path is None:
                print("WARNING: 未找到 ffmpeg，yt-dlp 可能无法合并 MP4")
            download_video(
                source_url,
                new_id,
                paths.raw_videos_dir,
                paths.cookies_path,
                ffmpeg_path,
            )
            cover_path = organize_cover(paths.raw_videos_dir, new_id)
            if cover_path is None:
                print(f"WARNING: {new_id} 未找到可整理的封面文件")

            video_path = paths.raw_videos_dir / f"{new_id}.mp4"
            if not video_path.is_file() or video_path.stat().st_size <= 0:
                raise RuntimeError(f"未生成非空视频文件: {video_path}")

            record = {
                "video_id": new_id,
                "title": title,
                "sample_group": sample_group,
                "platform": "bilibili",
                "source_url": source_url,
            }
            append_metadata_row(paths.metadata_path, record)
            result.added += 1
            print(
                f"[OK] 新增 {new_id}: {title} "
                f"(duration={duration:.2f}s, group={sample_group})"
            )
        except Exception as exc:
            reason = str(exc).strip() or exc.__class__.__name__
            result.failures.append((source_url, reason))
            print(f"[FAIL] {source_url}: {reason}")

    print_summary(paths, result)
    return result


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="B 站极速采集脚本")
    parser.add_argument(
        "--cookies-file",
        default=None,
        help="可选 cookies 文件路径，默认使用项目根目录 cookies.txt",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    configure_console()
    args = parse_args(argv)
    paths = build_paths(cookies_file=args.cookies_file)
    try:
        collect(paths)
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
