"""L1 → L2 → L3 级联机审策略离线分析（纯本地只读）。

用法：
    python scripts/eval_cascade.py [--db data/governance.db]
                                   [--v1-run-id v1_baseline]
                                   [--l1-run-id v3_l1_nothink]
                                   [--l2-run-id v3_rag_cot]
                                   [--price-miss 2.0]
                                   [--price-hit 0.2]
                                   [--price-out 3.0]

安全约束：
    - 仅使用 Python 标准库，不调用任何模型 API；
    - SQLite 通过 ``mode=ro`` URI 打开，并开启 ``PRAGMA query_only = ON``；
    - 本脚本不读取、不输出 ``.env``，也不包含任何写库语句。
"""

from __future__ import annotations

import argparse
import math
import sqlite3
import statistics
import sys
import unicodedata
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any


PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DB_PATH = PROJECT_ROOT / "data" / "governance.db"
DEFAULT_V1_RUN_ID = "v1_baseline"
DEFAULT_L1_RUN_ID = "v3_l1_nothink"
DEFAULT_L2_RUN_ID = "v3_rag_cot"
EXPECTED_SAMPLE_COUNT = 63
KEY_SAMPLE_IDS = (
    "VID_005",
    "VID_008",
    "VID_020",
    "VID_024",
    "VID_028",
    "VID_040",
)
CONFIDENCE_BUCKETS: tuple[tuple[str, float | None, float | None], ...] = (
    ("< 0.75", None, 0.75),
    ("0.75-0.79", 0.75, 0.80),
    ("0.80-0.84", 0.80, 0.85),
    ("0.85-0.89", 0.85, 0.90),
    (">= 0.90", 0.90, None),
)


class DataValidationError(ValueError):
    """Raised when the evaluation data cannot support a valid comparison."""


def configure_utf8_output() -> None:
    """Make Windows console streams safe for Chinese output."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except (AttributeError, OSError, ValueError):
            pass


def non_negative_price(value: str) -> float:
    try:
        parsed = float(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("单价必须是数字") from exc
    if not math.isfinite(parsed) or parsed < 0:
        raise argparse.ArgumentTypeError("单价必须是非负有限数")
    return parsed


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
    """Render a CJK-width-aware box table in the existing project style."""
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


def safe_ratio(numerator: int | float, denominator: int | float) -> float | None:
    return None if denominator == 0 else numerator / denominator


def format_count_rate(numerator: int, denominator: int) -> str:
    rate = safe_ratio(numerator, denominator)
    if rate is None:
        return f"{numerator}/{denominator} (N/A)"
    return f"{numerator}/{denominator} ({rate * 100:.2f}%)"


def format_rate(rate: float | None) -> str:
    return "N/A" if rate is None else f"{rate * 100:.2f}%"


def format_number(value: float | int | None, decimals: int = 2) -> str:
    if value is None:
        return "N/A"
    return f"{float(value):,.{decimals}f}"


def format_cost_change(value: float | None, *, baseline: bool = False) -> str:
    if value is None:
        return "N/A"
    if baseline:
        return f"{value:.2f}% (基准)"
    return f"{value:+.2f}%"


def connect_readonly(db_path: Path) -> sqlite3.Connection:
    """Open SQLite strictly read-only and enforce query_only at session level."""
    db_uri = f"{db_path.resolve().as_uri()}?mode=ro"
    conn = sqlite3.connect(db_uri, uri=True)
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA query_only = ON")
        conn.execute("PRAGMA busy_timeout = 5000")
        setting = conn.execute("PRAGMA query_only").fetchone()
        if setting is None or int(setting[0]) != 1:
            raise sqlite3.OperationalError("PRAGMA query_only 未能开启")
    except sqlite3.Error:
        conn.close()
        raise
    return conn


EVAL_ROWS_SQL_TEMPLATE = """
SELECT
    e.video_id,
    v.video_id AS dataset_video_id,
    v.sample_group,
    v.gt_clickbait,
    v.gt_ai_slop,
    e.pred_clickbait,
    e.pred_ai_slop,
    e.action,
    e.confidence,
    e.latency_ms,
    e.input_tokens,
    {cached_tokens_expr} AS cached_tokens,
    e.output_tokens,
    {reasoning_tokens_expr} AS reasoning_tokens
