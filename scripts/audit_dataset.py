"""Strictly read-only full-dataset audit for the video evaluation project.

This script never writes, creates, renames, or deletes anything under the
project's ``data/`` directory (or anywhere else in the project).  It only uses
the Python standard library, Pillow, and the system ``ffprobe`` executable.

Usage:
    python -B scripts/audit_dataset.py [--root PATH]

Exit code is 1 when at least one ERROR is found, otherwise 0.  All three report
sections are printed before exiting in both cases.
"""

from __future__ import annotations

import argparse
import ast
import codecs
import csv
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import unicodedata
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable

from PIL import Image


PROJECT_ROOT = Path(__file__).resolve().parent.parent

EXPECTED_HEADER = ("video_id", "title", "sample_group", "platform", "source_url")
EXPECTED_ROW_COUNT = 63
EXPECTED_VIDEO_IDS = tuple(f"VID_{index:03d}" for index in range(1, 64))
PROTECTED_VIDEO_IDS = tuple(f"VID_{index:03d}" for index in range(1, 11))
REMAINING_VIDEO_IDS = tuple(f"VID_{index:03d}" for index in range(11, 64))

ALLOWED_GROUPS = (
    "normal",
    "violation_clickbait",
    "violation_ai_slop",
    "violation_both",
    "hard_negative",
)
ALLOWED_GROUP_SET = set(ALLOWED_GROUPS)
VIDEO_ID_PATTERN = re.compile(r"^VID_\d{3}$")
BV_PATTERN = re.compile(r"BV[0-9A-Za-z]{10}", re.IGNORECASE)

FRAME_FILENAMES = (
    "cover.jpg",
    "frame_01.jpg",
    "frame_02.jpg",
    "frame_03.jpg",
    "frame_04.jpg",
    "frame_05.jpg",
)
DEFAULT_MANUAL_COVER_SUFFIXES = (".jpg", ".jpeg", ".png")

TEMP_FILE_SUFFIXES = {
    ".part",
    ".tmp",
    ".temp",
    ".ytdl",
    ".webm",
    ".m4a",
    ".crdownload",
    ".download",
}
DOUBLE_SUFFIX_MEDIA = {
    ".mp4",
    ".mov",
    ".mkv",
    ".webm",
    ".m4a",
    ".avi",
    ".flv",
    ".jpg",
    ".jpeg",
    ".png",
    ".webp",
    ".bmp",
    ".gif",
    ".tif",
    ".tiff",
    ".part",
    ".tmp",
}
SUFFIX_TO_PIL_FORMAT = {
    ".jpg": "JPEG",
    ".jpeg": "JPEG",
    ".jpe": "JPEG",
    ".png": "PNG",
    ".webp": "WEBP",
    ".bmp": "BMP",
    ".gif": "GIF",
    ".tif": "TIFF",
    ".tiff": "TIFF",
}

PLATFORM_ALIASES = {
    "bilibili": {
        "bilibili",
        "bili",
        "b站",
        "哔哩哔哩",
    },
    "douyin": {
        "douyin",
        "dy",
        "抖音",
    },
    "kuaishou": {
        "kuaishou",
        "ks",
        "快手",
    },
    "xiaohongshu": {
        "xiaohongshu",
        "xhs",
        "小红书",
        "红薯",
    },
    "wechat_channels": {
        "wechat",
        "weixin",
        "channels",
        "微信",
        "视频号",
        "微信视频号",
    },
    "youtube": {
        "youtube",
        "yt",
    },
    "xigua": {
        "xigua",
        "西瓜",
        "西瓜视频",
    },
    "toutiao": {
        "toutiao",
        "今日头条",
        "头条",
    },
}


@dataclass
class Issue:
    check: int
    message: str
    line: int | None = None
    video_id: str = ""
    target: str = ""


@dataclass
class CsvRecord:
    line: int
    end_line: int
    cells: list[str]
    values: dict[str, str]

    def value(self, name: str) -> str:
        return self.values.get(name, "")


@dataclass
class ProbeResult:
    video_id: str
    ok: bool = True
    duration: float | None = None
    width: int | None = None
    height: int | None = None
    has_audio: bool = False
    error: str = ""


@dataclass
class ProgressStats:
    protected_asr_ok: int = 0
    protected_frames_ok: int = 0
    protected_complete_ids: list[str] = field(default_factory=list)
    protected_broken_ids: list[str] = field(default_factory=list)
    remaining_total: int = 0
    remaining_frames_incomplete: int = 0
    remaining_asr_missing: int = 0
    remaining_frames_complete: int = 0
    remaining_asr_ok: int = 0
    remaining_frames_none: int = 0
    remaining_frames_partial: int = 0


@dataclass
class AuditReport:
    root: Path
    errors: list[Issue] = field(default_factory=list)
    warnings: list[Issue] = field(default_factory=list)
    csv_encoding: str = ""
    records: list[CsvRecord] = field(default_factory=list)
    data_row_count: int = 0
    probe_results: dict[str, ProbeResult] = field(default_factory=dict)
    progress: ProgressStats = field(default_factory=ProgressStats)
    manual_cover_suffixes: tuple[str, ...] = DEFAULT_MANUAL_COVER_SUFFIXES

    def add_error(
        self,
        check: int,
        message: str,
        *,
        line: int | None = None,
        video_id: str = "",
        target: str = "",
    ) -> None:
        self.errors.append(
            Issue(
                check=check,
                message=message,
                line=line,
                video_id=video_id,
                target=target,
            )
        )

    def add_warning(
        self,
        check: int,
        message: str,
        *,
        line: int | None = None,
        video_id: str = "",
        target: str = "",
    ) -> None:
        self.warnings.append(
            Issue(
                check=check,
                message=message,
                line=line,
                video_id=video_id,
                target=target,
            )
        )


