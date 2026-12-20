"""Download pending Bilibili videos listed in data/metadata.csv.

Only the Python standard library, the yt-dlp installed in the project's
virtual environment, and Pillow are used.  Downloads are written to
data/raw_videos/{video_id}.mp4 with a cover saved as
data/raw_videos/{video_id}_cover.jpg.
"""

from __future__ import annotations

import argparse
import csv
import io
import os
import shutil
import subprocess
import sys
from pathlib import Path

from PIL import Image


PROJECT_ROOT = Path(__file__).resolve().parent.parent
METADATA_PATH = PROJECT_ROOT / "data" / "metadata.csv"
RAW_VIDEOS_DIR = PROJECT_ROOT / "data" / "raw_videos"

COVER_SUFFIXES = (".jpg", ".jpeg", ".webp", ".png")
COOKIE_LOCK_HINT = (
    "检测到 Edge Cookie 可能被占用或权限不足，"
    "请完全关闭 Edge 浏览器后重试。"
)

FORMAT_SELECTOR = "bv*[height<=1080]+ba/b[height<=1080]/b"
SORT_SELECTOR = "res:720,ext:mp4:m4a"


def configure_utf8_output() -> None:
    """Make Windows console output UTF-8 without failing on unsupported streams."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except (AttributeError, OSError, ValueError):
            pass


def warn(message: str) -> None:
    print(f"[WARNING] {message}", flush=True)


def find_ffmpeg() -> str | None:
    """Find ffmpeg on PATH first, then in winget's Links directory."""
    found = shutil.which("ffmpeg")
    if found:
        return found

    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data:
        candidate = (
            Path(local_app_data)
            / "Microsoft"
            / "WinGet"
            / "Links"
            / "ffmpeg.exe"
        )
        if candidate.is_file():
            return str(candidate)
    return None


def load_metadata_csv(metadata_path: Path) -> list[dict[str, str]]:
    """Read metadata.csv as utf-8-sig, falling back to gbk on decode failure."""
    metadata_path = Path(metadata_path)
    if not metadata_path.is_file():
        raise FileNotFoundError(f"找不到元数据文件：{metadata_path}")

    try:
        text = metadata_path.read_text(encoding="utf-8-sig")
    except UnicodeDecodeError:
        text = metadata_path.read_text(encoding="gbk")

    reader = csv.DictReader(io.StringIO(text, newline=""))
    rows: list[dict[str, str]] = []
    for raw_row in reader:
        row = {
            (key or ""): (value if value is not None else "")
            for key, value in raw_row.items()
        }
        rows.append(row)
    return rows


def is_nonempty_file(path: Path) -> bool:
    try:
        return path.is_file() and path.stat().st_size > 0
    except OSError:
        return False


def filter_pending_rows(
    rows: list[dict[str, str]],
    raw_dir: Path,
) -> tuple[list[dict[str, str]], int]:
    """Return rows needing download and the number of skipped rows."""
    pending: list[dict[str, str]] = []
    skipped = 0
    raw_dir = Path(raw_dir)

    for row in rows:
        platform = (row.get("platform") or "").strip().casefold()
        if platform != "bilibili":
            continue

        video_id = (row.get("video_id") or "").strip()
        if not video_id:
            continue

        source_url = (row.get("source_url") or "").strip()
        if not source_url:
            warn(f"{video_id} 缺少 source_url，跳过")
            skipped += 1
            continue

        target = raw_dir / f"{video_id}.mp4"
        if is_nonempty_file(target):
            print(f"[SKIP] {video_id} 已存在：{target}", flush=True)
            skipped += 1
            continue

        normalized = dict(row)
        normalized["video_id"] = video_id
        normalized["source_url"] = source_url
        pending.append(normalized)

    return pending, skipped


