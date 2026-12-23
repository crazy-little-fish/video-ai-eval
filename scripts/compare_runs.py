"""纵向对比 Base / Target 两次评测（只读 SQLite，按 video_id 交集对齐）。

用法：
    python -B scripts/compare_runs.py [--base v1_baseline]
                                      [--target v2_dual_skill] [--db PATH]
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import unicodedata
from collections.abc import Mapping
from pathlib import Path
from typing import Any


PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DB_PATH = PROJECT_ROOT / "data" / "governance.db"

# (metric key, table label, value kind)
METRIC_SPECS = (
    ("exact_match", "Exact Match Accuracy", "rate"),
    ("clickbait_precision", "clickbait Precision", "rate"),
    ("clickbait_recall", "clickbait Recall", "rate"),
    ("clickbait_f1", "clickbait F1", "rate"),
    ("ai_slop_precision", "ai_slop Precision", "rate"),
    ("ai_slop_recall", "ai_slop Recall", "rate"),
    ("ai_slop_f1", "ai_slop F1", "rate"),
    ("overall_false_positive", "整体误杀率", "rate"),
    ("normal_false_positive", "normal 组误杀率", "rate"),
    ("hard_negative_false_positive", "hard_negative 组误杀率", "rate"),
    ("overall_miss", "整体漏检率", "rate"),
    ("latency_avg_ms", "平均耗时（ms）", "ms"),
    ("input_tokens_avg", "单条平均 input_tokens", "token"),
    ("output_tokens_avg", "单条平均 output_tokens", "token"),
    ("cached_tokens_avg", "单条平均 cached_tokens", "token"),
    ("input_cache_hit_rate", "输入缓存命中率", "rate"),
    ("reasoning_tokens_avg", "单条平均 reasoning_tokens", "token"),
    ("reasoning_output_ratio", "思考 Token 占总输出比例", "rate"),
)


def configure_utf8_output() -> None:
    """Make Windows console streams safe for Chinese output."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except (AttributeError, OSError, ValueError):
            pass


def safe_ratio(numerator: int, denominator: int) -> float | None:
    return None if denominator == 0 else numerator / denominator


def is_exact_match(row: Mapping[str, Any]) -> bool:
    return (
        row.get("gt_clickbait") == row.get("pred_clickbait")
        and row.get("gt_ai_slop") == row.get("pred_ai_slop")
    )


def effective_action(row: Mapping[str, Any]) -> str:
    """Follow stored action, with a safe fallback for incomplete probe rows."""
    action = row.get("action")
    if action in ("block", "pass"):
        return str(action)
    return (
        "block"
        if row.get("pred_clickbait") == 1 or row.get("pred_ai_slop") == 1
        else "pass"
    )


def binary_metrics(
    rows: list[dict[str, Any]], gt_field: str, pred_field: str
) -> dict[str, int | float | None]:
    tp = fp = fn = tn = 0
    for row in rows:
        gt = row.get(gt_field)
        pred = row.get(pred_field)
        if gt == 1 and pred == 1:
            tp += 1
        elif gt == 0 and pred == 1:
            fp += 1
        elif gt == 1 and pred == 0:
            fn += 1
        elif gt == 0 and pred == 0:
            tn += 1
    return {
        "tp": tp,
        "fp": fp,
        "fn": fn,
        "tn": tn,
        "precision": safe_ratio(tp, tp + fp),
        "recall": safe_ratio(tp, tp + fn),
        "f1": safe_ratio(2 * tp, 2 * tp + fp + fn),
    }