FROM eval_runs AS e
LEFT JOIN videos_dataset AS v ON v.video_id = e.video_id
WHERE e.run_id = ?
ORDER BY e.video_id ASC
"""


def load_evaluation_rows(
    conn: sqlite3.Connection, run_id: str
) -> list[dict[str, Any]]:
    """Load one run joined with dataset labels; never write to the database."""
    eval_columns = {
        str(row[1]) for row in conn.execute("PRAGMA table_info(eval_runs)")
    }
    if not eval_columns:
        raise sqlite3.OperationalError("eval_runs 表不存在")
    cached_expr = (
        "COALESCE(e.cached_tokens, 0)"
        if "cached_tokens" in eval_columns
        else "0"
    )
    reasoning_expr = (
        "COALESCE(e.reasoning_tokens, 0)"
        if "reasoning_tokens" in eval_columns
        else "0"
    )
    query = EVAL_ROWS_SQL_TEMPLATE.format(
        cached_tokens_expr=cached_expr,
        reasoning_tokens_expr=reasoning_expr,
    )
    return [dict(row) for row in conn.execute(query, (run_id,)).fetchall()]


def _ids_text(ids: Sequence[str], limit: int = 12) -> str:
    shown = list(ids[:limit])
    suffix = f" ...（共 {len(ids)} 条）" if len(ids) > limit else ""
    return ", ".join(shown) + suffix


def load_aligned_runs(
    conn: sqlite3.Connection,
    v1_run_id: str,
    l1_run_id: str,
    l2_run_id: str,
) -> tuple[
    list[dict[str, Any]],
    list[dict[str, Any]],
    list[dict[str, Any]],
]:
    """Load V1/L1/L2 and enforce the one-to-one 63-row data contract."""
    loaded: dict[str, list[dict[str, Any]]] = {}
    for label, run_id in (
        ("V1", v1_run_id),
        ("L1", l1_run_id),
        ("L2", l2_run_id),
    ):
        rows = load_evaluation_rows(conn, run_id)
        if not rows:
            raise DataValidationError(
                f"{label}({run_id}) 在 eval_runs 与 videos_dataset 联表后无记录。"
            )
        unjoined = sorted(
            str(row.get("video_id"))
            for row in rows
            if row.get("dataset_video_id") is None
        )
        if unjoined:
            raise DataValidationError(
                f"{label}({run_id}) 有 {len(unjoined)} 条评测记录的 video_id "
                f"不在 videos_dataset 中：{_ids_text(unjoined)}。"
            )
        ids = [str(row["video_id"]) for row in rows]
        duplicate_ids = sorted(
            video_id for video_id, count in Counter(ids).items() if count > 1
        )
        if duplicate_ids:
            raise DataValidationError(
                f"{label}({run_id}) 存在重复 video_id，无法一一对应："
                f"{_ids_text(duplicate_ids)}。"
            )
        loaded[label] = rows

    v1_rows, l1_rows, l2_rows = (
        loaded["V1"],
        loaded["L1"],
        loaded["L2"],
    )
    v1_ids = {str(row["video_id"]) for row in v1_rows}
    l1_ids = {str(row["video_id"]) for row in l1_rows}
    l2_ids = {str(row["video_id"]) for row in l2_rows}
    if l1_ids != l2_ids:
        only_l1 = sorted(l1_ids - l2_ids)
        only_l2 = sorted(l2_ids - l1_ids)
        raise DataValidationError(
            f"L1({l1_run_id}) 与 L2({l2_run_id}) 的 video_id 集合不一致"
            f"（一一对应核验失败）：仅 L1 有 {len(only_l1)} 条"
            f"[{_ids_text(only_l1)}]；仅 L2 有 {len(only_l2)} 条"
            f"[{_ids_text(only_l2)}]。"
        )
    if len(l1_ids) != EXPECTED_SAMPLE_COUNT:
        raise DataValidationError(
            f"L1({l1_run_id}) 与 L2({l2_run_id}) 对齐后为 {len(l1_ids)} 条，"
            f"预期 {EXPECTED_SAMPLE_COUNT} 条；无法按既定口径输出。"
        )
    if v1_ids != l1_ids:
        only_v1 = sorted(v1_ids - l1_ids)
        only_aligned = sorted(l1_ids - v1_ids)
        raise DataValidationError(
            f"V1({v1_run_id}) 与 L1/L2 对齐集合不一致：仅 V1 有 "
            f"{len(only_v1)} 条[{_ids_text(only_v1)}]；仅 L1/L2 有 "
            f"{len(only_aligned)} 条[{_ids_text(only_aligned)}]。"
        )
    return v1_rows, l1_rows, l2_rows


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


def row_latency_ms(row: Mapping[str, Any]) -> float:
    value = row.get("latency_ms")
    return 0.0 if value is None else float(value)


def single_call_cost(
    row: Mapping[str, Any],
    prices: tuple[float, float, float],
) -> float:
    """Return one call's CNY cost using the exact required three-price formula."""
    price_miss, price_hit, price_out = prices
    input_tokens = int(row.get("input_tokens") or 0)
    cached_tokens = int(row.get("cached_tokens") or 0)
    output_tokens = int(row.get("output_tokens") or 0)
    uncached_tokens = max(0, input_tokens - cached_tokens)
    hit_tokens = max(0, cached_tokens)
    return (
        uncached_tokens * price_miss
        + hit_tokens * price_hit
        + output_tokens * price_out
    ) / 1_000_000.0


def percentile_nearest_rank(
    values: Sequence[float], percentile: float
) -> float | None:
    """Nearest-rank percentile, identical to analyze_roi.py/calc_metrics.py."""
    if not values:
        return None
    ordered = sorted(float(value) for value in values)
    rank = max(1, math.ceil((percentile * len(ordered)) / 100.0))
    return ordered[min(rank, len(ordered)) - 1]


