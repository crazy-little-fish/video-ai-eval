"""V3b：离线双信号分流 Pareto 分析 + 五阶段全链路总览（纯本地只读）。

用法：
    python -B scripts/eval_v3_routing.py [--run-id v3_rag_cot]
                                         [--db PATH]
                                         [--v1-run-id v1_baseline]
                                         [--v2-run-id v2_dual_skill]
                                         [--v2-1-run-id v2_1_single_cot]
"""

from __future__ import annotations

import argparse
import sqlite3
import sys
import unicodedata
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any


PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DB_PATH = PROJECT_ROOT / "data" / "governance.db"

EVAL_METRICS_SQL_TEMPLATE = """
SELECT
    e.video_id, e.version, e.model_name,
    e.pred_clickbait, e.pred_ai_slop, e.confidence, e.action,
    e.is_correct, e.badcase_type, e.input_tokens, e.output_tokens,
    {cached_tokens_expr} AS cached_tokens,
    {reasoning_tokens_expr} AS reasoning_tokens,
    e.latency_ms,
    v.gt_clickbait, v.gt_ai_slop, v.sample_group
FROM eval_runs AS e
JOIN videos_dataset AS v ON v.video_id = e.video_id
WHERE e.run_id = ?
ORDER BY e.video_id ASC
"""


def configure_utf8_output() -> None:
    """Make Windows console streams safe for Chinese output."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except (AttributeError, OSError, ValueError):
            pass


def display_width(text: str) -> int:
    width = 0
    for char in text:
        if unicodedata.combining(char):
            continue
        width += 2 if unicodedata.east_asian_width(char) in ("W", "F") else 1
    return width


def pad_text(text: str, width: int, align: str = "left") -> str:
    padding = max(0, width - display_width(text))
    if align == "right":
        return " " * padding + text
    if align == "center":
        left = padding // 2
        return " " * left + text + " " * (padding - left)
    return text + " " * padding


def print_table(
    headers: Sequence[str],
    rows: Sequence[Sequence[Any]],
    aligns: Sequence[str] | None = None,
) -> None:
    string_rows = [[str(cell) for cell in row] for row in rows]
    all_rows = [[str(cell) for cell in headers], *string_rows]
    column_count = len(headers)
    widths = [
        max(display_width(row[column]) for row in all_rows)
        for column in range(column_count)
    ]
    if aligns is None:
        aligns = ["left"] * column_count
    border = "+" + "+".join("-" * (width + 2) for width in widths) + "+"

    def format_row(cells: Sequence[str]) -> str:
        return (
            "| "
            + " | ".join(
                pad_text(cells[index], widths[index], aligns[index])
                for index in range(column_count)
            )
            + " |"
        )

    print(border)
    print(format_row([str(cell) for cell in headers]))
    print(border)
    for row in string_rows:
        print(format_row(row))
    print(border)


def safe_ratio(numerator: int, denominator: int) -> float | None:
    return None if denominator == 0 else numerator / denominator


def format_count_rate(numerator: int, denominator: int) -> str:
    rate = safe_ratio(numerator, denominator)
    if rate is None:
        return "N/A"
    return f"{numerator}/{denominator} ({rate * 100:.2f}%)"


def format_pct_count(numerator: int, denominator: int) -> str:
    rate = safe_ratio(numerator, denominator)
    if rate is None:
        return "N/A"
    return f"{rate * 100:.2f}% ({numerator}/{denominator})"


def format_percent_value(value: float | None) -> str:
    return "N/A" if value is None else f"{value * 100:.2f}"


def format_prf(metrics: Mapping[str, Any]) -> str:
    return (
        f"{format_percent_value(metrics.get('precision'))}/"
        f"{format_percent_value(metrics.get('recall'))}/"
        f"{format_percent_value(metrics.get('f1'))}"
    )


def connect_readonly(db_path: Path) -> sqlite3.Connection:
    """Open SQLite strictly in read-only URI mode (mode=ro)."""
    db_uri = f"{db_path.resolve().as_uri()}?mode=ro"
    conn = sqlite3.connect(db_uri, uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def load_evaluation_rows(
    conn: sqlite3.Connection, run_id: str
) -> list[dict[str, Any]]:
    """Read one run's joined eval rows without ever writing to the DB."""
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
    query = EVAL_METRICS_SQL_TEMPLATE.format(
        cached_tokens_expr=cached_tokens_expr,
        reasoning_tokens_expr=reasoning_tokens_expr,
    )
    return [
        dict(row) for row in conn.execute(query, (run_id,)).fetchall()
    ]