def compute_metrics(rows: list[dict[str, Any]]) -> dict[str, float | None]:
    """Compute report metrics with the same definitions as calc_metrics.py."""
    n = len(rows)
    exact_matches = sum(is_exact_match(row) for row in rows)

    double_zero = [
        row
        for row in rows
        if row.get("gt_clickbait") == 0 and row.get("gt_ai_slop") == 0
    ]
    normal = [
        row for row in double_zero if row.get("sample_group") == "normal"
    ]
    hard_negative = [
        row
        for row in double_zero
        if row.get("sample_group") == "hard_negative"
    ]
    violations = [
        row
        for row in rows
        if row.get("gt_clickbait") == 1 or row.get("gt_ai_slop") == 1
    ]

    def block_rate(group: list[dict[str, Any]]) -> float | None:
        blocked = sum(effective_action(row) == "block" for row in group)
        return safe_ratio(blocked, len(group))

    def miss_rate(group: list[dict[str, Any]]) -> float | None:
        missed = sum(effective_action(row) == "pass" for row in group)
        return safe_ratio(missed, len(group))

    clickbait = binary_metrics(rows, "gt_clickbait", "pred_clickbait")
    ai_slop = binary_metrics(rows, "gt_ai_slop", "pred_ai_slop")

    latencies = [
        float(row["latency_ms"])
        for row in rows
        if row.get("latency_ms") is not None
    ]
    input_total = sum(int(row.get("input_tokens") or 0) for row in rows)
    output_total = sum(int(row.get("output_tokens") or 0) for row in rows)
    cached_total = sum(int(row.get("cached_tokens") or 0) for row in rows)
    reasoning_total = sum(
        int(row.get("reasoning_tokens") or 0) for row in rows
    )

    return {
        "exact_match": safe_ratio(exact_matches, n),
        "clickbait_precision": clickbait["precision"],
        "clickbait_recall": clickbait["recall"],
        "clickbait_f1": clickbait["f1"],
        "ai_slop_precision": ai_slop["precision"],
        "ai_slop_recall": ai_slop["recall"],
        "ai_slop_f1": ai_slop["f1"],
        "overall_false_positive": block_rate(double_zero),
        "normal_false_positive": block_rate(normal),
        "hard_negative_false_positive": block_rate(hard_negative),
        "overall_miss": miss_rate(violations),
        "latency_avg_ms": (
            sum(latencies) / len(latencies) if latencies else None
        ),
        "input_tokens_avg": safe_ratio(input_total, n),
        "output_tokens_avg": safe_ratio(output_total, n),
        "cached_tokens_avg": safe_ratio(cached_total, n),
        "input_cache_hit_rate": safe_ratio(cached_total, input_total),
        "reasoning_tokens_avg": safe_ratio(reasoning_total, n),
        "reasoning_output_ratio": safe_ratio(reasoning_total, output_total),
    }


def format_metric_value(value: float | None, kind: str) -> str:
    if value is None:
        return "N/A"
    if kind == "rate":
        return f"{value * 100:.2f}%"
    if kind == "ms":
        return f"{value:.1f} ms"
    return f"{value:.1f}"


def format_metric_delta(
    base_value: float | None, target_value: float | None, kind: str
) -> str:
    if base_value is None or target_value is None:
        return "N/A"
    delta = target_value - base_value
    if abs(delta) < 1e-12:
        delta = 0.0
    if kind == "rate":
        return f"{delta * 100:+.2f}%"
    if kind == "ms":
        return f"{delta:+.1f} ms"
    return f"{delta:+.1f}"


def display_width(text: str) -> int:
    return sum(
        2 if unicodedata.east_asian_width(char) in {"W", "F"} else 1
        for char in text
    )


def format_table(
    headers: tuple[str, ...],
    rows: list[tuple[str, ...]],
    right_columns: set[int] | None = None,
) -> str:
    """Render a compact plain-text table with CJK-aware alignment."""
    right = right_columns or set()
    widths = [
        max(display_width(row[index]) for row in (headers, *rows))
        for index in range(len(headers))
    ]

    def render(row: tuple[str, ...]) -> str:
        cells: list[str] = []
        for index, value in enumerate(row):
            padding = " " * (widths[index] - display_width(value))
            cells.append(
                padding + value if index in right else value + padding
            )
        return " | ".join(cells).rstrip()

    return "\n".join(
        [
            render(tuple(headers)),
            "-+-".join("-" * width for width in widths),
            *(render(row) for row in rows),
        ]
    )


def load_run_rows(db_path: Path, run_id: str) -> list[dict[str, Any]]:
    """Read one run joined with video metadata through a read-only URI."""
    db_uri = f"{db_path.resolve().as_uri()}?mode=ro"
    conn = sqlite3.connect(db_uri, uri=True)
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA query_only = ON")
        eval_columns = {
            str(row[1]) for row in conn.execute("PRAGMA table_info(eval_runs)")
        }
        cached_tokens_expr = (
            "COALESCE(e.cached_tokens, 0)"
            if "cached_tokens" in eval_columns
            else "0"
        )
        reasoning_tokens_expr = (
            "COALESCE(e.reasoning_tokens, 0)"
            if "reasoning_tokens" in eval_columns
            else "0"
        )
        query = f"""
            SELECT
                e.video_id, e.pred_clickbait, e.pred_ai_slop,
                e.confidence, e.action, e.is_correct, e.badcase_type,
                e.evidence_quote, e.extracted_facts, e.latency_ms,
                e.input_tokens, e.output_tokens,
                {cached_tokens_expr} AS cached_tokens,
                {reasoning_tokens_expr} AS reasoning_tokens,
                v.title, v.sample_group, v.gt_clickbait, v.gt_ai_slop
            FROM eval_runs AS e
            JOIN videos_dataset AS v ON v.video_id = e.video_id
            WHERE e.run_id = ?
            ORDER BY e.video_id ASC
        """
        return [dict(row) for row in conn.execute(query, (run_id,)).fetchall()]
    finally:
        conn.close()