def build_ytdlp_command(
    video_id: str,
    source_url: str,
    raw_dir: Path,
    *,
    use_cookies: bool = False,
    cookies_file: Path | None = None,
    ffmpeg_path: str | None = None,
) -> list[str]:
    """Build the yt-dlp command for one Bilibili video."""
    raw_dir = Path(raw_dir)
    cmd = [
        sys.executable,
        "-m",
        "yt_dlp",
        "-f",
        FORMAT_SELECTOR,
        "-S",
        SORT_SELECTOR,
        "--merge-output-format",
        "mp4",
        "--no-playlist",
        "-o",
        str(raw_dir / f"{video_id}.%(ext)s"),
        "--write-thumbnail",
        "--convert-thumbnails",
        "jpg",
    ]
    if ffmpeg_path:
        cmd.extend(["--ffmpeg-location", ffmpeg_path])
    if cookies_file:
        cmd.extend(["--cookies", str(cookies_file)])
    elif use_cookies:
        cmd.extend(["--cookies-from-browser", "edge"])
    cmd.append(source_url)
    return cmd


def find_cover_candidates(video_id: str, raw_dir: Path) -> list[Path]:
    """Find yt-dlp thumbnail files for video_id, preferring JPG files."""
    raw_dir = Path(raw_dir)
    if not raw_dir.is_dir():
        return []

    names = {f"{video_id}{suffix}".casefold(): suffix for suffix in COVER_SUFFIXES}
    suffix_rank = {suffix: index for index, suffix in enumerate(COVER_SUFFIXES)}
    candidates: list[Path] = []
    for path in raw_dir.iterdir():
        if not path.is_file():
            continue
        suffix = names.get(path.name.casefold())
        if suffix is not None:
            candidates.append(path)
    candidates.sort(key=lambda p: (suffix_rank[p.suffix.casefold()], p.name))
    return candidates


def organize_thumbnail(
    video_id: str,
    raw_dir: Path,
    cover_path: Path | None = None,
) -> Path | None:
    """Rename or convert the downloaded thumbnail to {video_id}_cover.jpg."""
    raw_dir = Path(raw_dir)
    if cover_path is None:
        cover_path = raw_dir / f"{video_id}_cover.jpg"
    cover_path = Path(cover_path)

    candidates = find_cover_candidates(video_id, raw_dir)
    if not candidates:
        return cover_path if cover_path.is_file() else None

    primary = candidates[0]
    suffix = primary.suffix.casefold()
    if suffix in (".jpg", ".jpeg"):
        primary.replace(cover_path)
    else:
        temp_path = raw_dir / f".{video_id}_cover.tmp.jpg"
        try:
            with Image.open(primary) as image:
                rgb = image.convert("RGB")
                rgb.save(temp_path, format="JPEG", quality=90)
            temp_path.replace(cover_path)
        finally:
            if temp_path.exists():
                temp_path.unlink()
        primary.unlink()

    for leftover in candidates[1:]:
        try:
            leftover.unlink()
        except FileNotFoundError:
            pass

    return cover_path


def is_edge_cookie_lock_error(output: str) -> bool:
    """Detect yt-dlp errors caused by a locked/inaccessible Edge cookie store."""
    lowered = output.casefold()
    if "cookie" not in lowered:
        return False
    markers = (
        "lock",
        "permission",
        "denied",
        "could not copy",
        "in use",
        "errno 13",
        "access is denied",
        "占用",
        "权限",
        "锁定",
    )
    return any(marker in lowered for marker in markers)


def resolve_cookies_file(arg: str) -> Path | None:
    """Resolve a cookie file path against cwd, then PROJECT_ROOT."""
    candidate = Path(arg)
    if candidate.is_absolute():
        return candidate.resolve() if candidate.is_file() else None

    cwd_candidate = Path.cwd() / candidate
    if cwd_candidate.is_file():
        return cwd_candidate.resolve()

    project_candidate = PROJECT_ROOT / candidate
    if project_candidate.is_file():
        return project_candidate.resolve()
    return None


def extract_error_line(stderr: str, stdout: str, returncode: int) -> str:
    """Pick the most useful error line, preferring stderr ERROR: lines."""
    stderr_lines = [line.strip() for line in (stderr or "").splitlines() if line.strip()]
    stdout_lines = [line.strip() for line in (stdout or "").splitlines() if line.strip()]

    for lines in (stderr_lines, stdout_lines):
        error_lines = [line for line in lines if "ERROR:" in line]
        if error_lines:
            return error_lines[-1]
    if stderr_lines:
        return stderr_lines[-1]
    if stdout_lines:
        return stdout_lines[-1]
    return f"yt-dlp 退出码 {returncode}"