def is_clean(row: Mapping[str, Any]) -> bool:
    return row.get("gt_clickbait") == 0 and row.get("gt_ai_slop") == 0


def is_violation(row: Mapping[str, Any]) -> bool:
    return row.get("gt_clickbait") == 1 or row.get("gt_ai_slop") == 1


def is_exact_match(row: Mapping[str, Any]) -> bool:
    return (
        row.get("gt_clickbait") == row.get("pred_clickbait")
        and row.get("gt_ai_slop") == row.get("pred_ai_slop")
    )


def pred_block(row: Mapping[str, Any]) -> bool:
    return row.get("pred_clickbait") == 1 or row.get("pred_ai_slop") == 1


def row_confidence(row: Mapping[str, Any]) -> float:
    value = row.get("confidence")
    return 0.0 if value is None else float(value)


def row_reasoning_tokens(row: Mapping[str, Any]) -> int:
    value = row.get("reasoning_tokens")
    return 0 if value is None else int(value)


def binary_metrics(
    rows: Sequence[Mapping[str, Any]], gt_field: str, pred_field: str
) -> dict[str, Any]:
    """Binary P/R/F1 with the exact same definitions as calc_metrics.py."""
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


def compute_performance(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    n = len(rows)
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
        "latency_avg_ms": (
            sum(latencies) / len(latencies) if latencies else None
        ),
        "input_tokens_avg": safe_ratio(input_total, n),
        "output_tokens_avg": safe_ratio(output_total, n),
        "cached_tokens_avg": safe_ratio(cached_total, n),
        "input_cache_hit_rate": safe_ratio(cached_total, input_total),
        "reasoning_tokens_avg": safe_ratio(reasoning_total, n),
        "reasoning_output_ratio": safe_ratio(
            reasoning_total, output_total
        ),
    }


def strategy_definitions() -> list[
    tuple[str, str, Callable[[Mapping[str, Any]], bool], bool]
]:
    """Return (group, name, routed_when_predicate, is_baseline)."""
    return [
        ("A", "无分流（V3a 基准）", lambda row: False, True),
        ("A", "conf < 0.75", lambda row: row_confidence(row) < 0.75, False),
        ("A", "conf < 0.80", lambda row: row_confidence(row) < 0.80, False),
        ("A", "conf < 0.85", lambda row: row_confidence(row) < 0.85, False),
        ("A", "rt >= 1500", lambda row: row_reasoning_tokens(row) >= 1500, False),
        ("A", "rt >= 2000", lambda row: row_reasoning_tokens(row) >= 2000, False),
        ("A", "rt >= 2500", lambda row: row_reasoning_tokens(row) >= 2500, False),
        (
            "A",
            "conf < 0.80 OR rt >= 2000",
            lambda row: row_confidence(row) < 0.80
            or row_reasoning_tokens(row) >= 2000,
            False,
        ),
        (
            "A",
            "conf < 0.80 OR rt >= 2500",
            lambda row: row_confidence(row) < 0.80
            or row_reasoning_tokens(row) >= 2500,
            False,
        ),
        (
            "B",
            "pred_block AND (conf < 0.80)",
            lambda row: pred_block(row) and row_confidence(row) < 0.80,
            False,
        ),
        (
            "B",
            "pred_block AND (conf < 0.85)",
            lambda row: pred_block(row) and row_confidence(row) < 0.85,
            False,
        ),
        (
            "B",
            "pred_block AND (rt >= 1200)",
            lambda row: pred_block(row) and row_reasoning_tokens(row) >= 1200,
            False,
        ),
        (
            "B",
            "pred_block AND (rt >= 1500)",
            lambda row: pred_block(row) and row_reasoning_tokens(row) >= 1500,
            False,
        ),
        (
            "B",
            "pred_block AND (conf < 0.80 OR rt >= 1500)",
            lambda row: pred_block(row)
            and (row_confidence(row) < 0.80 or row_reasoning_tokens(row) >= 1500),
            False,
        ),
        (
            "B",
            "pred_block AND (conf < 0.85 OR rt >= 1500)",
            lambda row: pred_block(row)
            and (row_confidence(row) < 0.85 or row_reasoning_tokens(row) >= 1500),
            False,
        ),
        (
            "B",
            "pred_block AND (conf < 0.85 OR rt >= 2000)",
            lambda row: pred_block(row)
            and (row_confidence(row) < 0.85 or row_reasoning_tokens(row) >= 2000),
            False,
        ),
    ]