def align_common_rows(
    base_rows: list[dict[str, Any]], target_rows: list[dict[str, Any]]
) -> tuple[list[str], list[tuple[dict[str, Any], dict[str, Any]]]]:
    base_by_id = {str(row["video_id"]): row for row in base_rows}
    target_by_id = {str(row["video_id"]): row for row in target_rows}
    common_ids = sorted(base_by_id.keys() & target_by_id.keys())
    pairs = [(base_by_id[video_id], target_by_id[video_id]) for video_id in common_ids]
    return common_ids, pairs


def _inline(value: Any) -> str:
    if value is None:
        return "N/A"
    return " ".join(str(value).split())


def _labels(row: Mapping[str, Any]) -> str:
    return (
        f"(clickbait={row.get('pred_clickbait')}, "
        f"ai_slop={row.get('pred_ai_slop')})"
    )


def print_metric_comparison(
    base_metrics: Mapping[str, float | None],
    target_metrics: Mapping[str, float | None],
) -> None:
    print("\n【1. 并排核心指标对比表】")
    table_rows: list[tuple[str, ...]] = []
    for key, label, kind in METRIC_SPECS:
        base_value = base_metrics[key]
        target_value = target_metrics[key]
        table_rows.append(
            (
                label,
                format_metric_value(base_value, kind),
                format_metric_value(target_value, kind),
                format_metric_delta(base_value, target_value, kind),
            )
        )
    print(
        format_table(
            ("指标", "Base", "Target", "Delta"),
            table_rows,
            right_columns={1, 2, 3},
        )
    )


def print_repair_list(
    pairs: list[tuple[dict[str, Any], dict[str, Any]]],
) -> None:
    repairs = [
        (base, target)
        for base, target in pairs
        if not is_exact_match(base) and is_exact_match(target)
    ]
    print("\n【2. 修复清单（Base 错 → Target 对）】")
    if not repairs:
        print("0 条")
        return
    print(f"共 {len(repairs)} 条：")
    for index, (base, target) in enumerate(repairs, start=1):
        print(
            f"{index}. video_id={_inline(target.get('video_id'))} | "
            f"sample_group={_inline(target.get('sample_group'))} | "
            f"原 badcase_type={_inline(base.get('badcase_type'))}"
        )
        print(f"   title：{_inline(target.get('title'))}")
        print(
            "   GT vs Base vs Target："
            f"GT(clickbait={base.get('gt_clickbait')}, "
            f"ai_slop={base.get('gt_ai_slop')}) | "
            f"Base{_labels(base)} | Target{_labels(target)}"
        )
        print(
            f"   Target evidence_quote："
            f"{_inline(target.get('evidence_quote'))}"
        )


def print_regression_list(
    pairs: list[tuple[dict[str, Any], dict[str, Any]]],
) -> None:
    regressions = [
        (base, target)
        for base, target in pairs
        if is_exact_match(base) and not is_exact_match(target)
    ]
    print("\n【3. 回退清单（Base 对 → Target 错，Regression）】")
    if not regressions:
        print("0 条回退（无新增错题）")
        return
    print(f"共 {len(regressions)} 条回退：")
    for index, (base, target) in enumerate(regressions, start=1):
        print(
            f"{index}. video_id={_inline(target.get('video_id'))} | "
            f"sample_group={_inline(target.get('sample_group'))} | "
            f"新 badcase_type={_inline(target.get('badcase_type'))}"
        )
        print(f"   title：{_inline(target.get('title'))}")
        print(
            "   GT vs Base vs Target："
            f"GT(clickbait={base.get('gt_clickbait')}, "
            f"ai_slop={base.get('gt_ai_slop')}) | "
            f"Base{_labels(base)} | Target{_labels(target)}"
        )
        print(f"   Base evidence_quote：{_inline(base.get('evidence_quote'))}")
        print(
            f"   Target evidence_quote："
            f"{_inline(target.get('evidence_quote'))}"
        )