def download_one(
    video_id: str,
    source_url: str,
    raw_dir: Path,
    *,
    use_cookies: bool,
    ffmpeg_path: str | None,
    cookies_file: Path | None = None,
) -> tuple[bool, str]:
    """Download a single video; return (ok, error_message)."""
    cmd = build_ytdlp_command(
        video_id,
        source_url,
        raw_dir,
        use_cookies=use_cookies,
        cookies_file=cookies_file,
        ffmpeg_path=ffmpeg_path,
    )
    print(f"[DOWNLOAD] {video_id}: {source_url}", flush=True)
    try:
        result = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
    except OSError as exc:
        return False, str(exc)

    if result.returncode != 0:
        stderr = result.stderr or ""
        stdout = result.stdout or ""
        combined = "\n".join(part for part in (stderr, stdout) if part.strip())
        reason = extract_error_line(stderr, stdout, result.returncode)
        if use_cookies and not cookies_file and is_edge_cookie_lock_error(combined):
            print(f"[提示] {COOKIE_LOCK_HINT}", flush=True)
        return False, reason

    try:
        cover = organize_thumbnail(video_id, raw_dir)
    except Exception as exc:  # noqa: BLE001 - keep batch processing on failure
        return False, f"封面整理失败：{exc}"
    if cover is None:
        warn(f"{video_id} 下载成功但未找到封面文件")
    else:
        print(f"[OK] {video_id} -> {raw_dir / (video_id + '.mp4')}", flush=True)
    return True, ""


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="下载 data/metadata.csv 中尚未下载的 Bilibili 视频与封面。"
    )
    parser.add_argument(
        "--cookies",
        action="store_true",
        help="使用 Edge 浏览器登录态（--cookies-from-browser edge）。",
    )
    parser.add_argument(
        "--cookies-file",
        default=None,
        help="Netscape 格式 Cookie 文件路径（优先于 --cookies）。",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    configure_utf8_output()
    args = parse_args(argv)

    cookies_file: Path | None = None
    if args.cookies_file:
        cookies_file = resolve_cookies_file(args.cookies_file)
        if cookies_file is None:
            print(
                f"[ERROR] Cookie 文件不存在：{args.cookies_file}"
                "（已检查当前工作目录和项目根目录）",
                file=sys.stderr,
                flush=True,
            )
            return 1
        if args.cookies:
            print(
                "[提示] 同时传入 --cookies-file 与 --cookies，"
                "优先使用 --cookies-file。",
                flush=True,
            )

    try:
        rows = load_metadata_csv(METADATA_PATH)
    except FileNotFoundError as exc:
        print(f"[ERROR] {exc}", file=sys.stderr, flush=True)
        return 1
    except (OSError, UnicodeError) as exc:
        print(f"[ERROR] 读取元数据文件失败：{exc}", file=sys.stderr, flush=True)
        return 1

    RAW_VIDEOS_DIR.mkdir(parents=True, exist_ok=True)
    pending, skipped = filter_pending_rows(rows, RAW_VIDEOS_DIR)
    ffmpeg_path = find_ffmpeg()
    if ffmpeg_path is None:
        warn("未找到 ffmpeg，将依赖 yt-dlp 默认查找")

    success = 0
    failed: list[tuple[str, str]] = []
    for row in pending:
        video_id = row["video_id"]
        source_url = row["source_url"]
        target = RAW_VIDEOS_DIR / f"{video_id}.mp4"
        if is_nonempty_file(target):
            print(f"[SKIP] {video_id} 已存在：{target}", flush=True)
            skipped += 1
            continue

        ok, reason = download_one(
            video_id,
            source_url,
            RAW_VIDEOS_DIR,
            use_cookies=args.cookies,
            ffmpeg_path=ffmpeg_path,
            cookies_file=cookies_file,
        )
        if ok:
            success += 1
        else:
            failed.append((video_id, reason))
            print(f"[FAILED] {video_id}: {reason}", flush=True)

    print("\n===== 下载汇总 =====")
    print(f"成功下载: {success}")
    print(f"跳过: {skipped}")
    if failed:
        print(f"失败: {len(failed)}")
        for video_id, reason in failed:
            print(f"  - {video_id}: {reason}")
    else:
        print("失败: 无")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
