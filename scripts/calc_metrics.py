"""Day 5: 计算 V1 评测的总体、单维、治理、错题与性能指标。

用法：
    python -B scripts/calc_metrics.py [--run-id v1_baseline] [--db PATH]
"""

from __future__ import annotations

import argparse
import math
import sqlite3
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any


PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DB_PATH = PROJECT_ROOT / "data" / "governance.db"

BADCASE_TYPES = (
    "OK",
    "FP_clickbait",
    "FP_ai_slop",
    "FP_both",
    "FN_clickbait",
    "FN_ai_slop",
    "FN_both",
    "MIXED",
)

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


def safe_ratio(numerator: int, denominator: int) -> float | None:
    return None if denominator == 0 else numerator / denominator


def format_ratio(numerator: int, denominator: int) -> str:
    if denominator == 0:
        return "N/A"
    value = numerator / denominator
    return f"{numerator}/{denominator} = {value:.4f} ({value:.2%})"


def format_score(value: float | None) -> str:
    return "N/A" if value is None else f"{value:.4f} ({value:.2%})"


def format_percent(value: float | None) -> str:
    return "N/A" if value is None else f"{value:.2%}"


def percentile_nearest_rank(
    values: Sequence[float], percentile: float
) -> float | None:
    """Return the nearest-rank percentile; for example P95 uses ceil(0.95*N)."""
    if not values:
        return None
    ordered = sorted(float(value) for value in values)
    # Multiply before dividing so integer P95 ranks do not hit float boundaries.
    rank = max(1, math.ceil((percentile * len(ordered)) / 100.0))
    return ordered[min(rank, len(ordered)) - 1]


def binary_metrics(
    rows: Sequence[Mapping[str, Any]], gt_field: str, pred_field: str
) -> dict[str, Any]:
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

    n = len(rows)
    precision = safe_ratio(tp, tp + fp)
    recall = safe_ratio(tp, tp + fn)
    f1 = safe_ratio(2 * tp, 2 * tp + fp + fn)
    accuracy = safe_ratio(tp + tn, n)
    return {
        "tp": tp,
        "fp": fp,
        "fn": fn,
        "tn": tn,
        "precision": precision,
        "recall": recall,
        "f1": f1,
        "accuracy": accuracy,
    }


def governance_metric(
    rows: Sequence[Mapping[str, Any]], target_action: str
) -> dict[str, Any]:
    count = sum(row.get("action") == target_action for row in rows)
    denominator = len(rows)
    return {
        "count": count,
        "denominator": denominator,
        "rate": safe_ratio(count, denominator),
    }


