"""Day 2: extract six compressed JPG frames for every raw video.

Only the Python standard library and Pillow are used.  Video frames are piped
from ffmpeg as BMP data into memory and compressed with Pillow, so no PNG or
other intermediate image is ever written to disk.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from io import BytesIO
from pathlib import Path

from PIL import Image, ImageOps


PROJECT_ROOT = Path(__file__).resolve().parent.parent
RAW_VIDEOS_DIR = PROJECT_ROOT / "data" / "raw_videos"
KEYFRAMES_DIR = PROJECT_ROOT / "data" / "keyframes"

FRAME_FILENAMES = (
    "cover.jpg",
    "frame_01.jpg",
    "frame_02.jpg",
    "frame_03.jpg",
    "frame_04.jpg",
    "frame_05.jpg",
)
FRAME_POSITIONS = (0.15, 0.32, 0.50, 0.68, 0.85)
MANUAL_COVER_SUFFIXES = (".jpg", ".jpeg", ".png")
MAX_EDGE = 800
JPEG_QUALITY = 80

YELLOW = "\033[33m"
RESET = "\033[0m"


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


def list_video_paths(raw_dir: Path = RAW_VIDEOS_DIR) -> list[Path]:
    """Return .mp4 files sorted by file name."""
    if not raw_dir.is_dir():
        return []
    videos = [
        path
        for path in raw_dir.iterdir()
        if path.is_file() and path.suffix.casefold() == ".mp4"
    ]
    return sorted(videos, key=lambda path: path.name)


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


def _safe_timestamp(timestamp: float, duration: float) -> float:
    """Keep a timestamp strictly inside the video, with a tiny end margin."""
    if duration <= 0.001:
        return 0.0
    return max(0.0, min(float(timestamp), duration - 0.001))


def cover_timestamp(duration: float) -> float:
    """Use 0.5s, clamped safely for videos shorter than 0.5s."""
    return _safe_timestamp(min(0.5, max(duration, 0.0)), duration)


def find_manual_cover(raw_dir: Path, video_id: str) -> Path | None:
    """Find {video_id}_cover.jpg/.jpeg/.png case-insensitively."""
    if not raw_dir.is_dir():
        return None

    wanted_stem = f"{video_id}_cover".casefold()
    priority = {".jpg": 0, ".jpeg": 1, ".png": 2}
    candidates: list[Path] = []
    for path in raw_dir.iterdir():
        if not path.is_file():
            continue
        suffix = path.suffix.casefold()
        if suffix in priority and path.stem.casefold() == wanted_stem:
            candidates.append(path)

    candidates.sort(key=lambda path: (priority[path.suffix.casefold()], path.name.casefold()))
    return candidates[0] if candidates else None


def _extract_frame_bytes(ffmpeg: str, video_path: Path, timestamp: float) -> bytes:
    """Decode one video frame to BMP bytes held only in memory."""
    command = [
        ffmpeg,
        "-nostdin",
        "-hide_banner",
        "-loglevel",
        "error",
        "-ss",
        f"{max(timestamp, 0.0):.3f}",
        "-i",
        str(video_path),
        "-map",
        "0:v:0",
        "-frames:v",
        "1",
        "-an",
        "-sn",
        "-f",
        "image2pipe",
        "-vcodec",
        "bmp",
        "-",
    ]
    result = subprocess.run(
        command,
        capture_output=True,
        timeout=120,
        check=False,
    )
    if result.returncode != 0 or not result.stdout:
        detail = result.stderr.decode("utf-8", errors="replace").strip()
        if not detail:
            detail = f"ffmpeg 退出码 {result.returncode}，未输出画面数据"
        raise RuntimeError(detail)
    return result.stdout


def save_compressed_jpeg(image: Image.Image, target: Path) -> None:
    """EXIF-transpose, convert to RGB, fit within 800px and save as JPG q=80."""
    target = Path(target)
    if target.suffix.casefold() not in {".jpg", ".jpeg"}:
        raise ValueError(f"输出文件必须是 JPG：{target}")

    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(f".{target.name}.part")
    try:
        processed = ImageOps.exif_transpose(image)
        if processed.mode != "RGB":
            processed = processed.convert("RGB")
        processed.thumbnail((MAX_EDGE, MAX_EDGE), Image.Resampling.LANCZOS)
        processed.save(
            temporary,
            format="JPEG",
            quality=JPEG_QUALITY,
            optimize=True,
        )
        temporary.replace(target)
    finally:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass


def extract_frame_to_jpeg(
    ffmpeg: str,
    video_path: Path,
    timestamp: float,
    target: Path,
) -> None:
    payload = _extract_frame_bytes(ffmpeg, video_path, timestamp)
    with Image.open(BytesIO(payload)) as image:
        image.load()
        save_compressed_jpeg(image, target)


def _is_valid_file(path: Path) -> bool:
    return path.is_file() and path.stat().st_size > 0


def process_video(
    video_path: Path,
    *,
    raw_dir: Path | None = None,
    keyframes_dir: Path | None = None,
    ffmpeg: str | None = None,
    ffprobe: str | None = None,
    force: bool = False,
) -> str:
    """Extract the missing frames for one video; return 'skipped' or 'extracted'."""
    raw_dir = RAW_VIDEOS_DIR if raw_dir is None else Path(raw_dir)
    keyframes_dir = KEYFRAMES_DIR if keyframes_dir is None else Path(keyframes_dir)

    video_id = video_path.stem
    output_dir = keyframes_dir / video_id
    targets = [output_dir / name for name in FRAME_FILENAMES]
    missing = [path for path in targets if not _is_valid_file(path)]

    if not force and not missing:
        print(f"[SKIP] {video_path.name}：6 张关键帧已存在，跳过。")
        return "skipped"

    ffmpeg = ffmpeg or find_binary("ffmpeg")
    ffprobe = ffprobe or find_binary("ffprobe")
    if not ffmpeg or not ffprobe:
        missing_tools = [
            name for name, value in (("ffmpeg", ffmpeg), ("ffprobe", ffprobe)) if not value
        ]
        raise RuntimeError(f"未找到 {', '.join(missing_tools)} 可执行文件")

    duration = probe_duration(ffprobe, video_path)
    if duration < 30 or duration > 150:
        warn(
            f"{video_path.name} 时长 {duration:.2f}s 超出建议范围 30-150s，"
            "仍继续抽帧。"
        )

    output_dir.mkdir(parents=True, exist_ok=True)
    targets_to_write = set(targets if force else missing)

    cover_target = targets[0]
    if cover_target in targets_to_write:
        manual_cover = find_manual_cover(raw_dir, video_id)
        manual_cover_ok = False
        if manual_cover is not None:
            try:
                with Image.open(manual_cover) as image:
                    image.load()
                    save_compressed_jpeg(image, cover_target)
                manual_cover_ok = True
                print(f"  [COVER] {video_id} 使用手动封面：{manual_cover.name}")
            except (OSError, ValueError) as exc:
                warn(
                    f"{video_id} 手动封面 {manual_cover.name} 处理失败，"
                    f"回退到视频 0.5s 画面：{exc}"
                )
        if not manual_cover_ok:
            extract_frame_to_jpeg(
                ffmpeg,
                video_path,
                cover_timestamp(duration),
                cover_target,
            )

    for index, ratio in enumerate(FRAME_POSITIONS, start=1):
        target = targets[index]
        if target not in targets_to_write:
            continue
        extract_frame_to_jpeg(
            ffmpeg,
            video_path,
            _safe_timestamp(duration * ratio, duration),
            target,
        )

    print(
        f"[OK] {video_id}：生成 {len(targets_to_write)} 张 JPG "
        f"（时长 {duration:.2f}s）-> {output_dir}"
    )
    return "extracted"


def main(argv: list[str] | None = None) -> int:
    configure_utf8_output()
    parser = argparse.ArgumentParser(description="批量抽取视频封面与关键帧（JPG）")
    parser.add_argument(
        "--force",
        action="store_true",
        help="忽略已有图片，强制重新抽取全部 6 张图",
    )
    args = parser.parse_args(argv)

    videos = list_video_paths(RAW_VIDEOS_DIR)
    if not videos:
        print(f"未在 {RAW_VIDEOS_DIR} 找到 .mp4 视频文件，无需处理。")
        return 0

    ffmpeg = find_binary("ffmpeg")
    ffprobe = find_binary("ffprobe")
    missing_tools = [
        name for name, value in (("ffmpeg", ffmpeg), ("ffprobe", ffprobe)) if not value
    ]
    if missing_tools:
        print(
            "错误：未找到 "
            + "、".join(missing_tools)
            + "。请安装 ffmpeg 并确保其位于 PATH，"
            "或安装到 winget 默认 Links 目录。",
            file=sys.stderr,
        )
        return 1

    extracted = 0
    skipped = 0
    failed: list[str] = []
    for video_path in videos:
        print(f"\n[VIDEO] {video_path.name}")
        try:
            status = process_video(
                video_path,
                ffmpeg=ffmpeg,
                ffprobe=ffprobe,
                force=args.force,
            )
        except Exception as exc:  # keep processing the remaining videos
            warn(f"{video_path.name} 处理失败：{exc}")
            failed.append(video_path.name)
            continue
        if status == "skipped":
            skipped += 1
        else:
            extracted += 1

    print("\n" + "=" * 50)
    print(
        f"处理完成：生成 {extracted} 个视频，跳过 {skipped} 个视频，"
        f"失败 {len(failed)} 个视频。"
    )
    if failed:
        print("失败列表：" + "、".join(failed))
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
