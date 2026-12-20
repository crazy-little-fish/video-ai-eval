"""Validate and import blind Ground Truth labels into the governance database.

Only the Python standard library is used.  All validation problems are
collected before any database write; if there is even one issue, the database
is left completely untouched.  When validation passes, only ``gt_clickbait``,
``gt_ai_slop`` and ``gt_reason`` are updated in a single transaction.

Usage:
    python -B scripts/import_gt.py [--csv PATH] [--db PATH]
"""

from __future__ import annotations

import argparse
import csv
import io
import re
import sqlite3
import sys
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = PROJECT_ROOT / "data"
DEFAULT_CSV_PATH = DATA_DIR / "gt_labeling.csv"
DEFAULT_DB_PATH = DATA_DIR / "governance.db"

EXPECTED_HEADER = (
    "video_id",
    "title",
    "duration_sec",
    "gt_clickbait",
    "gt_ai_slop",
    "gt_reason",
)

GROUP_EXPECTED: dict[str, tuple[int, int]] = {
    "normal": (0, 0),
    "hard_negative": (0, 0),
    "violation_clickbait": (1, 0),
    "violation_ai_slop": (0, 1),
    "violation_both": (1, 1),
}

GT_ORDER = ((0, 0), (1, 0), (0, 1), (1, 1))

UPDATE_SQL = (
    "UPDATE videos_dataset SET gt_clickbait = ?, gt_ai_slop = ?, "
    "gt_reason = ? WHERE video_id = ?"
)


class CsvParseError(Exception):
    """Raised when the CSV parser fails at a specific physical line."""

    def __init__(self, line_no: int, message: str) -> None:
        super().__init__(message)
        self.line_no = line_no
        self.message = message