def compute_metrics(
    rows: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """Compute every report metric from joined eval_runs/videos_dataset rows."""
    n = len(rows)
    exact_match = sum(
        row.get("gt_clickbait") == row.get("pred_clickbait")
        and row.get("gt_ai_slop") == row.get("pred_ai_slop")
        for row in rows
    )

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

    video_ids_by_badcase: dict[str, list[str]] = {
        kind: [] for kind in BADCASE_TYPES
    }
    for row in rows:
        raw_kind = row.get("badcase_type")
        kind = "None" if raw_kind is None else str(raw_kind)
        video_ids_by_badcase.setdefault(kind, []).append(
            str(row.get("video_id", ""))
        )
    extra_kinds = sorted(
        kind for kind in video_ids_by_badcase if kind not in BADCASE_TYPES
    )
    badcase_distribution = []
    for kind in (*BADCASE_TYPES, *extra_kinds):
        video_ids = sorted(video_ids_by_badcase[kind])
        count = len(video_ids)
        badcase_distribution.append(
            {
                "type": kind,
                "count": count,
                "rate": safe_ratio(count, n),
                "video_ids": video_ids,
            }
        )

    latencies = [
        float(row["latency_ms"])
        for row in rows
        if row.get("latency_ms") is not None
    ]
    input_tokens_total = sum(
        int(row.get("input_tokens") or 0) for row in rows
    )
    output_tokens_total = sum(
        int(row.get("output_tokens") or 0) for row in rows
    )
    cached_tokens_total = sum(
        int(row.get("cached_tokens") or 0) for row in rows
    )
    reasoning_tokens_total = sum(
        int(row.get("reasoning_tokens") or 0) for row in rows
    )

    versions = sorted(
        {
            str(row["version"])
            for row in rows
            if row.get("version") is not None
        }
    )
    model_names = sorted(
        {
            str(row["model_name"])
            for row in rows
            if row.get("model_name") is not None
        }
    )

    return {
        "n": n,
        "versions": versions,
        "model_names": model_names,
        "exact_match": {
            "count": exact_match,
            "rate": safe_ratio(exact_match, n),
        },
        "labels": {
            "clickbait": binary_metrics(
                rows, "gt_clickbait", "pred_clickbait"
            ),
            "ai_slop": binary_metrics(rows, "gt_ai_slop", "pred_ai_slop"),
        },
        "governance": {
            "overall_false_positive": governance_metric(double_zero, "block"),
            "normal_false_positive": governance_metric(normal, "block"),
            "hard_negative_false_positive": governance_metric(
                hard_negative, "block"
            ),
            "overall_miss": governance_metric(violations, "pass"),
        },
        "badcase_distribution": badcase_distribution,
        "performance": {
            "latency_avg_ms": (
                sum(latencies) / len(latencies) if latencies else None
            ),
            "latency_max_ms": max(latencies) if latencies else None,
            "latency_p95_ms": percentile_nearest_rank(latencies, 95),
            "input_tokens_total": input_tokens_total,
            "input_tokens_avg": safe_ratio(input_tokens_total, n),
            "output_tokens_total": output_tokens_total,
            "output_tokens_avg": safe_ratio(output_tokens_total, n),
            "total_tokens": input_tokens_total + output_tokens_total,
            "cached_tokens_total": cached_tokens_total,
            "cached_tokens_avg": safe_ratio(cached_tokens_total, n),
            "input_cache_hit_rate": safe_ratio(
                cached_tokens_total, input_tokens_total
            ),
            "reasoning_tokens_total": reasoning_tokens_total,
            "reasoning_tokens_avg": safe_ratio(reasoning_tokens_total, n),
            "reasoning_output_ratio": safe_ratio(
                reasoning_tokens_total, output_tokens_total
            ),
        },
    }


def print_report(metrics: Mapping[str, Any], run_id: str) -> None:
    n = metrics["n"]
    print("=" * 78)
    print("V1 评测指标报表")
    print("=" * 78)
    print("【基本信息】")
    print(f"run_id：{run_id}")
    print(
        f"version：{', '.join(metrics['versions']) or 'N/A'}；"
        f"model_name：{', '.join(metrics['model_names']) or 'N/A'}"
    )
    print(f"评测样本数 N：{n}")

    print("\n【总体双标签完全准确率】")
    print(
        "Exact Match Accuracy："
        f"{format_ratio(metrics['exact_match']['count'], n)}"
    )

    print("\n【clickbait / ai_slop 单维指标】")
    print(
        f"{'label':<10} {'TP':>4} {'FP':>4} {'FN':>4} {'TN':>4} "
        f"{'Precision':>9} {'Recall':>9} {'F1':>9} {'Accuracy':>9}"
    )
    for label in ("clickbait", "ai_slop"):
        item = metrics["labels"][label]
        print(
            f"{label:<10} {item['tp']:>4} {item['fp']:>4} "
            f"{item['fn']:>4} {item['tn']:>4} "
            f"{format_percent(item['precision']):>9} "
            f"{format_percent(item['recall']):>9} "
            f"{format_percent(item['f1']):>9} "
            f"{format_percent(item['accuracy']):>9}"
        )

    governance = metrics["governance"]
    print("\n【核心治理指标】")
    for label, key in (
        ("整体误杀率（所有双 0 样本）", "overall_false_positive"),
        ("normal 组误杀率（normal 且双 0 样本）", "normal_false_positive"),
        (
            "hard_negative 组误杀率（hard_negative 且双 0 样本）",
            "hard_negative_false_positive",
        ),
        ("整体漏检率（所有违规样本）", "overall_miss"),
    ):
        item = governance[key]
        print(
            f"{label}："
            f"{format_ratio(item['count'], item['denominator'])}"
        )

    print("\n【badcase_type 错题分布（含 OK）】")
    print(f"{'badcase_type':<16} {'条数':>6} {'占比':>10}  video_ids")
    for item in metrics["badcase_distribution"]:
        rate = "N/A" if item["rate"] is None else f"{item['rate']:.2%}"
        video_ids = ", ".join(item["video_ids"]) or "-"
        print(
            f"{item['type']:<16} {item['count']:>6} {rate:>10}  {video_ids}"
        )

    performance = metrics["performance"]

    def format_ms(value: float | None) -> str:
        return "N/A" if value is None else f"{value:.2f} ms"

    def format_token_avg(value: float | None) -> str:
        return "N/A" if value is None else f"{value:.2f}"

    print("\n【性能与成本摘要】")
    print(
        f"耗时（ms）：平均 {format_ms(performance['latency_avg_ms'])}；"
        f"最大 {format_ms(performance['latency_max_ms'])}；"
        f"P95（最近秩）{format_ms(performance['latency_p95_ms'])}"
    )
    print(
        f"input_tokens：总计 {performance['input_tokens_total']}；"
        f"单条平均 {format_token_avg(performance['input_tokens_avg'])}"
    )
    print(
        f"output_tokens：总计 {performance['output_tokens_total']}；"
        f"单条平均 {format_token_avg(performance['output_tokens_avg'])}"
    )
    print(f"总 Token 合计：{performance['total_tokens']}")
    print(
        f"cached_tokens：总计 {performance['cached_tokens_total']}；"
        f"单条平均 {format_token_avg(performance['cached_tokens_avg'])}；"
        "输入缓存命中率 "
        f"{format_score(performance['input_cache_hit_rate'])}"
    )
    print(
        f"reasoning_tokens：总计 {performance['reasoning_tokens_total']}；"
        f"单条平均 {format_token_avg(performance['reasoning_tokens_avg'])}；"
        "思考 Token 占总输出比例 "
        f"{format_score(performance['reasoning_output_ratio'])}"
    )


def load_evaluation_rows(db_path: Path, run_id: str) -> list[dict[str, Any]]:
    """Read joined results through a read-only SQLite connection."""
    db_uri = f"{db_path.resolve().as_uri()}?mode=ro"
    conn = sqlite3.connect(db_uri, uri=True)
    try:
        conn.row_factory = sqlite3.Row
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
            dict(row)
            for row in conn.execute(query, (run_id,)).fetchall()
        ]
    finally:
        conn.close()


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="计算 V1 评测指标报表。")
    parser.add_argument("--run-id", default="v1_baseline")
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
        rows = load_evaluation_rows(db_path, args.run_id)
    except sqlite3.Error as exc:
        print(f"错误：读取评测结果失败：{exc}", file=sys.stderr)
        return 1
    if not rows:
        print(
            f"提示：未找到 run_id={args.run_id!r} 的评测记录"
            "（eval_runs 与 videos_dataset 联表后为空），请先运行评测脚本。",
            file=sys.stderr,
        )
        return 1

    metrics = compute_metrics(rows)
    print_report(metrics, args.run_id)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