def evaluate_strategy(
    rows: Sequence[Mapping[str, Any]],
    *,
    group: str,
    name: str,
    predicate: Callable[[Mapping[str, Any]], bool],
    is_baseline: bool,
) -> dict[str, Any]:
    routed_flags = [bool(predicate(row)) for row in rows]
    routed_ids = sorted(
        str(row["video_id"])
        for row, flagged in zip(rows, routed_flags)
        if flagged
    )
    routed_set = set(routed_ids)
    direct_rows = [
        row for row, flagged in zip(rows, routed_flags) if not flagged
    ]

    clean_rows = [row for row in rows if is_clean(row)]
    violation_rows = [row for row in rows if is_violation(row)]
    normal_rows = [
        row for row in clean_rows if row.get("sample_group") == "normal"
    ]
    hard_negative_rows = [
        row
        for row in clean_rows
        if row.get("sample_group") == "hard_negative"
    ]

    auto_fp = sum(
        pred_block(row)
        for row in clean_rows
        if str(row["video_id"]) not in routed_set
    )
    auto_fp_normal = sum(
        pred_block(row)
        for row in normal_rows
        if str(row["video_id"]) not in routed_set
    )
    auto_fp_hard_negative = sum(
        pred_block(row)
        for row in hard_negative_rows
        if str(row["video_id"]) not in routed_set
    )
    auto_fn = sum(
        not pred_block(row)
        for row in violation_rows
        if str(row["video_id"]) not in routed_set
    )
    auto_ok = sum(is_exact_match(row) for row in direct_rows)
    routed_count = len(routed_ids)

    return {
        "group": group,
        "name": name,
        "is_baseline": is_baseline,
        "total": len(rows),
        "routed": routed_count,
        "routed_ids": routed_ids,
        "routed_set": routed_set,
        "direct_rows": direct_rows,
        "review_rate": safe_ratio(routed_count, len(rows)),
        "clean_n": len(clean_rows),
        "viol_n": len(violation_rows),
        "normal_n": len(normal_rows),
        "hard_negative_n": len(hard_negative_rows),
        "auto_fp": auto_fp,
        "auto_fp_rate": safe_ratio(auto_fp, len(clean_rows)),
        "auto_fp_normal": auto_fp_normal,
        "auto_fp_normal_rate": safe_ratio(auto_fp_normal, len(normal_rows)),
        "auto_fp_hard_negative": auto_fp_hard_negative,
        "auto_fp_hard_negative_rate": safe_ratio(
            auto_fp_hard_negative, len(hard_negative_rows)
        ),
        "auto_fn": auto_fn,
        "auto_fn_rate": safe_ratio(auto_fn, len(violation_rows)),
        "auto_ok": auto_ok,
        "auto_total": len(direct_rows),
        "auto_em_rate": safe_ratio(auto_ok, len(direct_rows)),
    }


