"""Day 5: 幂等冻结评测集并校准 sample_group。

用法：
    python -B scripts/freeze_dataset.py [--db PATH]
"""

from __future__ import annotations

import argparse
import sqlite3
import sys
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DB_PATH = PROJECT_ROOT / "data" / "governance.db"

SAMPLE_GROUPS = (
    "normal",
    "hard_negative",
    "violation_clickbait",
    "violation_ai_slop",
    "violation_both",
)
HARD_NEGATIVE_OVERRIDES = frozenset({"VID_031", "VID_032"})
REQUIRED_COLUMNS = frozenset(
    {"video_id", "sample_group", "gt_clickbait", "gt_ai_slop"}
)


def configure_utf8_output() -> None:
    """Make Windows console streams safe for Chinese output."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except (AttributeError, OSError, ValueError):
            pass


def calibrated_group(
    video_id: str,
    gt_clickbait: int,
    gt_ai_slop: int,
    init_sample_group: str | None,
) -> str:
    """Return the frozen sample_group derived from GT and the initial backup."""
    labels = (gt_clickbait, gt_ai_slop)
    if labels == (1, 0):
        return "violation_clickbait"
    if labels == (0, 1):
        return "violation_ai_slop"
    if labels == (1, 1):
        return "violation_both"
    if labels == (0, 0):
        if init_sample_group == "hard_negative" or video_id in HARD_NEGATIVE_OVERRIDES:
            return "hard_negative"
        return "normal"
    raise ValueError(f"非法 GT 标签组合：{labels!r}")


def format_percentage(count: int, total: int) -> str:
    return "N/A" if total == 0 else f"{count / total:.2%}"


def freeze_database(db_path: Path) -> int:
    """Back up initial groups and calibrate the dataset in one transaction."""
    if not db_path.is_file():
        print(f"错误：数据库不存在：{db_path}", file=sys.stderr)
        return 1

    conn: sqlite3.Connection | None = None
    added_column = False
    backfilled = 0
    changed = 0
    try:
        # isolation_level=None lets us put ALTER TABLE, backfill and calibration
        # in the same explicit transaction, so validation failures roll back all.
        conn = sqlite3.connect(db_path, isolation_level=None)
        conn.execute("PRAGMA busy_timeout = 5000")
        conn.execute("BEGIN IMMEDIATE")

        columns = {
            str(row[1]) for row in conn.execute("PRAGMA table_info(videos_dataset)")
        }
        if not columns:
            raise sqlite3.OperationalError("videos_dataset 表不存在")
        missing = sorted(REQUIRED_COLUMNS - columns)
        if missing:
            raise sqlite3.OperationalError(
                f"videos_dataset 缺少必需列：{', '.join(missing)}"
            )

        if "init_sample_group" not in columns:
            conn.execute(
                "ALTER TABLE videos_dataset ADD COLUMN init_sample_group TEXT"
            )
            added_column = True

        cursor = conn.execute(
            "UPDATE videos_dataset SET init_sample_group = sample_group "
            "WHERE init_sample_group IS NULL"
        )
        backfilled = cursor.rowcount

        rows = conn.execute(
            "SELECT video_id, sample_group, init_sample_group, "
            "gt_clickbait, gt_ai_slop FROM videos_dataset ORDER BY video_id ASC"
        ).fetchall()

        issues: list[str] = []
        for video_id, _old_group, _init_group, gt_cb, gt_ai in rows:
            for field_name, value in (
                ("gt_clickbait", gt_cb),
                ("gt_ai_slop", gt_ai),
            ):
                if value is None:
                    issues.append(
                        f"video_id={video_id}：{field_name} 为空值（NULL）"
                    )
                elif type(value) is not int or value not in (0, 1):
                    issues.append(
                        f"video_id={video_id}：{field_name} 必须为整数 0 或 1，"
                        f"实际为 {value!r}"
                    )

        if issues:
            conn.rollback()
            print(
                "错误：GT 标签校验失败，已回滚；未修改 sample_group 或备份列。",
                file=sys.stderr,
            )
            for issue in issues:
                print(f"  - {issue}", file=sys.stderr)
            return 1

        calibrated_rows: list[tuple[str, str, int, int]] = []
        for video_id, old_group, init_group, gt_cb, gt_ai in rows:
            new_group = calibrated_group(video_id, gt_cb, gt_ai, init_group)
            calibrated_rows.append((video_id, new_group, gt_cb, gt_ai))
            if old_group != new_group:
                conn.execute(
                    "UPDATE videos_dataset SET sample_group = ? WHERE video_id = ?",
                    (new_group, video_id),
                )
                changed += 1

        conn.commit()
    except sqlite3.Error as exc:
        if conn is not None and conn.in_transaction:
            conn.rollback()
        print(f"错误：冻结评测集失败，已回滚：{exc}", file=sys.stderr)
        return 1
    finally:
        if conn is not None:
            conn.close()

    total = len(calibrated_rows)
    group_counts = {group: 0 for group in SAMPLE_GROUPS}
    for _video_id, group, _gt_cb, _gt_ai in calibrated_rows:
        group_counts[group] += 1
    clickbait_count = sum(gt_cb == 1 for _, _, gt_cb, _ in calibrated_rows)
    ai_slop_count = sum(gt_ai == 1 for _, _, _, gt_ai in calibrated_rows)

    print(f"数据库：{db_path}")
    if added_column:
        print("已新增列：init_sample_group")
    else:
        print("列已存在：init_sample_group")
    print(f"本次回填 init_sample_group：{backfilled} 条")
    print("\n冻结后 sample_group 分布：")
    print(f"{'sample_group':<24} {'条数':>6} {'占比':>10}")
    print("-" * 44)
    for group in SAMPLE_GROUPS:
        count = group_counts[group]
        print(
            f"{group:<24} {count:>6} {format_percentage(count, total):>10}"
        )
    print("-" * 44)
    print(f"总样本数：{total}")
    print(
        f"gt_clickbait = 1：{clickbait_count} 条，"
        f"占比 {format_percentage(clickbait_count, total)}"
    )
    print(
        f"gt_ai_slop = 1：{ai_slop_count} 条，"
        f"占比 {format_percentage(ai_slop_count, total)}"
    )
    print(f"本次 sample_group 变更：{changed} 条")
    return 0


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="幂等冻结评测集，并根据冻结 GT 校准 sample_group。"
    )
    parser.add_argument(
        "--db",
        type=Path,
        default=DEFAULT_DB_PATH,
        help=f"SQLite 数据库路径（默认：{DEFAULT_DB_PATH}）",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    configure_utf8_output()
    args = parse_args(argv)
    return freeze_database(args.db)


if __name__ == "__main__":
    raise SystemExit(main())
