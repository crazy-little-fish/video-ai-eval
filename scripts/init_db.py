"""Day 2: initialize the governance SQLite database.

This script is intentionally standalone and uses only the Python standard
library.  It is safe to run repeatedly: the schema is created with
``CREATE TABLE IF NOT EXISTS`` and then verified with ``PRAGMA table_info``.
"""

from __future__ import annotations

import sqlite3
import sys
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = PROJECT_ROOT / "data"
DB_PATH = DATA_DIR / "governance.db"


SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS videos_dataset (
    video_id TEXT PRIMARY KEY,
    vertical TEXT DEFAULT 'tech_digital',
    platform TEXT,
    source_url TEXT,
    title TEXT NOT NULL,
    duration_sec REAL,
    asr_text TEXT,
    keyframe_paths TEXT,
    sample_group TEXT,
    gt_clickbait INTEGER,
    gt_ai_slop INTEGER,
    gt_reason TEXT
);

CREATE TABLE IF NOT EXISTS eval_runs (
    run_id TEXT,
    version TEXT,
    video_id TEXT,
    model_name TEXT,
    pred_clickbait INTEGER,
    pred_ai_slop INTEGER,
    confidence REAL,
    action TEXT,
    extracted_facts TEXT,
    rag_cases_used TEXT,
    evidence_quote TEXT,
    is_correct INTEGER,
    badcase_type TEXT,
    input_tokens INTEGER,
    output_tokens INTEGER,
    latency_ms INTEGER,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (run_id, video_id)
);
"""


# (column name, declared type, notnull flag, normalized default, primary-key index)
EXPECTED_SCHEMAS: dict[str, tuple[tuple[str, str, int, str | None, int], ...]] = {
    "videos_dataset": (
        ("video_id", "TEXT", 0, None, 1),
        ("vertical", "TEXT", 0, "tech_digital", 0),
        ("platform", "TEXT", 0, None, 0),
        ("source_url", "TEXT", 0, None, 0),
        ("title", "TEXT", 1, None, 0),
        ("duration_sec", "REAL", 0, None, 0),
        ("asr_text", "TEXT", 0, None, 0),
        ("keyframe_paths", "TEXT", 0, None, 0),
        ("sample_group", "TEXT", 0, None, 0),
        ("gt_clickbait", "INTEGER", 0, None, 0),
        ("gt_ai_slop", "INTEGER", 0, None, 0),
        ("gt_reason", "TEXT", 0, None, 0),
    ),
    "eval_runs": (
        ("run_id", "TEXT", 0, None, 1),
        ("version", "TEXT", 0, None, 0),
        ("video_id", "TEXT", 0, None, 2),
        ("model_name", "TEXT", 0, None, 0),
        ("pred_clickbait", "INTEGER", 0, None, 0),
        ("pred_ai_slop", "INTEGER", 0, None, 0),
        ("confidence", "REAL", 0, None, 0),
        ("action", "TEXT", 0, None, 0),
        ("extracted_facts", "TEXT", 0, None, 0),
        ("rag_cases_used", "TEXT", 0, None, 0),
        ("evidence_quote", "TEXT", 0, None, 0),
        ("is_correct", "INTEGER", 0, None, 0),
        ("badcase_type", "TEXT", 0, None, 0),
        ("input_tokens", "INTEGER", 0, None, 0),
        ("output_tokens", "INTEGER", 0, None, 0),
        ("latency_ms", "INTEGER", 0, None, 0),
        ("created_at", "TEXT", 0, "CURRENT_TIMESTAMP", 0),
    ),
}


def configure_utf8_output() -> None:
    """Make Windows console output UTF-8 without failing on unsupported streams."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except (AttributeError, OSError, ValueError):
            pass


def _normalize_default(value: object) -> str | None:
    """Normalize SQLite's quoted default representation for comparison."""
    if value is None:
        return None
    return str(value).strip().strip("'\"")


def verify_schema(conn: sqlite3.Connection) -> bool:
    """Validate table names, column order/types, defaults and primary keys."""
    all_ok = True
    for table_name, expected in EXPECTED_SCHEMAS.items():
        rows = conn.execute(f'PRAGMA table_info("{table_name}")').fetchall()
        if not rows:
            print(f"[{table_name}] 表不存在 — 验证失败")
            all_ok = False
            continue

        problems: list[str] = []
        if len(rows) != len(expected):
            problems.append(f"列数不符：应为 {len(expected)}，实际 {len(rows)}")

        for row, (name, sql_type, notnull, default, pk) in zip(rows, expected):
            _, actual_name, actual_type, actual_notnull, actual_default, actual_pk = row
            if actual_name != name:
                problems.append(f"列名不符：应为 {name!r}，实际 {actual_name!r}")
            if (actual_type or "").upper() != sql_type:
                problems.append(
                    f"{actual_name} 类型不符：应为 {sql_type}，实际 {actual_type or '(空)'}"
                )
            if int(actual_notnull) != notnull:
                problems.append(
                    f"{actual_name} NOT NULL 不符：应为 {notnull}，实际 {actual_notnull}"
                )
            if _normalize_default(actual_default) != default:
                problems.append(
                    f"{actual_name} 默认值不符：应为 {default!r}，"
                    f"实际 {_normalize_default(actual_default)!r}"
                )
            if int(actual_pk) != pk:
                problems.append(
                    f"{actual_name} 主键序号不符：应为 {pk}，实际 {actual_pk}"
                )

        actual_pk = tuple(
            name for _, name in sorted((row[5], row[1]) for row in rows if row[5])
        )
        expected_pk = tuple(name for name, _, _, _, pk in expected if pk)
        if actual_pk != expected_pk:
            problems.append(f"主键不符：应为 {expected_pk!r}，实际 {actual_pk!r}")

        if problems:
            all_ok = False
            print(f"[{table_name}] 验证失败（{len(rows)} 列）")
            for problem in problems:
                print(f"  - {problem}")
        else:
            pk_text = ", ".join(expected_pk)
            print(f"[{table_name}] {len(rows)} 列，主键 ({pk_text}) — 验证通过")

    return all_ok


def initialize_database(db_path: Path = DB_PATH) -> bool:
    """Create the schema at *db_path* and return whether verification passed."""
    db_path = Path(db_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)

    conn = sqlite3.connect(db_path)
    try:
        conn.executescript(SCHEMA_SQL)
        conn.commit()
        return verify_schema(conn)
    finally:
        conn.close()


def main() -> int:
    configure_utf8_output()
    print(f"数据库路径：{DB_PATH}")
    try:
        ok = initialize_database(DB_PATH)
    except sqlite3.Error as exc:
        print(f"错误：初始化数据库失败：{exc}", file=sys.stderr)
        return 1

    if ok:
        print("数据库初始化完成（可幂等重复执行）。")
        return 0

    print("数据库初始化完成，但表结构校验未通过。", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