def configure_utf8_output() -> None:
    """Make Windows console streams safe for Chinese output."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except (AttributeError, OSError, ValueError):
            pass


def read_csv_text(csv_path: Path) -> str:
    """Read CSV bytes preferring UTF-8-SIG and falling back to GBK."""
    raw = csv_path.read_bytes()
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return raw.decode("gbk")


def read_csv_records(
    text: str,
) -> list[tuple[int, int, list[str]]]:
    """Parse CSV records while tracking physical start/end line numbers."""
    stream = io.StringIO(text, newline="")
    reader = csv.reader(stream)
    records: list[tuple[int, int, list[str]]] = []
    while True:
        start_line = reader.line_num + 1
        try:
            row = next(reader)
        except StopIteration:
            break
        except csv.Error as exc:
            raise CsvParseError(start_line, str(exc)) from exc
        records.append((start_line, reader.line_num, row))
    return records


def is_blank_record(row: list[str]) -> bool:
    return not row or all(cell.strip() == "" for cell in row)


def fetch_db_video_ids(db_path: Path) -> list[str]:
    """Read the full video_id coverage requirement without modifying the DB."""
    db_uri = db_path.resolve().as_uri() + "?mode=ro"
    conn = sqlite3.connect(db_uri, uri=True)
    try:
        rows = conn.execute(
            "SELECT video_id FROM videos_dataset ORDER BY video_id ASC"
        ).fetchall()
    finally:
        conn.close()
    return [str(row[0]) for row in rows if row[0] is not None]


def format_issue(line_no: int | None, video_id: str, message: str) -> str:
    video_label = video_id if video_id else "（缺失）"
    if line_no is None:
        return f"覆盖校验（video_id={video_label}）：{message}"
    return f"CSV 第 {line_no} 行（video_id={video_label}）：{message}"


def validate_csv(
    records: list[tuple[int, int, list[str]]],
    expected_ids: list[str],
) -> tuple[list[str], dict[str, tuple[int, int, str]]]:
    """Validate all rows and return (issues, parsed_updates_by_video_id)."""
    issues: list[str] = []
    parsed_updates: dict[str, tuple[int, int, str]] = {}
    expected_set = set(expected_ids)

    if not records:
        issues.append(
            format_issue(1, "（表头）", "CSV 文件为空，缺少表头")
        )
        return issues, parsed_updates

    last_nonblank_index = -1
    for index, (_, _, row) in enumerate(records):
        if not is_blank_record(row):
            last_nonblank_index = index

    if last_nonblank_index == -1:
        issues.append(
            format_issue(records[0][0], "（表头）", "CSV 文件为空，缺少表头")
        )
        return issues, parsed_updates

    # Trailing completely blank lines are skipped; earlier blank lines are errors.
    effective_records = records[: last_nonblank_index + 1]
    header_start_line = effective_records[0][0]
    header_row = effective_records[0][2]

    if tuple(header_row) != EXPECTED_HEADER:
        issues.append(
            format_issue(
                header_start_line,
                "（表头）",
                "表头不符：必须严格为 "
                + ",".join(EXPECTED_HEADER)
                + "；实际为 "
                + ",".join(header_row),
            )
        )
        return issues, parsed_updates

    seen_lines: dict[str, list[int]] = {}
    data_records = effective_records[1:]

    for start_line, _end_line, row in data_records:
        if is_blank_record(row):
            issues.append(
                format_issue(start_line, "（空白行）", "CSV 中间存在空白行")
            )
            continue

        video_id = row[0].strip() if row else ""
        row_has_issue = False

        if not video_id:
            issues.append(
                format_issue(start_line, "（缺失）", "video_id 不能为空")
            )
            row_has_issue = True
        else:
            prior_lines = seen_lines.setdefault(video_id, [])
            prior_lines.append(start_line)
            if len(prior_lines) > 1:
                issues.append(
                    format_issue(
                        start_line,
                        video_id,
                        f"video_id 重复（首次出现于第 {prior_lines[0]} 行）",
                    )
                )
                row_has_issue = True
            if video_id not in expected_set:
                issues.append(
                    format_issue(
                        start_line,
                        video_id,
                        "未知 video_id（数据库中不存在）",
                    )
                )
                row_has_issue = True

        if len(row) != len(EXPECTED_HEADER):
            issues.append(
                format_issue(
                    start_line,
                    video_id,
                    f"列数不符：表头 {len(EXPECTED_HEADER)} 列，实际 {len(row)} 列"
                    "（请检查 gt_reason 中是否有未转义英文逗号）",
                )
            )
            continue

        valid_labels: dict[str, int] = {}
        for field_name, column_index in (
            ("gt_clickbait", 3),
            ("gt_ai_slop", 4),
        ):
            raw_value = row[column_index].strip()
            if raw_value not in ("0", "1"):
                issues.append(
                    format_issue(
                        start_line,
                        video_id,
                        f"{field_name} 必须严格为整数 0 或 1"
                        f"（实际为 {row[column_index]!r}）",
                    )
                )
                row_has_issue = True
            else:
                valid_labels[field_name] = int(raw_value)

        gt_reason = row[5]
        compact_reason = re.sub(r"\s+", "", gt_reason)
        if not compact_reason:
            issues.append(
                format_issue(start_line, video_id, "gt_reason 不能为空")
            )
            row_has_issue = True
        elif len(compact_reason) < 6:
            issues.append(
                format_issue(
                    start_line,
                    video_id,
                    f"gt_reason 去除空白后仅 {len(compact_reason)} 字，"
                    "必须 >= 6 字",
                )
            )
            row_has_issue = True

        if not row_has_issue and len(valid_labels) == 2:
            parsed_updates[video_id] = (
                valid_labels["gt_clickbait"],
                valid_labels["gt_ai_slop"],
                gt_reason,
            )

    missing_ids = sorted(expected_set - set(seen_lines))
    for video_id in missing_ids:
        issues.append(
            format_issue(
                None,
                video_id,
                "CSV 未覆盖该 video_id（数据库中存在但 CSV 缺失）",
            )
        )

    return issues, parsed_updates


def read_report_rows(conn: sqlite3.Connection) -> list[tuple[object, ...]]:
    return conn.execute(
        "SELECT video_id, title, sample_group, gt_clickbait, gt_ai_slop, "
        "gt_reason FROM videos_dataset ORDER BY video_id ASC"
    ).fetchall()


def percentage(count: int, total: int) -> float:
    if total <= 0:
        return 0.0
    return count / total * 100.0


def print_report(rows: list[tuple[object, ...]]) -> None:
    total = len(rows)
    overall_match = 0
    clickbait_match = 0
    ai_slop_match = 0
    divergences: list[dict[str, object]] = []
    distribution = {key: 0 for key in GT_ORDER}

    for video_id, title, sample_group, gt_clickbait, gt_ai_slop, gt_reason in rows:
        group_text = "" if sample_group is None else str(sample_group)
        expected = GROUP_EXPECTED.get(group_text)
        try:
            gt_cb = int(gt_clickbait)
        except (TypeError, ValueError):
            gt_cb = gt_clickbait
        try:
            gt_ai = int(gt_ai_slop)
        except (TypeError, ValueError):
            gt_ai = gt_ai_slop

        if (gt_cb, gt_ai) in distribution:
            distribution[(gt_cb, gt_ai)] += 1

        if expected is not None:
            exp_cb, exp_ai = expected
            if gt_cb == exp_cb:
                clickbait_match += 1
            if gt_ai == exp_ai:
                ai_slop_match += 1
            if gt_cb == exp_cb and gt_ai == exp_ai:
                overall_match += 1
            else:
                divergences.append(
                    {
                        "video_id": video_id,
                        "title": title,
                        "sample_group": group_text,
                        "expected": expected,
                        "gt": (gt_cb, gt_ai),
                        "gt_reason": gt_reason,
                    }
                )
        else:
            divergences.append(
                {
                    "video_id": video_id,
                    "title": title,
                    "sample_group": group_text,
                    "expected": None,
                    "gt": (gt_cb, gt_ai),
                    "gt_reason": gt_reason,
                }
            )

    print("二次一致性校验报告（盲标 GT vs 初始初筛分组）：")
    print(
        f"总体盲标一致率：{overall_match} / {total}"
        f"（{percentage(overall_match, total):.2f}%）"
    )
    print(
        f"clickbait 单维一致率：{clickbait_match} / {total}"
        f"（{percentage(clickbait_match, total):.2f}%）"
    )
    print(
        f"ai_slop 单维一致率：{ai_slop_match} / {total}"
        f"（{percentage(ai_slop_match, total):.2f}%）"
    )

    if not divergences:
        print("分歧样本：0 条分歧")
    else:
        print(f"分歧样本：共 {len(divergences)} 条")
        for index, item in enumerate(divergences, start=1):
            expected = item["expected"]
            expected_text = (
                f"({expected[0]},{expected[1]})"
                if isinstance(expected, tuple)
                else "未知"
            )
            gt_pair = item["gt"]
            gt_text = f"({gt_pair[0]},{gt_pair[1]})"
            if isinstance(expected, tuple):
                detail = (
                    f"clickbait 预期 {expected[0]} / 盲标 {gt_pair[0]}；"
                    f"ai_slop 预期 {expected[1]} / 盲标 {gt_pair[1]}"
                )
            else:
                detail = "sample_group 不在预期映射表中"
            print(f"分歧样本 {index}：")
            print(f"  video_id：{item['video_id']}")
            print(f"  title：{item['title']}")
            print(f"  sample_group：{item['sample_group']}")
            print(
                f"  预期标签 vs 盲标 GT：{expected_text} vs {gt_text}"
                f"（{detail}）"
            )
            print(f"  gt_reason：{item['gt_reason']}")

    print("最终 Ground Truth 分布统计：")
    print(
        f"- 双 0 正常：{distribution[(0, 0)]} 条"
        f"（{percentage(distribution[(0, 0)], total):.2f}%）"
    )
    print(
        f"- 纯标题党 (1,0)：{distribution[(1, 0)]} 条"
        f"（{percentage(distribution[(1, 0)], total):.2f}%）"
    )
    print(
        f"- 纯 AI 水稿 (0,1)：{distribution[(0, 1)]} 条"
        f"（{percentage(distribution[(0, 1)], total):.2f}%）"
    )
    print(
        f"- 双违规 (1,1)：{distribution[(1, 1)]} 条"
        f"（{percentage(distribution[(1, 1)], total):.2f}%）"
    )
    print(f"- 合计：{total} 条")


def import_gt(
    csv_path: Path = DEFAULT_CSV_PATH,
    db_path: Path = DEFAULT_DB_PATH,
) -> int:
    """Validate CSV and import labels.  Returns a process exit code."""
    csv_path = Path(csv_path)
    db_path = Path(db_path)

    expected_ids = fetch_db_video_ids(db_path)
    text = read_csv_text(csv_path)
    records = read_csv_records(text)
    issues, parsed_updates = validate_csv(records, expected_ids)

    if issues:
        print(
            f"校验失败：共发现 {len(issues)} 项问题，"
            "已阻断入库（数据库未修改）。"
        )
        for issue in issues:
            print(f"- {issue}")
        return 1

    updates = [
        (ct, ai, reason, video_id)
        for video_id, (ct, ai, reason) in sorted(parsed_updates.items())
    ]
    if len(updates) != len(expected_ids):
        print(
            "校验失败：有效更新的 video_id 数量与数据库不一致，"
            "已阻断入库（数据库未修改）。"
        )
        return 1

    conn = sqlite3.connect(db_path)
    try:
        conn.execute("BEGIN")
        for clickbait, ai_slop, reason, video_id in updates:
            cursor = conn.execute(
                UPDATE_SQL, (clickbait, ai_slop, reason, video_id)
            )
            if cursor.rowcount != 1:
                raise sqlite3.DatabaseError(
                    f"更新 video_id={video_id} 影响行数为 {cursor.rowcount}"
                )
        conn.commit()
    except Exception:
        conn.rollback()
        conn.close()
        raise

    try:
        report_rows = read_report_rows(conn)
    finally:
        conn.close()

    print(f"入库成功：已更新 {len(updates)} 条记录（仅 gt_clickbait / gt_ai_slop / gt_reason）。")
    print_report(report_rows)
    return 0


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="校验并回写盲标 Ground Truth 到 governance.db"
    )
    parser.add_argument(
        "--csv", type=Path, default=DEFAULT_CSV_PATH, help="GT 标注 CSV 路径"
    )
    parser.add_argument(
        "--db", type=Path, default=DEFAULT_DB_PATH, help="SQLite 数据库路径"
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    configure_utf8_output()
    args = parse_args(argv)
    try:
        return import_gt(args.csv, args.db)
    except CsvParseError as exc:
        print(
            f"错误：CSV 解析失败（CSV 第 {exc.line_no} 行）：{exc.message}",
            file=sys.stderr,
        )
        return 1
    except UnicodeDecodeError as exc:
        print(f"错误：CSV 编码无法识别（UTF-8-SIG/GBK 均失败）：{exc}", file=sys.stderr)
        return 1
    except (sqlite3.Error, OSError) as exc:
        print(f"错误：导入失败：{exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