def compute_confidence_buckets(
    l1_rows: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    for label, lower, upper in CONFIDENCE_BUCKETS:
        bucket = [
            row
            for row in l1_rows
            if (lower is None or row_confidence(row) >= lower)
            and (upper is None or row_confidence(row) < upper)
        ]
        total = len(bucket)
        wrong = sum(not is_exact_match(row) for row in bucket)
        fp = sum(is_clean(row) and pred_block(row) for row in bucket)
        fn = sum(is_violation(row) and not pred_block(row) for row in bucket)
        other = sum(
            not is_exact_match(row)
            and not (is_clean(row) and pred_block(row))
            and not (is_violation(row) and not pred_block(row))
            for row in bucket
        )
        results.append(
            {
                "bucket": label,
                "total": total,
                "wrong": wrong,
                "wrong_rate": safe_ratio(wrong, total),
                "fp": fp,
                "fn": fn,
                "other": other,
            }
        )
    return results


def print_alignment(
    v1_run_id: str,
    l1_run_id: str,
    l2_run_id: str,
    v1_rows: Sequence[Mapping[str, Any]],
    l1_rows: Sequence[Mapping[str, Any]],
    l2_rows: Sequence[Mapping[str, Any]],
) -> None:
    n = len(l1_rows)
    zero_reasoning = sum(row_reasoning_tokens(row) == 0 for row in l1_rows)
    print("\n【数据对齐核查】")
    print(
        f"  记录数：V1({v1_run_id})={len(v1_rows)}，"
        f"L1({l1_run_id})={len(l1_rows)}，L2({l2_run_id})={len(l2_rows)}"
    )
    print(
        f"  L1 与 L2 的 video_id 集合：完全一致，{n}/{n} 条一一对应"
        f"（预期 {EXPECTED_SAMPLE_COUNT} 条）。"
    )
    print(
        f"  V1 与 L1/L2 的 video_id 集合：完全一致，"
        f"{len(v1_rows)}/{n} 条一一对应。"
    )
    print(
        f"  L1 reasoning_tokens == 0 核验结果：{zero_reasoning}/{n} 条为零"
        f"（{format_rate(safe_ratio(zero_reasoning, n))}），"
        f"非零 {n - zero_reasoning} 条。"
    )


def print_confidence_block(
    l1_rows: Sequence[Mapping[str, Any]],
) -> None:
    print("\n【区块 1】L1 自信度体检与 6 条关键样本 L1 vs L2 对照表")
    print("\n表 1-1：L1 按 confidence 分桶（边界为左闭右开）")
    bucket_rows = [
        [
            item["bucket"],
            str(item["total"]),
            str(item["wrong"]),
            format_rate(item["wrong_rate"]),
            str(item["fp"]),
            str(item["fn"]),
            str(item["other"]),
        ]
        for item in compute_confidence_buckets(l1_rows)
    ]
    print_table(
        [
            "confidence 桶",
            "总数",
            "错题数",
            "错题率",
            "FP(双0误杀)",
            "FN(违规漏放)",
            "其他标签偏差",
        ],
        bucket_rows,
        ["left", "right", "right", "right", "right", "right", "right"],
    )
    print(
        "注：分桶区间为 <0.75、[0.75,0.80)、[0.80,0.85)、"
        "[0.85,0.90)、>=0.90；错题 = 双标签未全对；"
        "FP/FN/其他均为条数，且 错题数 = FP + FN + 其他标签偏差。"
    )


def _format_label(value: Any) -> str:
    if value is None:
        return "N/A"
    try:
        return str(int(value))
    except (TypeError, ValueError):
        return str(value)


def format_label_pair(
    clickbait: Any,
    ai_slop: Any,
) -> str:
    if clickbait is None or ai_slop is None:
        return "N/A"
    return f"({_format_label(clickbait)},{_format_label(ai_slop)})"


def format_prediction_cell(
    row: Mapping[str, Any] | None,
    *,
    include_reasoning: bool,
) -> str:
    if row is None:
        return "N/A"
    pred = format_label_pair(
        row.get("pred_clickbait"), row.get("pred_ai_slop")
    )
    action = str(row.get("action") or "N/A")
    confidence = row.get("confidence")
    conf_text = "N/A" if confidence is None else f"{float(confidence):.2f}"
    latency = row.get("latency_ms")
    latency_text = "N/A" if latency is None else f"{float(latency):.0f}"
    parts = [pred, action, conf_text, latency_text]
    if include_reasoning:
        rt = row.get("reasoning_tokens")
        parts.append("N/A" if rt is None else str(int(rt)))
    return "/".join(parts)


def build_key_sample_rows(
    l1_rows: Sequence[Mapping[str, Any]],
    l2_rows: Sequence[Mapping[str, Any]],
) -> list[list[str]]:
    l1_by_id = {str(row["video_id"]): row for row in l1_rows}
    l2_by_id = {str(row["video_id"]): row for row in l2_rows}
    rows: list[list[str]] = []
    for video_id in KEY_SAMPLE_IDS:
        l1_row = l1_by_id.get(video_id)
        l2_row = l2_by_id.get(video_id)
        source = l1_row if l1_row is not None else l2_row
        group = (
            str(source.get("sample_group") or "N/A")
            if source is not None
            else "N/A"
        )
        gt = (
            format_label_pair(
                source.get("gt_clickbait"), source.get("gt_ai_slop")
            )
            if source is not None
            else "N/A"
        )
        rows.append(
            [
                video_id,
                group,
                gt,
                format_prediction_cell(l1_row, include_reasoning=False),
                format_prediction_cell(l2_row, include_reasoning=True),
            ]
        )
    return rows


def print_key_samples_block(
    l1_rows: Sequence[Mapping[str, Any]],
    l2_rows: Sequence[Mapping[str, Any]],
) -> None:
    print("\n表 1-2：6 条关键样本 L1（关思考）vs L2（开思考）并排对照")
    print_table(
        [
            "video_id",
            "sample_group",
            "GT",
            "L1 Pred/action/conf/lat(ms)",
            "L2 Pred/action/conf/lat(ms)/rt",
        ],
        build_key_sample_rows(l1_rows, l2_rows),
        ["left", "left", "left", "left", "left"],
    )
    print(
        "注：Pred=(clickbait,ai_slop)；conf 为 confidence；"
        "lat(ms) 为 latency_ms；rt 为 L2 的 reasoning_tokens。"
    )


@dataclass(frozen=True)
class StrategySpec:
    key: str
    group: str
    name: str
    mode: str
    entry_rule: Callable[[Mapping[str, Any]], bool] | None = None
    review_rule: Callable[[Mapping[str, Any]], bool] | None = None


@dataclass(frozen=True)
class SampleOutcome:
    video_id: str
    final_row: Mapping[str, Any]
    used_l1: bool
    used_l2: bool
    l2_upgraded: bool
    human_review: bool
    latency_ms: float
    cost_cny: float


def _confidence_lt(threshold: float) -> Callable[[Mapping[str, Any]], bool]:
    def rule(row: Mapping[str, Any]) -> bool:
        return row_confidence(row) < threshold

    return rule


def block_and_conf_lt_085(row: Mapping[str, Any]) -> bool:
    return pred_block(row) and row_confidence(row) < 0.85


def block_and_conf_lt_085_or_rt_ge_1500(
    row: Mapping[str, Any],
) -> bool:
    return pred_block(row) and (
        row_confidence(row) < 0.85 or row_reasoning_tokens(row) >= 1500
    )


def conf_lt_080_or_rt_ge_2500(row: Mapping[str, Any]) -> bool:
    return row_confidence(row) < 0.80 or row_reasoning_tokens(row) >= 2500


def block_or_conf_lt_085(row: Mapping[str, Any]) -> bool:
    return pred_block(row) or row_confidence(row) < 0.85


def build_strategy_specs(
    v1_run_id: str,
    l1_run_id: str,
    l2_run_id: str,
) -> list[StrategySpec]:
    baseline = "单级基准"
    two_stage = "两级纯机审"
    three_stage = "三级人机协同"
    l3_block_conf = block_and_conf_lt_085
    return [
        StrategySpec(
            "v1", baseline, f"V1 基线 ({v1_run_id})", "v1"
        ),
        StrategySpec(
            "pure_l1", baseline, f"纯 L1 ({l1_run_id})", "l1"
        ),
        StrategySpec(
            "pure_l2", baseline, f"纯 L2 ({l2_run_id})", "l2"
        ),
        StrategySpec(
            "v3b",
            baseline,
            "V3b (纯L2 + pred_block & l2_conf<0.85)",
            "l2",
            review_rule=l3_block_conf,
        ),
        StrategySpec(
            "t2_1",
            two_stage,
            "T2-1: l1_conf < 0.80",
            "cascade",
            entry_rule=_confidence_lt(0.80),
        ),
        StrategySpec(
            "t2_2",
            two_stage,
            "T2-2: l1_conf < 0.85",
            "cascade",
            entry_rule=_confidence_lt(0.85),
        ),
        StrategySpec(
            "t2_3",
            two_stage,
            "T2-3: l1_conf < 0.90",
            "cascade",
            entry_rule=_confidence_lt(0.90),
        ),
        StrategySpec(
            "t2_4",
            two_stage,
            "T2-4: l1_pred_block",
            "cascade",
            entry_rule=pred_block,
        ),
        StrategySpec(
            "t2_5",
            two_stage,
            "T2-5: l1_pred_block OR l1_conf < 0.85",
            "cascade",
            entry_rule=block_or_conf_lt_085,
        ),
        StrategySpec(
            "t3_1",
            three_stage,
            "T3-1: L2(l1_conf<0.85) -> L3(l2_blk & l2_conf<0.85)",
            "cascade",
            entry_rule=_confidence_lt(0.85),
            review_rule=l3_block_conf,
        ),
        StrategySpec(
            "t3_2",
            three_stage,
            "T3-2: L2(l1_conf<0.90) -> L3(l2_blk & l2_conf<0.85)",
            "cascade",
            entry_rule=_confidence_lt(0.90),
            review_rule=l3_block_conf,
        ),
        StrategySpec(
            "t3_3",
            three_stage,
            "T3-3: L2(l1_blk|l1_conf<0.85) -> L3(l2_blk & l2_conf<0.85)",
            "cascade",
            entry_rule=block_or_conf_lt_085,
            review_rule=l3_block_conf,
        ),
        StrategySpec(
            "t3_4",
            three_stage,
            "T3-4: L2(l1_conf<0.85) -> "
            "L3(l2_blk & (l2_conf<0.85|l2_rt>=1500))",
            "cascade",
            entry_rule=_confidence_lt(0.85),
            review_rule=block_and_conf_lt_085_or_rt_ge_1500,
        ),
        StrategySpec(
            "t3_5",
            three_stage,
            "T3-5: L2(l1_conf<0.90) -> L3(l2_conf<0.80|l2_rt>=2500)",
            "cascade",
            entry_rule=_confidence_lt(0.90),
            review_rule=conf_lt_080_or_rt_ge_2500,
        ),
    ]


def simulate_strategy(
    spec: StrategySpec,
    v1_rows: Sequence[Mapping[str, Any]],
    l1_rows: Sequence[Mapping[str, Any]],
    l2_rows: Sequence[Mapping[str, Any]],
    prices: tuple[float, float, float],
) -> list[SampleOutcome]:
    """Simulate one strategy sample by sample with strict cost accumulation."""
    v1_by_id = {str(row["video_id"]): row for row in v1_rows}
    l1_by_id = {str(row["video_id"]): row for row in l1_rows}
    l2_by_id = {str(row["video_id"]): row for row in l2_rows}
    outcomes: list[SampleOutcome] = []
    for video_id in sorted(l1_by_id):
        if video_id not in v1_by_id or video_id not in l2_by_id:
            raise DataValidationError(
                f"策略 {spec.name} 无法对齐 video_id={video_id!r}。"
            )
        row1 = l1_by_id[video_id]
        row2 = l2_by_id[video_id]
        row_v1 = v1_by_id[video_id]
        used_l1 = False
        used_l2 = False
        l2_upgraded = False
        human_review = False

        if spec.mode == "v1":
            final_row = row_v1
            latency_ms = row_latency_ms(row_v1)
            cost_cny = single_call_cost(row_v1, prices)
        elif spec.mode == "l1":
            used_l1 = True
            final_row = row1
            latency_ms = row_latency_ms(row1)
            cost_cny = single_call_cost(row1, prices)
        elif spec.mode == "l2":
            used_l2 = True
            final_row = row2
            latency_ms = row_latency_ms(row2)
            cost_cny = single_call_cost(row2, prices)
            if spec.review_rule is not None:
                human_review = bool(spec.review_rule(row2))
        elif spec.mode == "cascade":
            if spec.entry_rule is None:
                raise ValueError(f"级联策略 {spec.name} 缺少 L2 入口规则")
            used_l1 = True
            l2_upgraded = bool(spec.entry_rule(row1))
            if l2_upgraded:
                used_l2 = True
                final_row = row2
                latency_ms = row_latency_ms(row1) + row_latency_ms(row2)
                cost_cny = single_call_cost(row1, prices) + single_call_cost(
                    row2, prices
                )
                # L3 is reachable only inside the entered-L2 branch.
                if spec.review_rule is not None:
                    human_review = bool(spec.review_rule(row2))
            else:
                final_row = row1
                latency_ms = row_latency_ms(row1)
                cost_cny = single_call_cost(row1, prices)
        else:
            raise ValueError(f"未知策略模式：{spec.mode!r}")

        outcomes.append(
            SampleOutcome(
                video_id=video_id,
                final_row=final_row,
                used_l1=used_l1,
                used_l2=used_l2,
                l2_upgraded=l2_upgraded,
                human_review=human_review,
                latency_ms=latency_ms,
                cost_cny=cost_cny,
            )
        )
    return outcomes


def summarize_outcomes(
    outcomes: Sequence[SampleOutcome],
) -> dict[str, Any]:
    total = len(outcomes)
    clean_n = sum(is_clean(outcome.final_row) for outcome in outcomes)
    violation_n = sum(
        is_violation(outcome.final_row) for outcome in outcomes
    )
    l2_upgraded = sum(outcome.l2_upgraded for outcome in outcomes)
    human_reviewed = sum(outcome.human_review for outcome in outcomes)
    direct = [
        outcome for outcome in outcomes if not outcome.human_review
    ]
    exact_ok = sum(is_exact_match(outcome.final_row) for outcome in direct)
    auto_fp = sum(
        is_clean(outcome.final_row) and pred_block(outcome.final_row)
        for outcome in direct
    )
    auto_fn = sum(
        is_violation(outcome.final_row) and not pred_block(outcome.final_row)
        for outcome in direct
    )
    latencies = [float(outcome.latency_ms) for outcome in outcomes]
    latency_avg = (
        math.fsum(latencies) / total if total else None
    )
    latency_p50 = (
        float(statistics.median(latencies)) if latencies else None
    )
    cost_per_1000 = (
        math.fsum(outcome.cost_cny for outcome in outcomes) / total * 1000.0
        if total
        else None
    )
    return {
        "total": total,
        "clean_n": clean_n,
        "violation_n": violation_n,
        "l2_upgraded": l2_upgraded,
        "l2_upgrade_rate": safe_ratio(l2_upgraded, total),
        "human_reviewed": human_reviewed,
        "human_review_rate": safe_ratio(human_reviewed, total),
        "direct_n": len(direct),
        "exact_ok": exact_ok,
        "exact_rate": safe_ratio(exact_ok, len(direct)),
        "auto_fp": auto_fp,
        "auto_fp_rate": safe_ratio(auto_fp, clean_n),
        "auto_fn": auto_fn,
        "auto_fn_rate": safe_ratio(auto_fn, violation_n),
        "latency_avg_ms": latency_avg,
        "latency_p50_ms": latency_p50,
        "latency_p95_ms": percentile_nearest_rank(latencies, 95),
        "cost_per_1000": cost_per_1000,
    }


def evaluate_strategy(
    spec: StrategySpec,
    v1_rows: Sequence[Mapping[str, Any]],
    l1_rows: Sequence[Mapping[str, Any]],
    l2_rows: Sequence[Mapping[str, Any]],
    prices: tuple[float, float, float],
) -> dict[str, Any]:
    outcomes = simulate_strategy(spec, v1_rows, l1_rows, l2_rows, prices)
    metrics = summarize_outcomes(outcomes)
    metrics.update(
        {"key": spec.key, "group": spec.group, "name": spec.name}
    )
    return metrics


def percent_change(
    current: float | None, baseline: float | None
) -> float | None:
    if current is None or baseline is None or baseline == 0:
        return None
    return (current / baseline - 1.0) * 100.0


def evaluate_all_strategies(
    specs: Sequence[StrategySpec],
    v1_rows: Sequence[Mapping[str, Any]],
    l1_rows: Sequence[Mapping[str, Any]],
    l2_rows: Sequence[Mapping[str, Any]],
    prices: tuple[float, float, float],
) -> list[dict[str, Any]]:
    metrics = [
        evaluate_strategy(spec, v1_rows, l1_rows, l2_rows, prices)
        for spec in specs
    ]
    by_key = {item["key"]: item for item in metrics}
    v1_cost = by_key["v1"]["cost_per_1000"]
    v3a_cost = by_key["pure_l2"]["cost_per_1000"]
    for item in metrics:
        item["cost_vs_v1_pct"] = percent_change(
            item["cost_per_1000"], v1_cost
        )
        item["cost_vs_v3a_pct"] = percent_change(
            item["cost_per_1000"], v3a_cost
        )
    return metrics


def print_strategy_block(
    metrics: Sequence[Mapping[str, Any]],
) -> None:
    first = metrics[0]
    total = int(first["total"])
    clean_n = int(first["clean_n"])
    violation_n = int(first["violation_n"])
    print("\n【区块 2】单级基准 + 两级机审 + 三级人机协同完整级联策略对比表")
    print(
        "V3a 口径 = 纯 L2；T2/T3 未进入 L2 的样本记 L1，进入 L2 的样本"
        "累加 L1+L2 的耗时与费用，L3 仅计转人工、不另计人工耗时/费用。"
    )
    rows: list[list[str]] = []
    for item in metrics:
        rows.append(
            [
                str(item["group"]),
                str(item["name"]),
                format_count_rate(
                    int(item["l2_upgraded"]), int(item["total"])
                ),
                format_count_rate(
                    int(item["human_reviewed"]), int(item["total"])
                ),
                format_count_rate(
                    int(item["exact_ok"]), int(item["direct_n"])
                ),
                format_count_rate(int(item["auto_fp"]), int(item["clean_n"])),
                format_count_rate(
                    int(item["auto_fn"]), int(item["violation_n"])
                ),
                format_number(item.get("latency_avg_ms"), 2),
                format_number(item.get("latency_p50_ms"), 2),
                format_number(item.get("latency_p95_ms"), 2),
                format_number(item.get("cost_per_1000"), 4),
                format_cost_change(
                    item.get("cost_vs_v1_pct"),
                    baseline=item["key"] == "v1",
                ),
                format_cost_change(
                    item.get("cost_vs_v3a_pct"),
                    baseline=item["key"] == "pure_l2",
                ),
            ]
        )
    print_table(
        [
            "分组",
            "策略",
            f"L2升级率(/{total})",
            f"L3人审率(/{total})",
            "机审直判 ExactMatch",
            f"直拦误杀(/{clean_n})",
            f"直放漏检(/{violation_n})",
            "累加均耗时(ms)",
            "累加 P50(ms)",
            "累加 P95(ms)",
            "千条综合成本(CNY)",
            "成本 vs V1",
            "成本 vs V3a",
        ],
        rows,
        ["left", "left", *(["right"] * 11)],
    )
    print(
        "注：1) 单级基准均为直接调用，不计 L1→L2 升级；其中纯 L2 与 V3b "
        "只记 L2 自身的耗时与费用，V1/纯 L1 各记自身。"
    )
    print(
        "    2) V3b 以纯 L2 为预测，当 l2_pred_block 且 l2_conf<0.85 时转 L3；"
        "T3 的 L3 规则只在样本已进入 L2 后生效。"
    )
    print(
        "    3) 机审直判 ExactMatch 的分母是未转 L3 的直判池；直拦误杀分母"
        "始终为全量双 0 样本数，直放漏检分母始终为全量违规样本数。"
    )
    print(
        "    4) P50 为标准中位数；P95 为最近秩 ceil(0.95×N)。"
        "成本 vs 基准 = (本策略千条成本 / 基准千条成本 - 1) × 100%。"
    )


CRITERIA: tuple[tuple[str, str, str, str], ...] = (
    ("exact_rate", "机审直判 ExactMatch", "max", "rate"),
    ("auto_fp_rate", "直拦误杀率", "min", "rate"),
    ("auto_fn_rate", "直放漏检率", "min", "rate"),
    ("latency_avg_ms", "累加均耗时", "min", "ms"),
    ("cost_per_1000", "千条综合成本", "min", "cost"),
)


def evaluate_superiority(
    strategies: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    by_key = {str(item["key"]): item for item in strategies}
    baseline = by_key["v1"]
    verdicts: list[dict[str, Any]] = []
    for item in strategies:
        if item["key"] == "v1":
            continue
        checks: list[dict[str, Any]] = []
        for key, label, direction, kind in CRITERIA:
            candidate_value = item.get(key)
            baseline_value = baseline.get(key)
            if candidate_value is None or baseline_value is None:
                strictly_better = False
                not_worse = False
                delta: float | None = None
            else:
                delta = float(candidate_value) - float(baseline_value)
                if direction == "max":
                    strictly_better = candidate_value > baseline_value
                    not_worse = candidate_value >= baseline_value
                else:
                    strictly_better = candidate_value < baseline_value
                    not_worse = candidate_value <= baseline_value
            checks.append(
                {
                    "criterion": key,
                    "label": label,
                    "direction": direction,
                    "kind": kind,
                    "candidate": candidate_value,
                    "baseline": baseline_value,
                    "delta": delta,
                    "strict": strictly_better,
                    "not_worse": not_worse,
                    "metrics": item,
                }
            )
        strict_count = sum(check["strict"] for check in checks)
        not_worse_count = sum(check["not_worse"] for check in checks)
        verdicts.append(
            {
                "name": item["name"],
                "metrics": item,
                "checks": checks,
                "strict_count": strict_count,
                "not_worse_count": not_worse_count,
                "all_strict": strict_count == len(CRITERIA),
                "boundary_qualified": not_worse_count == len(CRITERIA)
                and strict_count >= len(CRITERIA) - 1,
            }
        )

    all_strict = [item for item in verdicts if item["all_strict"]]
    boundary = [item for item in verdicts if item["boundary_qualified"]]
    closest: list[dict[str, Any]] = []
    if not all_strict and verdicts:
        best_rank = max(
            (item["strict_count"], item["not_worse_count"])
            for item in verdicts
        )
        closest = [
            item
            for item in verdicts
            if (item["strict_count"], item["not_worse_count"]) == best_rank
        ]
    return {
        "baseline": baseline,
        "candidates": verdicts,
        "all_strict": all_strict,
        "boundary": boundary,
        "closest": closest,
    }


def format_criterion_delta(check: Mapping[str, Any]) -> str:
    """Detailed signed change of a candidate relative to V1."""
    candidate = check["candidate"]
    baseline = check["baseline"]
    if candidate is None or baseline is None:
        return "N/A"
    candidate_value = float(candidate)
    baseline_value = float(baseline)
    delta = candidate_value - baseline_value
    kind = check["kind"]
    if kind == "rate":
        return f"{delta * 100.0:+.2f}pp"
    if kind == "ms":
        return (
            f"{delta:+.2f} ms"
            f"（{candidate_value:.2f} vs {baseline_value:.2f}）"
        )
    return (
        f"{delta:+.4f} CNY/千条"
        f"（{candidate_value:.4f} vs {baseline_value:.4f}）"
    )


def format_check_change(
    check: Mapping[str, Any], baseline_metrics: Mapping[str, Any]
) -> str:
    """Detailed change with both candidate and V1 counts where applicable."""
    candidate_metrics = check["metrics"]
    candidate = check["candidate"]
    baseline = check["baseline"]
    if candidate is None or baseline is None:
        return f"{check['label']} N/A"
    delta = float(candidate) - float(baseline)
    key = check["criterion"]
    if key == "exact_rate":
        return (
            f"{check['label']} {delta * 100.0:+.2f}pp"
            f"（{int(candidate_metrics['exact_ok'])}/"
            f"{int(candidate_metrics['direct_n'])} vs "
            f"{int(baseline_metrics['exact_ok'])}/"
            f"{int(baseline_metrics['direct_n'])}）"
        )
    if key == "auto_fp_rate":
        return (
            f"{check['label']} {delta * 100.0:+.2f}pp"
            f"（{int(candidate_metrics['auto_fp'])}/"
            f"{int(candidate_metrics['clean_n'])} vs "
            f"{int(baseline_metrics['auto_fp'])}/"
            f"{int(baseline_metrics['clean_n'])}）"
        )
    if key == "auto_fn_rate":
        return (
            f"{check['label']} {delta * 100.0:+.2f}pp"
            f"（{int(candidate_metrics['auto_fn'])}/"
            f"{int(candidate_metrics['violation_n'])} vs "
            f"{int(baseline_metrics['auto_fn'])}/"
            f"{int(baseline_metrics['violation_n'])}）"
        )
    if key == "latency_avg_ms":
        return (
            f"{check['label']} {delta:+.2f} ms"
            f"（{float(candidate):.2f} vs {float(baseline):.2f}）"
        )
    return (
        f"{check['label']} {delta:+.4f} CNY/千条"
        f"（{float(candidate):.4f} vs {float(baseline):.4f}）"
    )


def print_superiority_block(
    strategies: Sequence[Mapping[str, Any]],
) -> None:
    verdict = evaluate_superiority(strategies)
    baseline = verdict["baseline"]
    print("\n【区块 3】全面超越 V1 判定")
    print(
        f"V1 基准：ExactMatch "
        f"{format_count_rate(int(baseline['exact_ok']), int(baseline['direct_n']))}"
        f" | 直拦误杀 "
        f"{format_count_rate(int(baseline['auto_fp']), int(baseline['clean_n']))}"
        f" | 直放漏检 "
        f"{format_count_rate(int(baseline['auto_fn']), int(baseline['violation_n']))}"
        f" | 累加均耗时 {format_number(baseline['latency_avg_ms'], 2)} ms"
        f" | 千条成本 {format_number(baseline['cost_per_1000'], 4)} CNY"
    )
    print(
        "五项严格优于的方向：ExactMatch 更高；直拦误杀率、直放漏检率、"
        "累加均耗时、千条综合成本更低。"
    )
    rows: list[list[str]] = []
    for item in verdict["candidates"]:
        check_by_key = {
            check["criterion"]: check for check in item["checks"]
        }
        rows.append(
            [
                str(item["name"]),
                format_criterion_delta(check_by_key["exact_rate"]),
                format_criterion_delta(check_by_key["auto_fp_rate"]),
                format_criterion_delta(check_by_key["auto_fn_rate"]),
                format_criterion_delta(check_by_key["latency_avg_ms"]),
                format_criterion_delta(check_by_key["cost_per_1000"]),
                str(item["strict_count"]),
                "是" if item["all_strict"] else "否",
                "是" if item["boundary_qualified"] else "否",
            ]
        )
    print("\n表 3-1：各策略相对 V1 的逐项改变量（候选 − V1）")
    print_table(
        [
            "策略",
            "Δ ExactMatch",
            "Δ 直拦误杀率",
            "Δ 直放漏检率",
            "Δ 累加均耗时",
            "Δ 千条成本",
            "严格优于项数",
            "5项全严",
            "不劣且>=4项严",
        ],
        rows,
        ["left", *(["right"] * 5), "right", "center", "center"],
    )
    print(
        "注：ExactMatch、误杀率、漏检率的 Δ 单位为百分点 pp；"
        "ExactMatch 正值为改善，其余四项负值为改善。"
        "“不劣且>=4项严”要求五项均不劣于 V1，且至少四项严格优于 V1。"
    )

    full = verdict["all_strict"]
    if full:
        print(
            f"\n满足全部 5 项严格优于 V1 的策略（共 {len(full)} 条）："
        )
        for item in full:
            changes = "；".join(
                format_check_change(check, baseline)
                for check in item["checks"]
            )
            print(f"  - {item['name']}")
            print(f"      相对 V1 的具体改变量：{changes}")
    else:
        print("\n满足全部 5 项严格优于 V1 的策略：无。")
        print(
            "最接近的策略（先比较严格优于项数，再比较不劣于项数）："
        )
        for item in verdict["closest"]:
            failed = [
                f"{check['label']}"
                f"（{'持平' if check['not_worse'] else '劣于 V1'}，"
                "未严格占优）"
                for check in item["checks"]
                if not check["strict"]
            ]
            print(
                f"  - {item['name']}：严格优于 {item['strict_count']}/5、"
                f"不劣于 {item['not_worse_count']}/5；差在："
                + "、".join(failed)
            )

    print("\n不劣于 V1 且至少四项严格优于 V1 的边界策略：")
    boundary = verdict["boundary"]
    if not boundary:
        print("  无。")
    for item in boundary:
        if item["all_strict"]:
            print(f"  - {item['name']}：5 项全部严格优于 V1。")
        else:
            tied = [
                check["label"]
                for check in item["checks"]
                if not check["strict"]
            ]
            print(
                f"  - {item['name']}：4 项严格优于 V1 + 1 项持平"
                f"（持平项：{'、'.join(tied)}）。"
            )


def print_pricing_footer(prices: tuple[float, float, float]) -> None:
    price_miss, price_hit, price_out = prices
    print("\n【计价公式与累加口径】")
    print(
        f"单价（CNY / 1M tokens）：未命中输入={price_miss:g}，"
        f"命中缓存输入={price_hit:g}，输出={price_out:g}"
    )
    print(
        "单条单次调用成本(CNY) = [max(0, input_tokens - cached_tokens) × "
        "price_miss + max(0, cached_tokens) × price_hit + output_tokens × "
        "price_out] / 1,000,000"
    )
    print(
        "千条综合成本(CNY / 1,000 条) = mean(每条样本最终成本) × 1,000"
    )
    print(
        "级联 T2/T3：未升级 L2 → 最终预测用 L1，耗时/费用记 L1；"
        "升级 L2 → 最终预测用 L2，耗时/费用记 L1 + L2；"
        "L3 只在已进入 L2 后按规则触发。"
    )
    print(
        "单级基准：V1/纯 L1/纯 L2/V3b 均为单模型调用，"
        "纯 L2 与 V3b 只记 L2，不叠加 L1。"
    )
    print(
        "L3 为人工复核：仅统计人审率并从机审直判池剔除，"
        "报表不估算人工耗时或人工费用。"
    )


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "L1→L2→L3 级联机审离线分析（只读 SQLite，不调用 API，不读取 .env）。"
        )
    )
    parser.add_argument(
        "--db",
        type=Path,
        default=DEFAULT_DB_PATH,
        help="SQLite 数据库路径（只读 URI 打开）",
    )
    parser.add_argument("--v1-run-id", default=DEFAULT_V1_RUN_ID)
    parser.add_argument("--l1-run-id", default=DEFAULT_L1_RUN_ID)
    parser.add_argument("--l2-run-id", default=DEFAULT_L2_RUN_ID)
    parser.add_argument(
        "--price-miss",
        type=non_negative_price,
        default=2.0,
        help="未命中缓存输入单价（CNY / 1M tokens，默认 2.0）",
    )
    parser.add_argument(
        "--price-hit",
        type=non_negative_price,
        default=0.2,
        help="命中缓存输入单价（CNY / 1M tokens，默认 0.2）",
    )
    parser.add_argument(
        "--price-out",
        type=non_negative_price,
        default=3.0,
        help="输出（含思考 Token）单价（CNY / 1M tokens，默认 3.0）",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    configure_utf8_output()
    args = parse_args(argv)
    v1_run_id = str(args.v1_run_id).strip()
    l1_run_id = str(args.l1_run_id).strip()
    l2_run_id = str(args.l2_run_id).strip()
    if not v1_run_id or not l1_run_id or not l2_run_id:
        print(
            "错误：--v1-run-id、--l1-run-id、--l2-run-id 均不能为空。",
            file=sys.stderr,
        )
        return 1
    db_path = Path(args.db)
    if not db_path.is_file():
        print(f"错误：数据库不存在：{db_path}", file=sys.stderr)
        return 1
    prices = (float(args.price_miss), float(args.price_hit), float(args.price_out))

    conn: sqlite3.Connection | None = None
    try:
        try:
            conn = connect_readonly(db_path)
            v1_rows, l1_rows, l2_rows = load_aligned_runs(
                conn, v1_run_id, l1_run_id, l2_run_id
            )
        except DataValidationError as exc:
            print(f"错误：{exc}", file=sys.stderr)
            return 1
        except sqlite3.Error as exc:
            print(f"错误：只读查询数据库失败：{exc}", file=sys.stderr)
            return 1

        print("=" * 132)
        print(
            "L1→L2→L3 级联机审离线分析"
            "（只读 SQLite；不写库、不调用 API、不读取 .env）"
        )
        print("=" * 132)
        print(
            f"数据库：{db_path}（只读 URI mode=ro；PRAGMA query_only=ON）"
        )
        print(
            f"版本 run_id：V1={v1_run_id} | L1={l1_run_id} | L2={l2_run_id}"
        )

        print_alignment(
            v1_run_id,
            l1_run_id,
            l2_run_id,
            v1_rows,
            l1_rows,
            l2_rows,
        )
        print_confidence_block(l1_rows)
        print_key_samples_block(l1_rows, l2_rows)

        specs = build_strategy_specs(v1_run_id, l1_run_id, l2_run_id)
        metrics = evaluate_all_strategies(
            specs, v1_rows, l1_rows, l2_rows, prices
        )
        print_strategy_block(metrics)
        print_superiority_block(metrics)
        print_pricing_footer(prices)
    finally:
        if conn is not None:
            conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
