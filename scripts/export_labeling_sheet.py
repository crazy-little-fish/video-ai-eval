"""Export blind labeling helper files from the governance SQLite database.

Only the Python standard library is used.  The database is opened in read-only
mode and only ``video_id, title, duration_sec, asr_text`` are queried, so no
grouping hints (such as ``sample_group``) ever reach the exported files.

Usage:
    python -B scripts/export_labeling_sheet.py [--db PATH] [--md PATH] [--csv PATH]
"""

from __future__ import annotations

import argparse
import csv
import sqlite3
import sys
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = PROJECT_ROOT / "data"
DEFAULT_DB_PATH = DATA_DIR / "governance.db"
DEFAULT_MD_PATH = DATA_DIR / "asr_preview.md"
DEFAULT_CSV_PATH = DATA_DIR / "gt_labeling.csv"

CSV_HEADER = (
    "video_id",
    "title",
    "duration_sec",
    "gt_clickbait",
    "gt_ai_slop",
    "gt_reason",
)

QUERY_SQL = (
    "SELECT video_id, title, duration_sec, asr_text "
    "FROM videos_dataset ORDER BY video_id ASC"
)


def configure_utf8_output() -> None:
    """Make Windows console streams safe for Chinese output."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except (AttributeError, OSError, ValueError):
            pass


def clean_asr_text(value: object) -> str:
    """Normalize line endings and trim surrounding/line whitespace."""
    if value is None:
        return ""
    text = str(value).replace("\r\n", "\n").replace("\r", "\n")
    lines = [line.strip() for line in text.split("\n")]
    return "\n".join(lines).strip()


def count_effective_chars(text: str) -> int:
    """Count non-whitespace characters in *text*."""
    return sum(1 for char in text if not char.isspace())


def format_duration_md(duration_sec: object) -> str:
    if duration_sec is None:
        return "N/A"
    return f"{float(duration_sec):.2f} 秒"


def format_duration_csv(duration_sec: object) -> str:
    if duration_sec is None:
        return ""
    return f"{float(duration_sec):.2f}"


def fetch_rows(db_path: Path) -> list[tuple[object, object, object, object]]:
    """Query the dataset read-only, returning rows ordered by video_id."""
    db_uri = db_path.resolve().as_uri() + "?mode=ro"
    conn = sqlite3.connect(db_uri, uri=True)
    try:
        return conn.execute(QUERY_SQL).fetchall()
    finally:
        conn.close()


def export_labeling_sheet(
    db_path: Path = DEFAULT_DB_PATH,
    md_path: Path = DEFAULT_MD_PATH,
    csv_path: Path = DEFAULT_CSV_PATH,
) -> int:
    """Export the blind Markdown preview and CSV labeling template.

    Returns the number of exported rows.
    """
    db_path = Path(db_path)
    md_path = Path(md_path)
    csv_path = Path(csv_path)

    rows = fetch_rows(db_path)

    md_path.parent.mkdir(parents=True, exist_ok=True)
    csv_path.parent.mkdir(parents=True, exist_ok=True)

    blocks: list[str] = []
    csv_rows: list[tuple[str, str, str, str, str, str]] = []

    for video_id, title, duration_sec, asr_text in rows:
        video_id_text = "" if video_id is None else str(video_id)
        title_text = "" if title is None else str(title)
        cleaned_asr = clean_asr_text(asr_text)
        asr_chars = count_effective_chars(cleaned_asr)
        asr_body = cleaned_asr if cleaned_asr else "（无口播 / 纯 BGM）"

        block_lines = [
            f"## {video_id_text}",
            f"- **标题**：{title_text}",
            f"- **时长**：{format_duration_md(duration_sec)}",
            f"- **ASR 字数**：{asr_chars} 字",
            "",
            asr_body,
        ]
        blocks.append("\n".join(block_lines))

        csv_rows.append(
            (
                video_id_text,
                title_text,
                format_duration_csv(duration_sec),
                "",
                "",
                "",
            )
        )

    md_content = (
        f"# 盲标阅读预览（共 {len(rows)} 条）\n\n"
        + "\n\n---\n\n".join(blocks)
        + ("\n" if blocks else "")
    )
    md_path.write_text(md_content, encoding="utf-8")

    with csv_path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(CSV_HEADER)
        writer.writerows(csv_rows)

    return len(rows)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="导出盲标辅助文件（asr_preview.md 与 gt_labeling.csv）"
    )
    parser.add_argument("--db", type=Path, default=DEFAULT_DB_PATH, help="SQLite 数据库路径")
    parser.add_argument("--md", type=Path, default=DEFAULT_MD_PATH, help="Markdown 导出路径")
    parser.add_argument("--csv", type=Path, default=DEFAULT_CSV_PATH, help="CSV 导出路径")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    configure_utf8_output()
    args = parse_args(argv)
    try:
        count = export_labeling_sheet(args.db, args.md, args.csv)
    except (sqlite3.Error, OSError) as exc:
        print(f"错误：导出失败：{exc}", file=sys.stderr)
        return 1

    print("导出完成：")
    print(f"- 导出条数：{count}")
    print(f"- Markdown 预览：{args.md}")
    print(f"- CSV 标注表：{args.csv}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