def select_optimal_strategy(
    evaluations: Sequence[Mapping[str, Any]],
) -> tuple[Mapping[str, Any], bool, int]:
    """Pick best routing point; returns (optimal, met_fp_constraint, qualified)."""
    candidates = [item for item in evaluations if not item["is_baseline"]]
    qualified = [
        item
        for item in candidates
        if item["auto_fp_rate"] is not None
        and item["auto_fp_rate"] < 0.05
    ]

    def quality_key(item: Mapping[str, Any]) -> tuple[float, float, float]:
        review = item["review_rate"]
        fn_rate = item["auto_fn_rate"]
        em_rate = item["auto_em_rate"]
        return (
            float("inf") if review is None else float(review),
            float("inf") if fn_rate is None else float(fn_rate),
            -float(em_rate) if em_rate is not None else 1.0,
        )

    if qualified:
        optimal = min(qualified, key=quality_key)
        return optimal, True, len(qualified)

    def fallback_key(item: Mapping[str, Any]) -> tuple[float, float, float, float]:
        review = item["review_rate"]
        fn_rate = item["auto_fn_rate"]
        em_rate = item["auto_em_rate"]
        fp_rate = item["auto_fp_rate"]
        return (
            float("inf") if fp_rate is None else float(fp_rate),
            float("inf") if review is None else float(review),
            float("inf") if fn_rate is None else float(fn_rate),
            -float(em_rate) if em_rate is not None else 1.0,
        )

    optimal = min(candidates, key=fallback_key)
    return optimal, False, 0