def configure_utf8_output() -> None:
    """Make Windows console streams safe for Chinese output."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except (AttributeError, OSError, ValueError):
            pass


def find_ffprobe() -> Path | None:
    """Locate ffprobe, preferring PATH and falling back to winget Links."""
    found = shutil.which("ffprobe")
    if found:
        return Path(found)

    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data:
        winget_candidate = (
            Path(local_app_data)
            / "Microsoft"
            / "WinGet"
            / "Links"
            / "ffprobe.exe"
        )
        if winget_candidate.is_file():
            return winget_candidate
    return None


def load_manual_cover_suffixes(root: Path) -> tuple[str, ...]:
    """Read MANUAL_COVER_SUFFIXES from extract_frames.py without importing it."""
    source_path = root / "scripts" / "extract_frames.py"
    try:
        source = source_path.read_text(encoding="utf-8")
        tree = ast.parse(source)
    except (OSError, UnicodeDecodeError, SyntaxError):
        return DEFAULT_MANUAL_COVER_SUFFIXES

    for node in tree.body:
        if not isinstance(node, ast.Assign):
            continue
        for target in node.targets:
            if isinstance(target, ast.Name) and target.id == "MANUAL_COVER_SUFFIXES":
                try:
                    value = ast.literal_eval(node.value)
                except (ValueError, SyntaxError):
                    return DEFAULT_MANUAL_COVER_SUFFIXES
                if isinstance(value, (tuple, list, set)) and all(
                    isinstance(item, str) and item.startswith(".") for item in value
                ):
                    return tuple(value)
                return DEFAULT_MANUAL_COVER_SUFFIXES
    return DEFAULT_MANUAL_COVER_SUFFIXES


def _format_value(value: str) -> str:
    if value == "":
        return "（空）"
    return f'"{value}"'


def _read_csv_text(report: AuditReport, csv_path: Path) -> str | None:
    """Read metadata.csv bytes, detect encoding, and add validation-1 issues."""
    try:
        raw = csv_path.read_bytes()
    except OSError as exc:
        report.add_error(
            1,
            f"无法读取 metadata.csv：{exc}",
            target=str(csv_path.relative_to(report.root))
            if csv_path.is_relative_to(report.root)
            else csv_path.name,
        )
        return None

    has_bom = raw.startswith(codecs.BOM_UTF8)
    try:
        text = raw.decode("utf-8-sig")
        report.csv_encoding = "UTF-8-SIG" if has_bom else "UTF-8"
        return text
    except UnicodeDecodeError:
        pass

    try:
        text = raw.decode("gbk")
        report.csv_encoding = "GBK"
        report.add_error(
            1,
            "CSV 文件实际编码为 GBK（当前编码已变成 GBK，需转回 UTF-8-SIG）；"
            "已按 GBK 解码并继续完成后续校验",
            target="data/metadata.csv",
        )
        return text
    except UnicodeDecodeError:
        report.csv_encoding = "UNKNOWN"
        report.add_error(
            1,
            "CSV 文件既无法按 UTF-8-SIG/UTF-8 解码，也无法按 GBK 解码；"
            "已使用 UTF-8 替换坏字节继续检查",
            target="data/metadata.csv",
        )
        return raw.decode("utf-8", errors="replace")


def _parse_csv_rows(
    report: AuditReport,
    text: str,
) -> tuple[list[str], list[tuple[int, int, list[str]]]]:
    """Parse logical CSV rows while tracking physical start/end line numbers."""
    stream = io.StringIO(text, newline="")
    reader = csv.reader(stream)
    header: list[str] = []
    raw_rows: list[tuple[int, int, list[str]]] = []
    previous_line = 0
    first_logical_row = True

    while True:
        start_line = previous_line + 1
        try:
            cells = next(reader)
        except StopIteration:
            break
        except csv.Error as exc:
            report.add_error(
                1,
                f"CSV 解析错误：{exc}",
                line=start_line,
                target="data/metadata.csv",
            )
            if reader.line_num <= previous_line:
                break
            previous_line = reader.line_num
            continue
        end_line = max(reader.line_num, start_line)
        previous_line = end_line
        if first_logical_row:
            header = cells
            first_logical_row = False
            continue
        raw_rows.append((start_line, end_line, cells))

    return header, raw_rows


def validate_csv(report: AuditReport) -> tuple[list[str], dict[str, int], list[CsvRecord]]:
    """Validation 1: encoding, header, row shape, empties, newlines, spaces."""
    csv_path = report.root / "data" / "metadata.csv"
    text = _read_csv_text(report, csv_path)
    if text is None:
        return [], {}, []

    header, raw_rows = _parse_csv_rows(report, text)
    header_line = 1

    if not header:
        report.add_error(
            1,
            "CSV 表头为空，缺少必需列：" + ", ".join(EXPECTED_HEADER),
            line=header_line,
            target="data/metadata.csv",
        )

    stripped_header = [cell.strip() for cell in header]
    for index, raw_name in enumerate(header):
        if raw_name != raw_name.strip():
            report.add_error(
                1,
                f"表头第 {index + 1} 列含多余首尾空格：{_format_value(raw_name)}",
                line=header_line,
                target="data/metadata.csv",
            )

    missing_columns = [name for name in EXPECTED_HEADER if name not in stripped_header]
    if missing_columns:
        report.add_error(
            1,
            "CSV 表头缺少必需列：" + ", ".join(missing_columns),
            line=header_line,
            target="data/metadata.csv",
        )

    extra_columns = [
        name
        for name in stripped_header
        if name not in EXPECTED_HEADER or name == ""
    ]
    if extra_columns:
        report.add_error(
            1,
            "CSV 表头包含未预期列或空列名：" + ", ".join(_format_value(x) for x in extra_columns),
            line=header_line,
            target="data/metadata.csv",
        )

    duplicate_header_names = [
        name for name, count in Counter(stripped_header).items() if name and count > 1
    ]
    if duplicate_header_names:
        report.add_error(
            1,
            "CSV 表头存在重复列名：" + ", ".join(duplicate_header_names),
            line=header_line,
            target="data/metadata.csv",
        )

    column_map: dict[str, int] = {}
    for index, name in enumerate(stripped_header):
        if name in EXPECTED_HEADER and name not in column_map:
            column_map[name] = index

    header_width = len(header)
    records: list[CsvRecord] = []

    for start_line, end_line, cells in raw_rows:
        line_label = f"{start_line}-{end_line}" if end_line > start_line else str(start_line)

        if len(cells) == 0:
            report.add_error(
                1,
                "空行",
                line=start_line,
                target="data/metadata.csv",
            )
            continue

        values = {
            name: (cells[col_index] if col_index < len(cells) else "")
            for name, col_index in column_map.items()
        }
        record = CsvRecord(
            line=start_line,
            end_line=end_line,
            cells=cells,
            values=values,
        )
        records.append(record)
        video_id_for_msg = values.get("video_id", "").strip()

        if len(cells) != header_width:
            report.add_error(
                1,
                f"列数 {len(cells)} 与表头列数 {header_width} 不一致"
                "（疑似未加引号的逗号或意外换行导致错列）",
                line=start_line,
                video_id=video_id_for_msg,
                target="data/metadata.csv",
            )

        for field_name in ("video_id", "title"):
            if field_name in column_map and not record.value(field_name).strip():
                report.add_error(
                    1,
                    f"{field_name} 为空",
                    line=start_line,
                    video_id=video_id_for_msg,
                    target="data/metadata.csv",
                )

        for cell_index, cell in enumerate(cells):
            if cell_index < len(stripped_header) and stripped_header[cell_index]:
                column_name = stripped_header[cell_index]
            elif cell_index < len(header) and header[cell_index]:
                column_name = header[cell_index]
            else:
                column_name = f"第{cell_index + 1}列"

            if "\n" in cell or "\r" in cell:
                report.add_error(
                    1,
                    f"列 {column_name} 的单元格包含换行符（物理行 {line_label}）",
                    line=start_line,
                    video_id=video_id_for_msg,
                    target="data/metadata.csv",
                )

            if cell != cell.strip():
                if column_name in {"video_id", "sample_group"}:
                    report.add_error(
                        1,
                        f"列 {column_name} 的单元格首尾存在多余空格：{_format_value(cell)}",
                        line=start_line,
                        video_id=video_id_for_msg,
                        target="data/metadata.csv",
                    )
                else:
                    report.add_warning(
                        1,
                        f"列 {column_name} 的单元格首尾存在多余空格：{_format_value(cell)}",
                        line=start_line,
                        video_id=video_id_for_msg,
                        target="data/metadata.csv",
                    )

    return header, column_map, records


def validate_video_ids(report: AuditReport) -> None:
    """Validation 2: ID format, duplicates, total row count, gaps/out-of-range."""
    seen_lines: dict[str, list[int]] = defaultdict(list)
    valid_ids: list[str] = []
    invalid_rows: list[tuple[str, int]] = []

    for record in report.records:
        video_id = record.value("video_id")
        if not video_id:
            continue
        seen_lines[video_id].append(record.line)
        if VIDEO_ID_PATTERN.fullmatch(video_id):
            valid_ids.append(video_id)
        else:
            invalid_rows.append((video_id, record.line))
            report.add_error(
                2,
                f"video_id 不合规（须匹配 ^VID_\\d{{3}}$）：{_format_value(video_id)}",
                line=record.line,
                video_id=video_id,
                target="data/metadata.csv",
            )

    for video_id, lines in sorted(seen_lines.items()):
        if len(lines) > 1:
            report.add_error(
                2,
                "video_id 重复出现，行号：" + ", ".join(str(line) for line in lines),
                line=lines[0],
                video_id=video_id,
                target="data/metadata.csv",
            )

    if report.data_row_count != EXPECTED_ROW_COUNT:
        report.add_error(
            2,
            f"有效数据总行数为 {report.data_row_count}，应为 {EXPECTED_ROW_COUNT}",
            target="data/metadata.csv",
        )

    expected_set = set(EXPECTED_VIDEO_IDS)
    valid_set = set(valid_ids)
    missing_ids = sorted(expected_set - valid_set)
    if missing_ids:
        report.add_error(
            2,
            f"VID_001 ~ VID_063 存在断号/缺失编号（共 {len(missing_ids)} 个）："
            + ", ".join(missing_ids),
            target="data/metadata.csv",
        )

    out_of_range = sorted(valid_set - expected_set)
    if out_of_range:
        line_map = {record.value("video_id"): record.line for record in report.records}
        details = "、".join(
            f"{video_id}（行 {line_map.get(video_id, '?')}）" for video_id in out_of_range
        )
        report.add_error(
            2,
            f"存在超出 VID_001 ~ VID_063 范围的编号：{details}",
            target="data/metadata.csv",
        )

    _ = invalid_rows  # Kept intentionally: per-row errors were emitted above.


def _normalize_platform(value: str) -> str:
    normalized = re.sub(r"[\s\-_]+", "", value).casefold()
    return normalized


def validate_enums_and_platforms(report: AuditReport) -> None:
    """Validation 3: sample_group strict enum and platform consistency."""
    platform_rows: dict[str, list[CsvRecord]] = defaultdict(list)
    empty_platform_records: list[CsvRecord] = []

    for record in report.records:
        video_id = record.value("video_id")
        group = record.value("sample_group")
        if group not in ALLOWED_GROUP_SET:
            report.add_error(
                3,
                f"sample_group 取值非法：{_format_value(group)}；"
                f"允许值：{', '.join(ALLOWED_GROUPS)}",
                line=record.line,
                video_id=video_id,
                target="data/metadata.csv",
            )

        platform = record.value("platform")
        if platform.strip() == "":
            empty_platform_records.append(record)
        else:
            platform_rows[platform].append(record)

    if empty_platform_records:
        details = "、".join(
            f"行 {record.line}（{record.value('video_id') or '无 video_id'}）"
            for record in empty_platform_records
        )
        report.add_warning(
            3,
            f"platform 为空（共 {len(empty_platform_records)} 行）：{details}",
            target="data/metadata.csv",
        )

    # Group platform values by known canonical family, then by casefold/space
    # normalization for unknown platforms.
    alias_to_family: dict[str, str] = {}
    for family, aliases in PLATFORM_ALIASES.items():
        for alias in aliases:
            alias_to_family[_normalize_platform(alias)] = family

    family_values: dict[str, set[str]] = defaultdict(set)
    normalized_unknown: dict[str, set[str]] = defaultdict(set)
    for value in platform_rows:
        normalized = _normalize_platform(value)
        family = alias_to_family.get(normalized)
        if family:
            family_values[family].add(value)
        else:
            normalized_unknown[normalized].add(value)

    for family in sorted(family_values):
        values = family_values[family]
        if len(values) > 1:
            report.add_warning(
                3,
                "platform 取值不统一（中英文混用/大小写/空白不一致）："
                + _platform_value_details(values, platform_rows),
                target="data/metadata.csv",
            )

    for normalized in sorted(normalized_unknown):
        values = normalized_unknown[normalized]
        if len(values) > 1:
            report.add_warning(
                3,
                "platform 取值不统一（大小写/空白不一致）："
                + _platform_value_details(values, platform_rows),
                target="data/metadata.csv",
            )


def _platform_value_details(
    values: Iterable[str],
    platform_rows: dict[str, list[CsvRecord]],
) -> str:
    details: list[str] = []
    for value in sorted(values, key=lambda item: (item.casefold(), item)):
        records = platform_rows[value]
        line_text = ", ".join(
            f"行 {record.line}（{record.value('video_id') or '无 video_id'}）"
            for record in records
        )
        details.append(f"{_format_value(value)} -> {line_text}")
    return "；".join(details)


def _is_double_suffix(name: str) -> bool:
    stem = Path(name).stem
    if not stem:
        return False
    inner_suffix = Path(stem).suffix.casefold()
    return inner_suffix in DOUBLE_SUFFIX_MEDIA


def validate_raw_files(
    report: AuditReport,
    valid_video_ids: list[str],
) -> tuple[dict[str, Path], dict[str, list[Path]]]:
    """Validation 4: strict one-to-one files, covers, orphan/temp/double files."""
    raw_dir = report.root / "data" / "raw_videos"
    files: list[Path] = []
    if raw_dir.is_dir():
        try:
            files = sorted(
                (path for path in raw_dir.iterdir() if path.is_file()),
                key=lambda path: (path.name.casefold(), path.name),
            )
        except OSError as exc:
            report.add_error(
                4,
                f"无法遍历 data/raw_videos/：{exc}",
                target="data/raw_videos",
            )
    else:
        report.add_error(
            4,
            "目录不存在：data/raw_videos/",
            target="data/raw_videos",
        )

    actual_by_name = {path.name: path for path in files}
    valid_ids_unique = list(dict.fromkeys(valid_video_ids))
    matched_mp4: dict[str, Path] = {}
    covers_by_video: dict[str, list[Path]] = {}
    allowed_names: set[str] = set()
    case_mismatch_names: set[str] = set()

    for video_id in valid_ids_unique:
        expected_mp4_name = f"{video_id}.mp4"
        exact_mp4 = actual_by_name.get(expected_mp4_name)
        if exact_mp4 is not None:
            matched_mp4[video_id] = exact_mp4
            allowed_names.add(exact_mp4.name)
        else:
            case_matches = [
                path
                for path in files
                if path.name.casefold() == expected_mp4_name.casefold()
            ]
            if case_matches:
                case_mismatch_names.update(path.name for path in case_matches)
                report.add_error(
                    4,
                    f"视频文件名大小写不一致，期望 {expected_mp4_name}，"
                    f"实际：{', '.join(path.name for path in case_matches)}",
                    video_id=video_id,
                    target="data/raw_videos",
                )
            else:
                report.add_error(
                    4,
                    f"缺少对应视频文件 {expected_mp4_name}",
                    video_id=video_id,
                    target="data/raw_videos",
                )

        wanted_cover_stem = f"{video_id}_cover".casefold()
        cover_candidates = [
            path
            for path in files
            if path.suffix
            and path.suffix.casefold() not in TEMP_FILE_SUFFIXES
            and path.stem.casefold() == wanted_cover_stem
        ]
        covers_by_video[video_id] = cover_candidates
        for cover in cover_candidates:
            allowed_names.add(cover.name)

        if not cover_candidates:
            report.add_warning(
                4,
                f"缺少手动封面 {video_id}_cover.*；后续抽帧将自动截取视频 0.5s 画面",
                video_id=video_id,
                target="data/raw_videos",
            )
        elif len(cover_candidates) > 1:
            report.add_warning(
                4,
                "存在多个封面文件："
                + ", ".join(path.name for path in cover_candidates),
                video_id=video_id,
                target="data/raw_videos",
            )

        normalized_manual_suffixes = {
            suffix.casefold() for suffix in report.manual_cover_suffixes
        }
        for cover in cover_candidates:
            if cover.suffix != ".jpg":
                is_supported = cover.suffix.casefold() in normalized_manual_suffixes
                if is_supported:
                    support_text = (
                        "现有 extract_frames.py 支持该后缀"
                        f"（MANUAL_COVER_SUFFIXES={report.manual_cover_suffixes!r}，"
                        "按大小写不敏感匹配）"
                    )
                else:
                    support_text = (
                        "现有 extract_frames.py 不支持该后缀，抽帧时会被忽略"
                        f"（MANUAL_COVER_SUFFIXES={report.manual_cover_suffixes!r}）"
                    )
                report.add_warning(
                    4,
                    f"封面后缀不是 .jpg（实际后缀 {cover.suffix!r}）：{cover.name}；"
                    + support_text,
                    video_id=video_id,
                    target=cover.name,
                )

    # Reverse scan every real file in raw_videos.
    for path in files:
        suffix_lower = path.suffix.casefold()
        is_temp = suffix_lower in TEMP_FILE_SUFFIXES
        is_double = _is_double_suffix(path.name)

        if is_temp and is_double:
            report.add_error(
                4,
                "临时/不支持格式文件且为双后缀，不在 CSV 预期文件集合中",
                target=path.name,
            )
        elif is_temp:
            report.add_error(
                4,
                f"发现临时文件或不应存在的格式（{path.suffix}）",
                target=path.name,
            )
        elif is_double:
            report.add_error(
                4,
                "发现双后缀文件（不在 CSV 预期文件集合中）",
                target=path.name,
            )
        elif path.name in allowed_names:
            continue
        elif path.name in case_mismatch_names:
            # Already reported as a case-mismatch ERROR above.
            continue
        else:
            report.add_error(
                4,
                "孤儿文件（不在 CSV 对应文件集合中）",
                target=path.name,
            )

    return matched_mp4, covers_by_video


def _probe_one_video(ffprobe: Path, video_path: Path, video_id: str) -> ProbeResult:
    try:
        size = video_path.stat().st_size
    except OSError as exc:
        return ProbeResult(video_id=video_id, ok=False, error=f"无法读取文件信息：{exc}")

    if size == 0:
        return ProbeResult(video_id=video_id, ok=False, error="文件体积为 0")

    command = [
        str(ffprobe),
        "-v",
        "error",
        "-print_format",
        "json",
        "-show_format",
        "-show_streams",
        str(video_path),
    ]
    try:
        result = subprocess.run(
            command,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=120,
            check=False,
            stdin=subprocess.DEVNULL,
        )
    except subprocess.TimeoutExpired:
        return ProbeResult(video_id=video_id, ok=False, error="ffprobe 超时（120s）")
    except OSError as exc:
        return ProbeResult(video_id=video_id, ok=False, error=f"无法启动 ffprobe：{exc}")

    if result.returncode != 0:
        detail = (result.stderr or "").strip()
        if not detail:
            detail = f"ffprobe 返回退出码 {result.returncode}"
        return ProbeResult(video_id=video_id, ok=False, error=f"ffprobe 无法解析：{detail}")

    try:
        payload = json.loads(result.stdout or "{}")
    except json.JSONDecodeError as exc:
        return ProbeResult(
            video_id=video_id,
            ok=False,
            error=f"ffprobe 输出不是合法 JSON：{exc}",
        )

    streams = payload.get("streams")
    if not isinstance(streams, list):
        streams = []
    format_info = payload.get("format")
    if not isinstance(format_info, dict):
        format_info = {}

    video_streams = [
        stream
        for stream in streams
        if isinstance(stream, dict) and stream.get("codec_type") == "video"
    ]
    if not video_streams:
        return ProbeResult(video_id=video_id, ok=False, error="缺失视频流")

    video_stream = video_streams[0]
    has_audio = any(
        isinstance(stream, dict) and stream.get("codec_type") == "audio"
        for stream in streams
    )

    duration: float | None = None
    candidates: list[object] = [format_info.get("duration")]
    candidates.extend(
        stream.get("duration")
        for stream in streams
        if isinstance(stream, dict) and stream.get("codec_type") == "video"
    )
    for candidate in candidates:
        if candidate in (None, "", "N/A"):
            continue
        try:
            parsed_duration = float(candidate)
        except (TypeError, ValueError):
            continue
        if parsed_duration > 0:
            duration = parsed_duration
            break

    if duration is None:
        return ProbeResult(
            video_id=video_id,
            ok=False,
            has_audio=has_audio,
            error="ffprobe 未能提取到有效视频时长",
        )

    width_value = video_stream.get("width")
    height_value = video_stream.get("height")
    try:
        width = int(width_value)
        height = int(height_value)
    except (TypeError, ValueError):
        width = 0
        height = 0

    if width <= 0 or height <= 0:
        return ProbeResult(
            video_id=video_id,
            ok=False,
            duration=duration,
            has_audio=has_audio,
            error=f"视频流分辨率无效（width={width_value!r}, height={height_value!r}）",
        )

    return ProbeResult(
        video_id=video_id,
        ok=True,
        duration=duration,
        width=width,
        height=height,
        has_audio=has_audio,
    )


def validate_media_health(
    report: AuditReport,
    matched_mp4: dict[str, Path],
    covers_by_video: dict[str, list[Path]],
    ffprobe: Path | None = None,
) -> None:
    """Validation 5: ffprobe video health and Pillow cover verification."""
    ordered_ids = sorted(matched_mp4)
    if ffprobe is None:
        ffprobe = find_ffprobe()
    if ffprobe is None:
        report.add_error(
            5,
            "未找到 ffprobe 可执行文件（已检查 PATH 与 "
            "%LOCALAPPDATA%\\Microsoft\\WinGet\\Links\\ffprobe.exe）",
        )
    else:
        results: dict[str, ProbeResult] = {}
        with ThreadPoolExecutor(max_workers=4) as executor:
            future_map = {
                video_id: executor.submit(
                    _probe_one_video,
                    ffprobe,
                    matched_mp4[video_id],
                    video_id,
                )
                for video_id in ordered_ids
            }
            for video_id in ordered_ids:
                try:
                    results[video_id] = future_map[video_id].result()
                except Exception as exc:  # defensive: keep audit complete
                    results[video_id] = ProbeResult(
                        video_id=video_id,
                        ok=False,
                        error=f"探测线程异常：{exc}",
                    )

        for video_id in ordered_ids:
            probe = results[video_id]
            report.probe_results[video_id] = probe
            if not probe.ok:
                report.add_error(
                    5,
                    probe.error,
                    video_id=video_id,
                    target=matched_mp4[video_id].name,
                )
                continue

            assert probe.duration is not None
            if probe.duration < 30 or probe.duration > 150:
                report.add_warning(
                    5,
                    f"时长 {probe.duration:.3f}s 超出建议范围 30-150s",
                    video_id=video_id,
                    target=matched_mp4[video_id].name,
                )
            if (
                probe.width is not None
                and probe.height is not None
                and probe.width < 360
                and probe.height < 360
            ):
                report.add_warning(
                    5,
                    f"分辨率 {probe.width}x{probe.height}，宽和高均小于 360px",
                    video_id=video_id,
                    target=matched_mp4[video_id].name,
                )
            if not probe.has_audio:
                report.add_warning(
                    5,
                    "未检测到音轨（无 codec_type=audio，提前预警无法做 ASR）",
                    video_id=video_id,
                    target=matched_mp4[video_id].name,
                )

    # Cover verification: check every matching cover file in video_id order.
    for video_id in sorted(covers_by_video):
        for cover in sorted(covers_by_video[video_id], key=lambda p: p.name.casefold()):
            try:
                size = cover.stat().st_size
            except OSError as exc:
                report.add_error(
                    5,
                    f"无法读取封面文件信息：{exc}",
                    video_id=video_id,
                    target=cover.name,
                )
                continue

            if size == 0:
                report.add_error(
                    5,
                    "封面文件体积为 0",
                    video_id=video_id,
                    target=cover.name,
                )
                continue

            actual_format: str | None = None
            try:
                with Image.open(cover) as image:
                    actual_format = image.format
                    image.verify()
            except Exception as exc:
                report.add_error(
                    5,
                    f"封面损坏或无法打开（Pillow verify 失败）：{exc}",
                    video_id=video_id,
                    target=cover.name,
                )
                continue

            expected_format = SUFFIX_TO_PIL_FORMAT.get(cover.suffix.casefold())
            if expected_format is None:
                report.add_warning(
                    5,
                    f"封面后缀 {cover.suffix!r} 无法映射到已知图片格式"
                    f"（底层真实格式：{actual_format or '未知'}）",
                    video_id=video_id,
                    target=cover.name,
                )
            elif (actual_format or "").upper() != expected_format:
                report.add_warning(
                    5,
                    f"封面后缀为 {cover.suffix!r}，但底层真实格式为 "
                    f"{actual_format or '未知'}（期望 {expected_format}）；"
                    "格式与后缀不一致，后续按后缀处理可能导致解码/转码异常，"
                    "建议统一转为真实 JPEG",
                    video_id=video_id,
                    target=cover.name,
                )


def _md5_file(path: Path) -> str:
    digest = hashlib.md5()
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def validate_duplicates(
    report: AuditReport,
    matched_mp4: dict[str, Path],
) -> None:
    """Validation 6: MD5 duplicate videos; duplicate titles/URLs/BV numbers."""
    md5_groups: dict[str, list[str]] = defaultdict(list)
    for video_id in sorted(matched_mp4):
        try:
            digest = _md5_file(matched_mp4[video_id])
        except OSError as exc:
            report.add_error(
                6,
                f"无法计算 MP4 MD5：{exc}",
                video_id=video_id,
                target=matched_mp4[video_id].name,
            )
            continue
        md5_groups[digest].append(video_id)

    for digest, video_ids in sorted(md5_groups.items()):
        if len(video_ids) > 1:
            report.add_error(
                6,
                f"不同 video_id 的 MP4 内容完全相同（MD5 重复）：{digest}；"
                f"video_id：{', '.join(video_ids)}",
                video_id=", ".join(video_ids),
                target="data/raw_videos",
            )

    title_groups: dict[str, list[CsvRecord]] = defaultdict(list)
    url_groups: dict[str, list[CsvRecord]] = defaultdict(list)
    bv_groups: dict[str, list[CsvRecord]] = defaultdict(list)

    for record in report.records:
        title = record.value("title")
        if title.strip():
            title_groups[title].append(record)

        url = record.value("source_url")
        if url.strip():
            url_groups[url].append(record)
            seen_bv_for_record: set[str] = set()
            for match in BV_PATTERN.findall(url):
                normalized_bv = match.upper()
                if normalized_bv in seen_bv_for_record:
                    continue
                seen_bv_for_record.add(normalized_bv)
                bv_groups[normalized_bv].append(record)

    def record_list_text(records: list[CsvRecord]) -> str:
        return "、".join(
            f"{record.value('video_id') or '无 video_id'}（行 {record.line}）"
            for record in records
        )

    for title, records in sorted(title_groups.items()):
        if len(records) > 1:
            preview = title if len(title) <= 60 else title[:57] + "..."
            report.add_warning(
                6,
                f"CSV 中存在重复的非空 title（共 {len(records)} 条）："
                f"{record_list_text(records)}；内容：{preview!r}",
                target="data/metadata.csv",
            )

    for url, records in sorted(url_groups.items()):
        if len(records) > 1:
            preview = url if len(url) <= 100 else url[:97] + "..."
            report.add_warning(
                6,
                f"CSV 中存在重复的非空 source_url（共 {len(records)} 条）："
                f"{record_list_text(records)}；URL：{preview}",
                target="data/metadata.csv",
            )

    for bv, records in sorted(bv_groups.items()):
        if len(records) > 1:
            report.add_warning(
                6,
                f"CSV 中 B 站链接存在相同 BV 号 {bv}（共 {len(records)} 条）："
                f"{record_list_text(records)}",
                target="data/metadata.csv",
            )


def _asr_is_valid(path: Path) -> tuple[bool, str]:
    if not path.is_file():
        return False, "缺失"
    try:
        if path.stat().st_size == 0:
            return False, "为空"
        text = path.read_bytes().decode("utf-8", errors="replace")
    except OSError:
        return False, "无法读取"
    if not text.strip():
        return False, "为空"
    return True, ""


def _keyframes_status(directory: Path) -> tuple[int, list[str], list[str], bool]:
    """Return (complete_count, missing_names, empty_names, directory_exists)."""
    if not directory.is_dir():
        return 0, list(FRAME_FILENAMES), [], False
    try:
        actual_names = {
            child.name for child in directory.iterdir() if child.is_file()
        }
    except OSError:
        return 0, list(FRAME_FILENAMES), [], True

    complete = 0
    missing: list[str] = []
    empty: list[str] = []
    for name in FRAME_FILENAMES:
        if name not in actual_names:
            missing.append(name)
            continue
        try:
            size = (directory / name).stat().st_size
        except OSError:
            missing.append(name)
            continue
        if size <= 0:
            empty.append(name)
        else:
            complete += 1
    return complete, missing, empty, True


def validate_progress(report: AuditReport) -> None:
    """Validation 7: protect VID_001~010; summarize VID_011~063 progress."""
    raw_asr_dir = report.root / "data" / "raw_asr"
    keyframes_root = report.root / "data" / "keyframes"
    stats = ProgressStats()

    for video_id in PROTECTED_VIDEO_IDS:
        problems: list[str] = []
        asr_path = raw_asr_dir / f"{video_id}.txt"
        asr_ok, asr_problem = _asr_is_valid(asr_path)
        if asr_ok:
            stats.protected_asr_ok += 1
        else:
            problems.append(
                f"ASR 文件{asr_problem}：data/raw_asr/{video_id}.txt"
            )

        keyframe_dir = keyframes_root / video_id
        complete, missing, empty, directory_exists = _keyframes_status(keyframe_dir)
        if complete == len(FRAME_FILENAMES):
            stats.protected_frames_ok += 1
        else:
            if not directory_exists:
                problems.append(
                    f"关键帧目录缺失：data/keyframes/{video_id}/"
                    f"（需 {', '.join(FRAME_FILENAMES)}）"
                )
            else:
                if missing:
                    problems.append(
                        "关键帧缺失："
                        + ", ".join(missing)
                        + f"（目录 data/keyframes/{video_id}/）"
                    )
                if empty:
                    problems.append(
                        "关键帧文件为空："
                        + ", ".join(empty)
                        + f"（目录 data/keyframes/{video_id}/）"
                    )

        if problems:
            stats.protected_broken_ids.append(video_id)
            report.add_error(
                7,
                "存量探路样本保护异常：" + "；".join(problems),
                video_id=video_id,
                target=f"data/raw_asr/{video_id}.txt, data/keyframes/{video_id}/",
            )
        else:
            stats.protected_complete_ids.append(video_id)

    stats.remaining_total = len(REMAINING_VIDEO_IDS)
    for video_id in REMAINING_VIDEO_IDS:
        complete, _, _, directory_exists = _keyframes_status(
            keyframes_root / video_id
        )
        if complete < len(FRAME_FILENAMES):
            stats.remaining_frames_incomplete += 1
            if directory_exists and complete == 0:
                # Directory may contain only invalid/nonexistent expected files.
                stats.remaining_frames_none += 1
            else:
                stats.remaining_frames_partial += 1
        else:
            stats.remaining_frames_complete += 1

        asr_file = raw_asr_dir / f"{video_id}.txt"
        if asr_file.is_file():
            stats.remaining_asr_ok += 1
        else:
            stats.remaining_asr_missing += 1

    report.progress = stats


def _display_width(text: str) -> int:
    width = 0
    for char in str(text):
        width += 2 if unicodedata.east_asian_width(char) in {"W", "F"} else 1
    return width


def _pad_cell(text: str, width: int, right_align: bool = False) -> str:
    text = str(text)
    padding = max(0, width - _display_width(text))
    if right_align:
        return " " * padding + text
    return text + " " * padding


def _render_platform_table(report: AuditReport) -> list[str]:
    records = report.records
    grand_total = len(records)

    matrix: dict[tuple[str, str], int] = defaultdict(int)
    group_values: list[str] = []
    platform_values: list[str] = []

    for record in records:
        group = record.value("sample_group")
        platform = record.value("platform")
        matrix[(group, platform)] += 1
        if group not in group_values:
            group_values.append(group)
        if platform not in platform_values:
            platform_values.append(platform)

    ordered_groups = list(ALLOWED_GROUPS)
    extra_groups = sorted(
        (value for value in group_values if value not in ALLOWED_GROUP_SET),
        key=lambda item: (item.strip() == "", item.casefold(), item),
    )
    ordered_groups.extend(extra_groups)
    if not ordered_groups:
        ordered_groups = list(ALLOWED_GROUPS)

    ordered_platforms = sorted(
        platform_values,
        key=lambda item: (item.strip() == "", item.casefold(), item),
    )

    def group_label(value: str) -> str:
        return "（空/无效）" if value == "" else value

    def platform_label(value: str) -> str:
        return "（空）" if value == "" else value

    headers = ["sample_group"] + [platform_label(value) for value in ordered_platforms]
    headers.extend(["合计", "占比"])

    rows: list[list[str]] = []
    for group in ordered_groups:
        row_counts = [matrix.get((group, platform), 0) for platform in ordered_platforms]
        row_total = sum(row_counts)
        percent = (row_total / grand_total * 100.0) if grand_total else 0.0
        rows.append(
            [group_label(group)]
            + [str(count) for count in row_counts]
            + [str(row_total), f"{percent:.1f}%"]
        )

    column_totals = [
        sum(matrix.get((group, platform), 0) for group in ordered_groups)
        for platform in ordered_platforms
    ]
    total_row = (
        ["合计"]
        + [str(count) for count in column_totals]
        + [str(grand_total), "100.0%" if grand_total else "0.0%"]
    )
    rows.append(total_row)

    percent_row = (
        ["列占比"]
        + [
            f"{(count / grand_total * 100.0) if grand_total else 0.0:.1f}%"
            for count in column_totals
        ]
        + ["100.0%" if grand_total else "0.0%", "100.0%" if grand_total else "0.0%"]
    )
    rows.append(percent_row)

    widths = [
        max(
            _display_width(header),
            max((_display_width(row[index]) for row in rows), default=0),
        )
        for index, header in enumerate(headers)
    ]

    lines: list[str] = []
    header_line = " | ".join(
        _pad_cell(header, widths[index])
        for index, header in enumerate(headers)
    )
    separator = "-+-".join("-" * width for width in widths)
    lines.append(header_line)
    lines.append(separator)
    for row in rows:
        line_cells = []
        for index, cell in enumerate(row):
            right_align = index > 0
            line_cells.append(_pad_cell(cell, widths[index], right_align=right_align))
        lines.append(" | ".join(line_cells))
    lines.append(
        f"总计：{grand_total} 条；行占比与列占比均以总计 {grand_total} 条为分母"
    )
    return lines


def _render_duration_stats(report: AuditReport) -> list[str]:
    successful = [
        result
        for result in report.probe_results.values()
        if result.ok and result.duration is not None
    ]
    successful.sort(key=lambda result: result.video_id)
    if not successful:
        return [
            "- 有效探测条数：0",
            "- 最短时长：无有效探测数据",
            "- 最长时长：无有效探测数据",
            "- 平均时长：无有效探测数据",
            "- 区间分布：<30s: 0 | 30-60s: 0 | 60-90s: 0 | 90-120s: 0 | 120-150s: 0 | >150s: 0",
        ]

    shortest = min(successful, key=lambda result: (result.duration, result.video_id))
    longest = max(successful, key=lambda result: (result.duration, result.video_id))
    average = sum(result.duration or 0.0 for result in successful) / len(successful)

    buckets = Counter()
    for result in successful:
        duration = result.duration or 0.0
        if duration < 30:
            buckets["<30s"] += 1
        elif duration < 60:
            buckets["30-60s"] += 1
        elif duration < 90:
            buckets["60-90s"] += 1
        elif duration < 120:
            buckets["90-120s"] += 1
        elif duration <= 150:
            buckets["120-150s"] += 1
        else:
            buckets[">150s"] += 1

    order = ["<30s", "30-60s", "60-90s", "90-120s", "120-150s", ">150s"]
    bucket_text = " | ".join(f"{label}: {buckets[label]}" for label in order)
    return [
        f"- 有效探测条数：{len(successful)}",
        f"- 最短时长：{shortest.duration:.3f}s（{shortest.video_id}）",
        f"- 最长时长：{longest.duration:.3f}s（{longest.video_id}）",
        f"- 平均时长：{average:.3f}s",
        f"- 区间分布：{bucket_text}",
    ]


def _render_progress(report: AuditReport) -> list[str]:
    stats = report.progress
    protected_total = len(PROTECTED_VIDEO_IDS)
    lines: list[str] = []

    protected_complete_ok = (
        len(stats.protected_complete_ids) == protected_total
        and not stats.protected_broken_ids
    )
    lines.append(
        f"- VID_001 ~ VID_010 存量探路样本保护："
        f"ASR 正常 {stats.protected_asr_ok}/{protected_total}，"
        f"关键帧完整 {stats.protected_frames_ok}/{protected_total}，"
        f"总计完整 {len(stats.protected_complete_ids)}/{protected_total}"
    )
    if protected_complete_ok:
        lines.append("- VID_001 ~ VID_010 保护状态：全部通过（无缺失/空文件）")
    else:
        lines.append(
            "- VID_001 ~ VID_010 保护异常编号："
            + (", ".join(stats.protected_broken_ids) if stats.protected_broken_ids else "无")
        )

    lines.append(
        f"- VID_011 ~ VID_063 共 {stats.remaining_total} 条："
        f"尚未抽帧（不足 6 张）{stats.remaining_frames_incomplete} 条；"
        f"尚未提供 ASR（无 .txt）{stats.remaining_asr_missing} 条"
    )
    lines.append(
        f"- VID_011 ~ VID_063 当前已完整抽帧 "
        f"{stats.remaining_frames_complete}/{stats.remaining_total}，"
        f"已提供 ASR {stats.remaining_asr_ok}/{stats.remaining_total}"
    )
    return lines


def _print_issue_section(title: str, issues: list[Issue]) -> None:
    print(title)
    if not issues:
        print("0 项异常")
        return

    ordered = sorted(
        issues,
        key=lambda issue: (
            issue.check,
            issue.line if issue.line is not None else 10**9,
            issue.video_id,
            issue.target,
            issue.message,
        ),
    )
    print(f"共 {len(ordered)} 项异常：")
    for index, issue in enumerate(ordered, start=1):
        location_parts: list[str] = []
        if issue.line is not None:
            location_parts.append(f"行 {issue.line}")
        if issue.video_id:
            location_parts.append(issue.video_id)
        if issue.target:
            location_parts.append(issue.target)
        location = " | ".join(location_parts)
        prefix = f"{index:02d}. [校验{issue.check}]"
        if location:
            prefix += f" {location}"
        print(f"{prefix}：{issue.message}")


def run_audit(
    root: Path,
    *,
    ffprobe: Path | None = None,
) -> AuditReport:
    """Run all 7 validations read-only and return a structured report."""
    root = Path(root)
    report = AuditReport(root=root)
    report.manual_cover_suffixes = load_manual_cover_suffixes(root)

    header, column_map, records = validate_csv(report)
    _ = header, column_map
    report.records = records
    report.data_row_count = len(records)

    validate_video_ids(report)
    validate_enums_and_platforms(report)

    valid_video_ids: list[str] = []
    for record in records:
        video_id = record.value("video_id")
        if VIDEO_ID_PATTERN.fullmatch(video_id):
            valid_video_ids.append(video_id)

    matched_mp4, covers_by_video = validate_raw_files(report, valid_video_ids)

    validate_media_health(
        report,
        matched_mp4,
        covers_by_video,
        ffprobe=Path(ffprobe) if ffprobe is not None else None,
    )

    validate_duplicates(report, matched_mp4)
    validate_progress(report)

    return report


def print_report(report: AuditReport) -> None:
    """Print the required three report sections."""
    _print_issue_section(
        "【阻断级错误 ERROR（必须修复后才能抽帧与转写）】",
        report.errors,
    )
    print()
    _print_issue_section(
        "【风险提示 WARNING（需人工确认或一键规整）】",
        report.warnings,
    )
    print()
    print("【63 条评测集分布交叉表】")
    print()
    print("[sample_group × platform 交叉表]")
    for line in _render_platform_table(report):
        print(line)

    print()
    print("[时长分布统计]")
    for line in _render_duration_stats(report):
        print(line)

    print()
    print("[存量探路样本保护与当前进度]")
    for line in _render_progress(report):
        print(line)


def build_argument_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="严格只读的全量评测数据集体检脚本（7 项校验）"
    )
    parser.add_argument(
        "--root",
        type=Path,
        default=PROJECT_ROOT,
        help="项目根目录（默认：脚本所在项目根目录）",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    configure_utf8_output()
    args = build_argument_parser().parse_args(argv)
    report = run_audit(Path(args.root))
    print_report(report)
    return 1 if report.errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