def extract_step_stats(
    raw_facts: Any,
) -> tuple[Mapping[str, Any], Mapping[str, Any]] | None:
    payload: Any = raw_facts
    if isinstance(raw_facts, str):
        try:
            payload = json.loads(raw_facts)
        except (json.JSONDecodeError, TypeError):
            return None
    if not isinstance(payload, Mapping):
        return None
    step_stats = payload.get("_step_stats")
    if not isinstance(step_stats, Mapping):
        return None
    step1 = step_stats.get("step1")
    step2 = step_stats.get("step2")
    if not isinstance(step1, Mapping) or not isinstance(step2, Mapping):
        return None
    return step1, step2


def _average_stat(
    items: list[Mapping[str, Any]], field_name: str
) -> float | None:
    values: list[float] = []
    for item in items:
        value = item.get(field_name)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            continue
        values.append(float(value))
    return sum(values) / len(values) if values else None


def print_step_stats(
    target_rows: list[dict[str, Any]],
) -> None:
    entries = [
        parsed
        for row in target_rows
        if (parsed := extract_step_stats(row.get("extracted_facts")))
        is not None
    ]
    if not entries:
        return

    print("\n【4. Target 交集样本 Step 1 vs Step 2 平均耗时与 Token 拆解】")
    print(
        f"含有效 _step_stats 的交集样本数：{len(entries)}/{len(target_rows)}"
    )
    headers = (
        "阶段",
        "平均耗时(ms)",
        "平均 input",
        "平均 output",
        "平均 cached",
        "平均 reasoning",
    )
    table_rows: list[tuple[str, ...]] = []
    for step_index, label in ((0, "Step 1"), (1, "Step 2")):
        step_items = [entry[step_index] for entry in entries]
        averages = [
            _average_stat(step_items, field)
            for field in (
                "latency_ms",
                "input_tokens",
                "output_tokens",
                "cached_tokens",
                "reasoning_tokens",
            )
        ]
        table_rows.append(
            (
                label,
                *[
                    "N/A" if value is None else f"{value:.1f}"
                    for value in averages
                ],
            )
        )
    print(
        format_table(
            headers,
            table_rows,
            right_columns={1, 2, 3, 4, 5},
        )
    )


def print_report(
    *,
    base_run: str,
    target_run: str,
    base_rows: list[dict[str, Any]],
    target_rows: list[dict[str, Any]],
    common_ids: list[str],
    pairs: list[tuple[dict[str, Any], dict[str, Any]]],
) -> None:
    print("=" * 78)
    print("评测版本纵向对比（SQLite 只读，按共同 video_id 交集对齐）")
    print("=" * 78)
    print(f"Base：{base_run}（总条数={len(base_rows)}）")
    print(f"Target：{target_run}（总条数={len(target_rows)}）")
    print(f"共同评测交集样本数 N={len(common_ids)}")

    base_metrics = compute_metrics([base for base, _ in pairs])
    target_metrics = compute_metrics([target for _, target in pairs])
    print_metric_comparison(base_metrics, target_metrics)
    print_repair_list(pairs)
    print_regression_list(pairs)
    print_step_stats([target for _, target in pairs])


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="只读对比 Base / Target 两次评测的共同样本。"
    )
    parser.add_argument("--base", default="v1_baseline")
    parser.add_argument("--target", default="v2_dual_skill")
    parser.add_argument("--db", type=Path, default=DEFAULT_DB_PATH)
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    configure_utf8_output()
    args = parse_args(argv)
    db_path: Path = args.db
    if not db_path.is_file():
        print(f"错误：数据库不存在：{db_path}", file=sys.stderr)
        return 1
    try:
        base_rows = load_run_rows(db_path, args.base)
        target_rows = load_run_rows(db_path, args.target)
    except sqlite3.Error as exc:
        print(f"错误：读取评测结果失败：{exc}", file=sys.stderr)
        return 1

    common_ids, pairs = align_common_rows(base_rows, target_rows)
    if not common_ids:
        print(
            "错误：Base 与 Target 的共同评测交集为空，无法对比"
            f"（Base={args.base}，总条数={len(base_rows)}；"
            f"Target={args.target}，总条数={len(target_rows)}）。",
            file=sys.stderr,
        )
        return 1

    print_report(
        base_run=args.base,
        target_run=args.target,
        base_rows=base_rows,
        target_rows=target_rows,
        common_ids=common_ids,
        pairs=pairs,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