def compute_direct_metrics(
    rows: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """Metrics for V1~V3a stages with no manual routing."""
    clean_rows = [row for row in rows if is_clean(row)]
    violation_rows = [row for row in rows if is_violation(row)]
    normal_rows = [
        row for row in clean_rows if row.get("sample_group") == "normal"
    ]
    hard_negative_rows = [
        row
        for row in clean_rows
        if row.get("sample_group") == "hard_negative"
    ]
    exact_ok = sum(is_exact_match(row) for row in rows)
    auto_fp = sum(pred_block(row) for row in clean_rows)
    auto_fp_normal = sum(pred_block(row) for row in normal_rows)
    auto_fp_hard_negative = sum(
        pred_block(row) for row in hard_negative_rows
    )
    auto_fn = sum(not pred_block(row) for row in violation_rows)
    return {
        "n": len(rows),
        "exact_ok": exact_ok,
        "exact_total": len(rows),
        "clickbait": binary_metrics(
            rows, "gt_clickbait", "pred_clickbait"
        ),
        "ai_slop": binary_metrics(rows, "gt_ai_slop", "pred_ai_slop"),
        "manual_routed": 0,
        "manual_rate": 0.0,
        "auto_fp": auto_fp,
        "clean_n": len(clean_rows),
        "auto_fp_rate": safe_ratio(auto_fp, len(clean_rows)),
        "normal_fp": auto_fp_normal,
        "normal_n": len(normal_rows),
        "normal_fp_rate": safe_ratio(auto_fp_normal, len(normal_rows)),
        "hard_negative_fp": auto_fp_hard_negative,
        "hard_negative_n": len(hard_negative_rows),
        "hard_negative_fp_rate": safe_ratio(
            auto_fp_hard_negative, len(hard_negative_rows)
        ),
        "auto_fn": auto_fn,
        "viol_n": len(violation_rows),
        "auto_fn_rate": safe_ratio(auto_fn, len(violation_rows)),
        "performance": compute_performance(rows),
    }


def compute_routed_metrics(
    rows: Sequence[Mapping[str, Any]],
    optimal: Mapping[str, Any],
) -> dict[str, Any]:
    """V3b metrics over the direct-decision pool plus full-pool risk rates."""
    routed_set: set[str] = optimal["routed_set"]
    direct_rows: list[Mapping[str, Any]] = optimal["direct_rows"]
    clean_rows = [row for row in rows if is_clean(row)]
    violation_rows = [row for row in rows if is_violation(row)]
    normal_rows = [
        row for row in clean_rows if row.get("sample_group") == "normal"
    ]
    hard_negative_rows = [
        row
        for row in clean_rows
        if row.get("sample_group") == "hard_negative"
    ]
    exact_ok = sum(is_exact_match(row) for row in direct_rows)
    auto_fp = sum(
        pred_block(row)
        for row in clean_rows
        if str(row["video_id"]) not in routed_set
    )
    auto_fp_normal = sum(
        pred_block(row)
        for row in normal_rows
        if str(row["video_id"]) not in routed_set
    )
    auto_fp_hard_negative = sum(
        pred_block(row)
        for row in hard_negative_rows
        if str(row["video_id"]) not in routed_set
    )
    auto_fn = sum(
        not pred_block(row)
        for row in violation_rows
        if str(row["video_id"]) not in routed_set
    )
    routed_count = int(optimal["routed"])
    return {
        "n": len(rows),
        "exact_ok": exact_ok,
        "exact_total": len(direct_rows),
        "clickbait": binary_metrics(
            direct_rows, "gt_clickbait", "pred_clickbait"
        ),
        "ai_slop": binary_metrics(
            direct_rows, "gt_ai_slop", "pred_ai_slop"
        ),
        "manual_routed": routed_count,
        "manual_rate": safe_ratio(routed_count, len(rows)),
        "auto_fp": auto_fp,
        "clean_n": len(clean_rows),
        "auto_fp_rate": safe_ratio(auto_fp, len(clean_rows)),
        "normal_fp": auto_fp_normal,
        "normal_n": len(normal_rows),
        "normal_fp_rate": safe_ratio(auto_fp_normal, len(normal_rows)),
        "hard_negative_fp": auto_fp_hard_negative,
        "hard_negative_n": len(hard_negative_rows),
        "hard_negative_fp_rate": safe_ratio(
            auto_fp_hard_negative, len(hard_negative_rows)
        ),
        "auto_fn": auto_fn,
        "viol_n": len(violation_rows),
        "auto_fn_rate": safe_ratio(auto_fn, len(violation_rows)),
        "performance": compute_performance(rows),
    }


def format_ms(value: float | None) -> str:
    return "N/A" if value is None else f"{value:.2f}"


def format_tokens(value: float | None) -> str:
    return "N/A" if value is None else f"{value:.2f}"


def format_cached_perf(performance: Mapping[str, Any]) -> str:
    average = performance.get("cached_tokens_avg")
    hit_rate = performance.get("input_cache_hit_rate")
    if average is None:
        return "N/A"
    hit_display = "N/A" if hit_rate is None else f"{hit_rate * 100:.2f}%"
    return f"{average:.2f} ({hit_display})"


def format_reasoning_perf(performance: Mapping[str, Any]) -> str:
    average = performance.get("reasoning_tokens_avg")
    ratio = performance.get("reasoning_output_ratio")
    if average is None:
        return "N/A"
    ratio_display = "N/A" if ratio is None else f"{ratio * 100:.2f}%"
    return f"{average:.2f} ({ratio_display})"


def build_overview_cells(
    metrics: Mapping[str, Any] | None,
) -> list[str]:
    if metrics is None:
        return ["N/A"] * 13
    performance = metrics["performance"]
    return [
        format_pct_count(metrics["exact_ok"], metrics["exact_total"]),
        format_prf(metrics["clickbait"]),
        format_prf(metrics["ai_slop"]),
        format_pct_count(
            metrics["manual_routed"], metrics["n"]
        ),
        format_pct_count(metrics["auto_fp"], metrics["clean_n"]),
        format_pct_count(metrics["normal_fp"], metrics["normal_n"]),
        format_pct_count(
            metrics["hard_negative_fp"], metrics["hard_negative_n"]
        ),
        format_pct_count(metrics["auto_fn"], metrics["viol_n"]),
        format_ms(performance.get("latency_avg_ms")),
        format_tokens(performance.get("input_tokens_avg")),
        format_tokens(performance.get("output_tokens_avg")),
        format_cached_perf(performance),
        format_reasoning_perf(performance),
    ]


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "离线只读分析 V3b 双信号分流 Pareto 工作点，并输出五阶段总览。"
        )
    )
    parser.add_argument("--run-id", default="v3_rag_cot")
    parser.add_argument("--db", type=Path, default=DEFAULT_DB_PATH)
    parser.add_argument("--v1-run-id", default="v1_baseline")
    parser.add_argument("--v2-run-id", default="v2_dual_skill")
    parser.add_argument("--v2-1-run-id", default="v2_1_single_cot")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    configure_utf8_output()
    args = parse_args(argv)
    db_path: Path = args.db
    run_id = str(args.run_id).strip()
    if not run_id:
        print("错误：--run-id 不能为空。", file=sys.stderr)
        return 1
    if not db_path.is_file():
        print(f"错误：数据库不存在：{db_path}", file=sys.stderr)
        return 1

    conn: sqlite3.Connection | None = None
    try:
        try:
            conn = connect_readonly(db_path)
            primary_rows = load_evaluation_rows(conn, run_id)
        except sqlite3.Error as exc:
            print(f"错误：读取数据库失败：{exc}", file=sys.stderr)
            return 1
        if not primary_rows:
            print(
                f"错误：未找到 run_id={run_id!r} 的评测记录"
                "（eval_runs 与 videos_dataset 联表后为空）。",
                file=sys.stderr,
            )
            return 1

        evaluations: list[dict[str, Any]] = []
        for group, name, predicate, is_baseline in strategy_definitions():
            evaluations.append(
                evaluate_strategy(
                    primary_rows,
                    group=group,
                    name=name,
                    predicate=predicate,
                    is_baseline=is_baseline,
                )
            )
        optimal, met_constraint, qualified_count = select_optimal_strategy(
            evaluations
        )

        total = len(primary_rows)
        clean_n = sum(is_clean(row) for row in primary_rows)
        viol_n = sum(is_violation(row) for row in primary_rows)
        print("=" * 112)
        print("V3b 离线双信号分流 Pareto 分析（纯本地只读，不调用 API）")
        print("=" * 112)
        print(
            f"基础 run_id：{run_id} | 样本总数 total={total} | "
            f"双0洁净池 clean_n={clean_n} | 违规池 viol_n={viol_n}"
        )

        strategy_rows: list[list[str]] = []
        for item in evaluations:
            is_optimal = item is optimal
            name_display = item["name"] + (" ★ 最优" if is_optimal else "")
            strategy_rows.append(
                [
                    item["group"],
                    name_display,
                    str(item["routed"]),
                    format_count_rate(item["routed"], item["total"]),
                    format_count_rate(item["auto_fp"], item["clean_n"]),
                    format_count_rate(item["auto_fn"], item["viol_n"]),
                    format_count_rate(
                        item["auto_ok"], item["auto_total"]
                    ),
                ]
            )
        print("\n【A/B 类两类分流策略 Pareto 对比表】")
        print_table(
            headers=[
                "类别",
                "策略",
                "转审数",
                "人工复核率 (转审/总数)",
                "机审直拦误杀 (误杀/洁净总数)",
                "机审直放漏检 (漏检/违规总数)",
                "机审直判 ExactMatch (正确/直判总数)",
            ],
            rows=strategy_rows,
            aligns=[
                "center",
                "left",
                "right",
                "right",
                "right",
                "right",
                "right",
            ],
        )

        print("\n【最优工作点】")
        if met_constraint:
            print(
                "筛选口径：A/B 类分流策略中满足 机审直拦误杀率 < 5.00% "
                f"的候选共 {qualified_count} 条；取其中人工复核率最低者"
                "（并列时优先直放漏检率更低，再优先直判 ExactMatch 更高）。"
            )
        else:
            print(
                "说明：当前没有任何 A/B 类分流策略满足 "
                "机审直拦误杀率 < 5.00%。"
            )
            print(
                "兜底口径：已标出 机审直拦误杀率最低、其次人工复核率最低"
                "（再比较直放漏检率与 ExactMatch）的策略。"
            )
        print(
            f"最优策略：[{optimal['group']} 类] {optimal['name']}"
        )
        print(
            "  "
            f"人工复核率：{format_count_rate(optimal['routed'], optimal['total'])}"
            f" | 直拦误杀：{format_count_rate(optimal['auto_fp'], optimal['clean_n'])}"
            f" | 直放漏检：{format_count_rate(optimal['auto_fn'], optimal['viol_n'])}"
            f" | 直判 ExactMatch：{format_count_rate(optimal['auto_ok'], optimal['auto_total'])}"
        )
        routed_ids: list[str] = optimal["routed_ids"]
        print(
            f"触发转审的 video_id（{len(routed_ids)} 条）："
            f"{', '.join(routed_ids) if routed_ids else '无'}"
        )

        stage_run_ids: list[tuple[str, str | None, str]] = [
            ("V1", args.v1_run_id, "direct"),
            ("V2", args.v2_run_id, "direct"),
            ("V2.1", args.v2_1_run_id, "direct"),
            ("V3a", run_id, "direct"),
            ("V3b（含双信号分流）", None, "routed"),
        ]
        rows_cache: dict[str, list[dict[str, Any]]] = {
            run_id: primary_rows
        }

        def get_run_rows(stage_run_id: str) -> list[dict[str, Any]] | None:
            if stage_run_id not in rows_cache:
                try:
                    rows_cache[stage_run_id] = load_evaluation_rows(
                        conn, stage_run_id
                    )
                except sqlite3.Error:
                    rows_cache[stage_run_id] = []
            loaded = rows_cache[stage_run_id]
            return loaded if loaded else None

        stage_metrics: list[tuple[str, dict[str, Any] | None]] = []
        missing_run_ids: list[str] = []
        for stage_label, stage_run_id, mode in stage_run_ids:
            if mode == "routed":
                metrics = compute_routed_metrics(primary_rows, optimal)
            else:
                assert stage_run_id is not None
                stage_rows = get_run_rows(stage_run_id)
                if stage_rows is None:
                    missing_run_ids.append(f"{stage_label}({stage_run_id})")
                    metrics = None
                else:
                    metrics = compute_direct_metrics(stage_rows)
            stage_metrics.append((stage_label, metrics))

        print("\n【五阶段全链路总览对比表】")
        print(
            f"阶段 run_id：V1={args.v1_run_id} | V2={args.v2_run_id} | "
            f"V2.1={args.v2_1_run_id} | V3a={run_id} | "
            f"V3b=基于 {run_id} + 最优双信号分流"
        )
        overview_headers = [
            "指标",
            "V1",
            "V2",
            "V2.1",
            "V3a",
            "V3b（含双信号分流）",
        ]
        transposed_rows: list[list[str]] = []
        row_labels = [
            "Exact Match",
            "clickbait P/R/F1 (%)",
            "ai_slop P/R/F1 (%)",
            "人工复核率",
            "机审直拦误杀率（全部洁净样本）",
            "normal 组直拦误杀率",
            "hard_negative 组直拦误杀率",
            "机审直放漏检率",
            "平均耗时（ms）",
            "单条平均 input_tokens",
            "单条平均 output_tokens",
            "单条平均 cached_tokens（命中率）",
            "单条平均 reasoning_tokens（占比）",
        ]
        stage_cells = [
            build_overview_cells(metrics) for _, metrics in stage_metrics
        ]
        for metric_index, label in enumerate(row_labels):
            row = [label]
            for cells in stage_cells:
                row.append(cells[metric_index])
            transposed_rows.append(row)
        print_table(
            headers=overview_headers,
            rows=transposed_rows,
            aligns=["left", *(["right"] * 5)],
        )

        print("\n注：")
        print("  1. V1~V3a 人工复核率均为 0.00%（全量机审直判）。")
        print(
            "  2. V3b 的 Exact Match 与 clickbait/ai_slop P/R/F1 "
            f"按“机审直判池”（未转人工的 {optimal['auto_total']} 条）口径计算；"
            "直拦误杀率与直放漏检率仍以全量洁净/违规样本为分母，"
            "仅统计未转人工的直拦误杀数与直放漏检数。"
        )
        print(
            "  3. V3b 的性能与成本指标沿用基础 run_id 的全量模型调用统计；"
            "clickbait/ai_slop P/R/F1 与 calc_metrics.py 口径一致。"
        )
        if missing_run_ids:
            print(
                "  4. 以下阶段未找到评测记录，表中显示 N/A："
                + ", ".join(missing_run_ids)
            )
    finally:
        if conn is not None:
            conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
