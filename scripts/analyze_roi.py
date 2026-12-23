"""V1-V3 评测 ROI / 长尾 / 成本离线分析（只读 SQLite，不调用模型 API）。

用法：
    python -B scripts/analyze_roi.py [--db PATH]
                                     [--runs v1_baseline,v2_dual_skill,...]
                                     [--ablation-base v3_rag_cot]
                                     [--ablation-target RUN_ID]
                                     [--price-miss 2.0] [--price-hit 0.2]
                                     [--price-out 3.0]

安全与只读约束：
    - 数据库一律通过 ``mode=ro`` URI 打开，并设置 ``PRAGMA query_only=ON``；
    - 读取 .env 时仅解析 BASE_URL 与 MODEL_NAME，且 BASE_URL 只保留
      ``urllib.parse.urlparse(base_url).netloc``；不保存、不传播、不输出密钥字段。
"""

from __future__ import annotations

import argparse
import math
import sqlite3
import statistics
import sys
import unicodedata
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any
from urllib.parse import urlparse


PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DB_PATH = PROJECT_ROOT / "data" / "governance.db"
DEFAULT_ENV_PATH = PROJECT_ROOT / ".env"
DEFAULT_RUNS = "v1_baseline,v2_dual_skill,v2_1_single_cot,v3_rag_cot"
DEFAULT_ABLATION_BASE = "v3_rag_cot"
LONGTAIL_RUN_ID = "v3_rag_cot"
TOP_TRIM = 3
TOP_N = 5
PRICE_UNIT = "CNY / 1M tokens"
TOKEN_BILL_SCALE = 1_000 / 1_000_000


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


def parse_run_ids(raw: str) -> list[str]:
    ordered: list[str] = []
    seen: set[str] = set()
    for part in raw.split(","):
        run_id = part.strip()
        if run_id and run_id not in seen:
            seen.add(run_id)
            ordered.append(run_id)
    if not ordered:
        raise ValueError("--runs 至少需要一个非空 run_id")
    return ordered


def display_width(text: str) -> int:
    return sum(
        2 if unicodedata.east_asian_width(char) in ("W", "F") else 1
        for char in text
    )


def pad_display(text: str, width: int, align: str) -> str:
    padding = " " * max(0, width - display_width(text))
    return padding + text if align == "r" else text + padding


def format_table(
    headers: Sequence[str],
    rows: Sequence[Sequence[str]],
    aligns: str | None = None,
) -> str:
    """Render a CJK-width-aware plain-text table without third-party deps."""
    header_cells = [str(item) for item in headers]
    body = [[str(cell) for cell in row] for row in rows]
    if aligns is None:
        align_list = ["l"] * len(header_cells)
    else:
        align_list = list(aligns)
    widths = [display_width(item) for item in header_cells]
    for row in body:
        for index, cell in enumerate(row):
            widths[index] = max(widths[index], display_width(cell))

    def render(cells: Sequence[str]) -> str:
        return " | ".join(
            pad_display(cell, widths[index], align_list[index])
            for index, cell in enumerate(cells)
        )

    lines = [render(header_cells), "-+-".join("-" * width for width in widths)]
    lines.extend(render(row) for row in body)
    return "\n".join(lines)


def read_env_endpoint(env_path: Path) -> tuple[str | None, str | None]:
    """Extract only BASE_URL.netloc and MODEL_NAME from .env.

    Lines whose key is neither BASE_URL nor MODEL_NAME are skipped before their
    value is split out, so the secret field is never extracted or returned.
    """
    host: str | None = None
    model_name: str | None = None
    if not env_path.is_file():
        return None, None
    with env_path.open("r", encoding="utf-8") as handle:
        for raw_line in handle:
            line = raw_line.strip().lstrip("\ufeff")
            if not line or line.startswith("#"):
                continue
            if line.startswith("export "):
                line = line[len("export ") :].lstrip()
            equals_index = line.find("=")
            if equals_index < 0:
                continue
            key = line[:equals_index].strip()
            if key not in ("BASE_URL", "MODEL_NAME"):
                continue
            value = line[equals_index + 1 :].strip()
            if (
                len(value) >= 2
                and value[0] == value[-1]
                and value[0] in ("'", '"')
            ):
                value = value[1:-1]
            if key == "BASE_URL":
                host = urlparse(value).netloc or None
            else:
                model_name = value or None
    return host, model_name


def connect_readonly(db_path: Path) -> sqlite3.Connection:
    db_uri = f"{db_path.resolve().as_uri()}?mode=ro"
    conn = sqlite3.connect(db_uri, uri=True)
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA query_only = ON")
        conn.execute("PRAGMA busy_timeout = 5000")
    except sqlite3.Error:
        conn.close()
        raise
    return conn


def load_eval_run_rows(
    conn: sqlite3.Connection, run_id: str
) -> list[dict[str, Any]]:
    """Read one run joined with dataset ground truth and sample_group."""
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
    query = f"""
        SELECT
            e.video_id,
            v.sample_group,
            v.gt_clickbait,
            v.gt_ai_slop,
            e.pred_clickbait,
            e.pred_ai_slop,
            e.is_correct,
            e.action,
            e.confidence,
            e.latency_ms,
            e.input_tokens,
            {cached_expr} AS cached_tokens,
            e.output_tokens,
            {reasoning_expr} AS reasoning_tokens
        FROM eval_runs AS e
        JOIN videos_dataset AS v ON v.video_id = e.video_id
        WHERE e.run_id = ?
        ORDER BY e.video_id ASC
    """
    return [dict(row) for row in conn.execute(query, (run_id,)).fetchall()]


def metric_values(
    rows: Sequence[Mapping[str, Any]], field: str
) -> list[float]:
    values: list[float] = []
    for row in rows:
        raw_value = row.get(field)
        if raw_value is not None:
            values.append(float(raw_value))
    return values


def percentile_nearest_rank(
    values: Sequence[float], percentile: float
) -> float | None:
    """Nearest-rank percentile, identical to calc_metrics.percentile_nearest_rank."""
    if not values:
        return None
    ordered = sorted(float(value) for value in values)
    rank = max(1, math.ceil((percentile * len(ordered)) / 100.0))
    return ordered[min(rank, len(ordered)) - 1]


def summarize_distribution(values: Sequence[float]) -> dict[str, Any]:
    ordered = sorted(float(value) for value in values)
    n = len(ordered)
    if n == 0:
        return {
            "n": 0,
            "p50": None,
            "p90": None,
            "p95": None,
            "max": None,
            "mean": None,
            "trimmed_mean": None,
            "uplift": None,
            "uplift_pct": None,
            "top_count": 0,
            "top_sum": 0.0,
        }
    full_mean = sum(ordered) / n
    top_count = min(TOP_TRIM, n)
    top_sum = sum(ordered[n - top_count :])
    if n > TOP_TRIM:
        trimmed_values = ordered[: n - TOP_TRIM]
        trimmed_mean: float | None = sum(trimmed_values) / len(trimmed_values)
        uplift: float | None = full_mean - trimmed_mean
        uplift_pct: float | None = (
            uplift / trimmed_mean * 100.0 if trimmed_mean != 0 else None
        )
    else:
        trimmed_mean = None
        uplift = None
        uplift_pct = None
    return {
        "n": n,
        "p50": float(statistics.median(ordered)),
        "p90": percentile_nearest_rank(ordered, 90),
        "p95": percentile_nearest_rank(ordered, 95),
        "max": ordered[-1],
        "mean": full_mean,
        "trimmed_mean": trimmed_mean,
        "uplift": uplift,
        "uplift_pct": uplift_pct,
        "top_count": top_count,
        "top_sum": top_sum,
    }


def format_number(value: float | int | None, decimals: int = 2) -> str:
    if value is None:
        return "N/A"
    return f"{value:,.{decimals}f}"


def format_price(value: float) -> str:
    return f"{value:.6f}".rstrip("0").rstrip(".") or "0"


def sort_rows_desc(
    rows: Sequence[Mapping[str, Any]], field: str
) -> list[Mapping[str, Any]]:
    def sort_key(row: Mapping[str, Any]) -> tuple[float, str]:
        raw_value = row.get(field)
        numeric = float(raw_value) if raw_value is not None else float("-inf")
        return (-numeric, str(row.get("video_id", "")))

    return sorted(rows, key=sort_key)


def summarize_cost(
    rows: Sequence[Mapping[str, Any]],
    price_miss: float,
    price_hit: float,
    price_out: float,
) -> dict[str, Any]:
    n = len(rows)
    if n == 0:
        return {
            "n": 0,
            "avg_input": None,
            "avg_cached": None,
            "avg_output": None,
            "avg_reasoning": None,
            "avg_uncached": None,
            "fee_miss": None,
            "fee_hit": None,
            "fee_out": None,
            "cost_per_1000": None,
        }
    total_input = 0
    total_cached = 0
    total_output = 0
    total_reasoning = 0
    total_uncached = 0
    for row in rows:
        input_tokens = int(row.get("input_tokens") or 0)
        cached_tokens = int(row.get("cached_tokens") or 0)
        output_tokens = int(row.get("output_tokens") or 0)
        reasoning_tokens = int(row.get("reasoning_tokens") or 0)
        total_input += input_tokens
        total_cached += max(0, cached_tokens)
        total_output += output_tokens
        total_reasoning += reasoning_tokens
        total_uncached += max(0, input_tokens - cached_tokens)

    avg_input = total_input / n
    avg_cached = total_cached / n
    avg_output = total_output / n
    avg_reasoning = total_reasoning / n
    avg_uncached = total_uncached / n
    fee_miss = avg_uncached * TOKEN_BILL_SCALE * price_miss
    fee_hit = avg_cached * TOKEN_BILL_SCALE * price_hit
    fee_out = avg_output * TOKEN_BILL_SCALE * price_out
    return {
        "n": n,
        "avg_input": avg_input,
        "avg_cached": avg_cached,
        "avg_output": avg_output,
        "avg_reasoning": avg_reasoning,
        "avg_uncached": avg_uncached,
        "fee_miss": fee_miss,
        "fee_hit": fee_hit,
        "fee_out": fee_out,
        "cost_per_1000": fee_miss + fee_hit + fee_out,
    }


def format_vs_baseline(current: float | None, baseline: float | None) -> str:
    if current is None or baseline is None or baseline == 0:
        return "N/A"
    ratio = current / baseline
    percentage = (ratio - 1.0) * 100.0
    return f"{ratio:.3f}x（{percentage:+.2f}%）"


def print_distribution_block(
    run_ids: Sequence[str],
    rows_by_run: Mapping[str, Sequence[Mapping[str, Any]]],
) -> None:
    print("\n【区块 1】版本分位数与去极值长尾拆解")
    headers = [
        "版本(run_id)",
        "N",
        "P50(中位数)",
        "P90",
        "P95",
        "Max",
        "算术均值",
        "去Top-3截尾均值",
        "Top-3拉高均值(+Δ / +%)",
    ]
    for index, field in enumerate(("latency_ms", "reasoning_tokens"), start=1):
        print(f"\n表 1-{index}：{field}")
        table_rows: list[list[str]] = []
        for run_id in run_ids:
            summary = summarize_distribution(
                metric_values(rows_by_run[run_id], field)
            )
            uplift_text = "N/A"
            if summary["uplift"] is not None:
                uplift_pct_text = (
                    f"{summary['uplift_pct']:+.2f}%"
                    if summary["uplift_pct"] is not None
                    else "N/A"
                )
                uplift_text = (
                    f"{summary['uplift']:+,.2f} / {uplift_pct_text}"
                )
            table_rows.append(
                [
                    run_id,
                    str(summary["n"]),
                    format_number(summary["p50"]),
                    format_number(summary["p90"]),
                    format_number(summary["p95"]),
                    format_number(summary["max"]),
                    format_number(summary["mean"]),
                    format_number(summary["trimmed_mean"]),
                    uplift_text,
                ]
            )
        print(format_table(headers, table_rows, "lrrrrrrrr"))
    print(
        "\n表注：P50 = 标准中位数（偶数样本取中间两值均值）；"
        "P90/P95 = 最近秩（rank = ceil(p/100 × N)，"
        "与 scripts/calc_metrics.py 的 percentile_nearest_rank 口径一致）；"
        "Max = 最大值。"
    )
    print(
        "去Top-3截尾均值 = 剔除该指标最大的 3 条样本后的算术均值；"
        "Top-3拉高均值列 = +Δ / +%，其中 Δ = 全量算术均值 − 去Top-3截尾均值，"
        "+% = Δ / 去Top-3截尾均值 × 100%。"
    )


def print_longtail_block(
    run_id: str, rows: Sequence[Mapping[str, Any]]
) -> None:
    print(f"\n【区块 2】{run_id} 长尾 Top-5 样本明细")
    if not rows:
        print(f"数据库中未找到 {run_id} 的评测记录，跳过本区块。")
        return

    latency_sorted = sort_rows_desc(rows, "latency_ms")
    reasoning_sorted = sort_rows_desc(rows, "reasoning_tokens")
    latency_rank = {
        str(row["video_id"]): index
        for index, row in enumerate(latency_sorted, start=1)
    }
    reasoning_rank = {
        str(row["video_id"]): index
        for index, row in enumerate(reasoning_sorted, start=1)
    }
    headers = [
        "排名",
        "video_id",
        "sample_group",
        "latency_ms",
        "reasoning_tokens",
        "is_correct",
        "action",
        "confidence",
        "另榜 Top-5 名次",
    ]

    def build_rows(
        top_rows: Sequence[Mapping[str, Any]],
        other_rank: Mapping[str, int],
        other_label: str,
    ) -> list[list[str]]:
        built: list[list[str]] = []
        for index, row in enumerate(top_rows, start=1):
            video_id = str(row["video_id"])
            other_position = other_rank.get(video_id)
            other_text = (
                f"{other_label}第 {other_position} 名"
                if other_position is not None and other_position <= TOP_N
                else "-"
            )
            confidence = row.get("confidence")
            confidence_text = (
                "N/A" if confidence is None else f"{float(confidence):.2f}"
            )
            built.append(
                [
                    str(index),
                    video_id,
                    str(row.get("sample_group") or "N/A"),
                    format_number(row.get("latency_ms"), 0),
                    format_number(row.get("reasoning_tokens"), 0),
                    str(int(row.get("is_correct") or 0)),
                    str(row.get("action") or "N/A"),
                    confidence_text,
                    other_text,
                ]
            )
        return built

    print("\n表 2-1：按 latency_ms 降序 Top-5")
    print(
        format_table(
            headers,
            build_rows(latency_sorted[:TOP_N], reasoning_rank, "思考量"),
            "rllrrrlrl",
        )
    )
    print("\n表 2-2：按 reasoning_tokens 降序 Top-5")
    print(
        format_table(
            headers,
            build_rows(reasoning_sorted[:TOP_N], latency_rank, "耗时"),
            "rllrrrlrl",
        )
    )

    top_latency_ids = {str(row["video_id"]) for row in latency_sorted[:TOP_N]}
    top_reasoning_ids = {
        str(row["video_id"]) for row in reasoning_sorted[:TOP_N]
    }
    overlap_ids = [
        str(row["video_id"])
        for row in latency_sorted[:TOP_N]
        if str(row["video_id"]) in top_reasoning_ids
    ]
    if overlap_ids:
        details = "；".join(
            f"{video_id}（耗时第 {latency_rank[video_id]}、"
            f"思考量第 {reasoning_rank[video_id]}）"
            for video_id in overlap_ids
        )
        print(
            f"\n两榜 Top-5 重合样本（{len(overlap_ids)} 条）：{details}"
        )
    else:
        print("\n两榜 Top-5 无重合样本。")

    print("\n量化结论（Top-3 按各指标独立降序取前 3 条）：")
    for field, unit, total_label in (
        ("latency_ms", "ms", "总耗时"),
        ("reasoning_tokens", "Token", "总思考量"),
    ):
        values = metric_values(rows, field)
        summary = summarize_distribution(values)
        sorted_rows = sort_rows_desc(rows, field)
        top_ids = ", ".join(
            str(row["video_id"]) for row in sorted_rows[:TOP_TRIM]
        )
        total = sum(values)
        share_text = (
            f"{summary['top_sum'] / total * 100.0:.2f}%"
            if total != 0
            else "N/A"
        )
        line = (
            f"- {field}：Top-3 极值（{top_ids}）合计 "
            f"{summary['top_sum']:,.2f} {unit}，占全量{total_label} "
            f"{total:,.2f} {unit} 的 {share_text}；"
        )
        if (
            summary["trimmed_mean"] is not None
            and summary["uplift"] is not None
        ):
            line += (
                f"剔除 Top-3 后均值由 {summary['mean']:,.2f} {unit} 降至 "
                f"{summary['trimmed_mean']:,.2f} {unit}，"
                f"下降 {summary['uplift']:,.2f} {unit}。"
            )
        else:
            line += "样本不足 4 条，无法计算去 Top-3 均值。"
        print(line)


def print_cost_block(
    run_ids: Sequence[str],
    rows_by_run: Mapping[str, Sequence[Mapping[str, Any]]],
    host: str | None,
    model_name: str | None,
    prices: tuple[float, float, float],
    baseline_rows: Sequence[Mapping[str, Any]] | None,
) -> None:
    price_miss, price_hit, price_out = prices
    print("\n【区块 3】千条视频机审成本账本（CNY / 1,000 条）")
    print(
        f"模型平台域名（BASE_URL.netloc）：{host or 'N/A'} | "
        f"模型名（MODEL_NAME）：{model_name or 'N/A'}"
    )
    print(
        "（.env 仅提取 BASE_URL 域名与 MODEL_NAME；"
        "不读取、不输出任何密钥字段）"
    )
    baseline_cost: float | None = None
    if baseline_rows:
        baseline_cost = summarize_cost(
            baseline_rows, price_miss, price_hit, price_out
        )["cost_per_1000"]
    if baseline_cost is None:
        print("V1 基准（v1_baseline）：库中无记录，相对变化显示为 N/A。")
    else:
        print(
            f"V1 基准（v1_baseline）千条总费用：{baseline_cost:,.4f} CNY。"
        )

    headers = [
        "版本(run_id)",
        "N",
        "均未命中输入Token",
        "均命中缓存输入Token",
        "均输出Token(含思考)",
        "输入未命中费用",
        "输入命中费用",
        "输出费用",
        "千条总费用(CNY)",
        "相对V1（倍数 / 百分比）",
    ]
    table_rows: list[list[str]] = []
    for run_id in run_ids:
        summary = summarize_cost(
            rows_by_run[run_id], price_miss, price_hit, price_out
        )
        relative_text = format_vs_baseline(
            summary["cost_per_1000"], baseline_cost
        )
        if run_id == "v1_baseline" and relative_text != "N/A":
            relative_text += "（基准）"
        table_rows.append(
            [
                run_id,
                str(summary["n"]),
                format_number(summary["avg_uncached"]),
                format_number(summary["avg_cached"]),
                format_number(summary["avg_output"]),
                format_number(summary["fee_miss"], 4),
                format_number(summary["fee_hit"], 4),
                format_number(summary["fee_out"], 4),
                format_number(summary["cost_per_1000"], 4),
                relative_text,
            ]
        )
    print(format_table(headers, table_rows, "lrrrrrrrrl"))
    print(
        "注：Token 为单条均值；费用单位均为 CNY / 1,000 条；"
        "相对 V1 为千条总费用比值（倍数）与百分比变化。"
    )


def is_correct(row: Mapping[str, Any]) -> bool:
    return int(row.get("is_correct") or 0) == 1


def is_double_zero(row: Mapping[str, Any]) -> bool:
    return (
        row.get("gt_clickbait") == 0 and row.get("gt_ai_slop") == 0
    )


def compute_pool_metrics(
    rows: Sequence[Mapping[str, Any]],
    prices: tuple[float, float, float],
) -> dict[str, Any]:
    price_miss, price_hit, price_out = prices
    n = len(rows)
    cost_summary = summarize_cost(
        rows, price_miss, price_hit, price_out
    )
    latency_values = metric_values(rows, "latency_ms")
    double_zero_rows = [row for row in rows if is_double_zero(row)]
    violation_rows = [row for row in rows if not is_double_zero(row)]
    exact_count = sum(1 for row in rows if is_correct(row))
    double_zero_block = sum(
        1 for row in double_zero_rows if row.get("action") == "block"
    )
    violation_miss = sum(
        1 for row in violation_rows if row.get("action") == "pass"
    )
    return {
        "n": n,
        "exact": exact_count,
        "double_zero_n": len(double_zero_rows),
        "double_zero_block": double_zero_block,
        "violation_n": len(violation_rows),
        "violation_miss": violation_miss,
        "latency_avg": (
            sum(latency_values) / len(latency_values)
            if latency_values
            else None
        ),
        "latency_p50": (
            float(statistics.median(latency_values))
            if latency_values
            else None
        ),
        "latency_p95": percentile_nearest_rank(latency_values, 95),
        "avg_input": cost_summary["avg_input"],
        "avg_cached": cost_summary["avg_cached"],
        "avg_output": cost_summary["avg_output"],
        "avg_reasoning": cost_summary["avg_reasoning"],
        "cost_per_1000": cost_summary["cost_per_1000"],
    }


def format_count_rate(count: int, denominator: int) -> str:
    if denominator == 0:
        return f"{count}/{denominator}（占比 N/A）"
    return f"{count}/{denominator}（{count / denominator:.2%}）"


def format_count_rate_delta(
    base_count: int,
    base_denominator: int,
    target_count: int,
    target_denominator: int,
) -> str:
    if base_denominator == 0 or target_denominator == 0:
        return "N/A"
    count_delta = target_count - base_count
    percentage_point_delta = (
        target_count / target_denominator
        - base_count / base_denominator
    ) * 100.0
    return f"{count_delta:+d} 条 / {percentage_point_delta:+.2f}pp"


def format_numeric_delta(
    base_value: float | None,
    target_value: float | None,
    decimals: int = 2,
    unit: str = "",
) -> str:
    if base_value is None or target_value is None:
        return "N/A"
    delta = target_value - base_value
    if base_value != 0:
        percentage_text = f"{delta / base_value * 100.0:+.2f}%"
    else:
        percentage_text = "N/A"
    return f"{delta:+,.{decimals}f}{unit}（{percentage_text}）"


def print_ablation_block(
    base_run: str,
    target_run: str,
    base_rows: Sequence[Mapping[str, Any]],
    target_rows: Sequence[Mapping[str, Any]],
    prices: tuple[float, float, float],
) -> bool:
    base_by_id = {str(row["video_id"]): row for row in base_rows}
    target_by_id = {str(row["video_id"]): row for row in target_rows}
    common_ids = sorted(set(base_by_id) & set(target_by_id))
    print(
        f"\n【区块 4】同池关思考 ROI 消融对比"
        f"（Base: {base_run} vs Target: {target_run}）"
    )
    print(
        f"按 video_id 交集对齐：Base {len(base_rows)} 条、"
        f"Target {len(target_rows)} 条，同池 N={len(common_ids)} 条。"
    )
    if not common_ids:
        print(
            "错误：Base 与 Target 的 video_id 交集为空，无法输出同池对比。",
            file=sys.stderr,
        )
        return False

    base_aligned = [base_by_id[video_id] for video_id in common_ids]
    target_aligned = [target_by_id[video_id] for video_id in common_ids]
    base_metrics = compute_pool_metrics(base_aligned, prices)
    target_metrics = compute_pool_metrics(target_aligned, prices)

    def numeric_delta(
        key: str, decimals: int = 2, unit: str = ""
    ) -> str:
        return format_numeric_delta(
            base_metrics[key], target_metrics[key], decimals, unit
        )

    table_rows = [
        [
            "样本数 N",
            str(base_metrics["n"]),
            str(target_metrics["n"]),
            "—",
        ],
        [
            "Exact Match（条数 / 占比）",
            format_count_rate(base_metrics["exact"], base_metrics["n"]),
            format_count_rate(target_metrics["exact"], target_metrics["n"]),
            format_count_rate_delta(
                base_metrics["exact"],
                base_metrics["n"],
                target_metrics["exact"],
                target_metrics["n"],
            ),
        ],
        [
            "双 0 误杀（条数 / 同池双 0 占比）",
            format_count_rate(
                base_metrics["double_zero_block"],
                base_metrics["double_zero_n"],
            ),
            format_count_rate(
                target_metrics["double_zero_block"],
                target_metrics["double_zero_n"],
            ),
            format_count_rate_delta(
                base_metrics["double_zero_block"],
                base_metrics["double_zero_n"],
                target_metrics["double_zero_block"],
                target_metrics["double_zero_n"],
            ),
        ],
        [
            "违规漏放（条数 / 同池违规占比）",
            format_count_rate(
                base_metrics["violation_miss"],
                base_metrics["violation_n"],
            ),
            format_count_rate(
                target_metrics["violation_miss"],
                target_metrics["violation_n"],
            ),
            format_count_rate_delta(
                base_metrics["violation_miss"],
                base_metrics["violation_n"],
                target_metrics["violation_miss"],
                target_metrics["violation_n"],
            ),
        ],
        [
            "平均耗时（ms）",
            format_number(base_metrics["latency_avg"]),
            format_number(target_metrics["latency_avg"]),
            numeric_delta("latency_avg"),
        ],
        [
            "P50 耗时（ms）",
            format_number(base_metrics["latency_p50"]),
            format_number(target_metrics["latency_p50"]),
            numeric_delta("latency_p50"),
        ],
        [
            "P95 耗时（ms，最近秩）",
            format_number(base_metrics["latency_p95"]),
            format_number(target_metrics["latency_p95"]),
            numeric_delta("latency_p95"),
        ],
        [
            "单条平均 input_tokens",
            format_number(base_metrics["avg_input"]),
            format_number(target_metrics["avg_input"]),
            numeric_delta("avg_input"),
        ],
        [
            "单条平均 cached_tokens",
            format_number(base_metrics["avg_cached"]),
            format_number(target_metrics["avg_cached"]),
            numeric_delta("avg_cached"),
        ],
        [
            "单条平均 output_tokens",
            format_number(base_metrics["avg_output"]),
            format_number(target_metrics["avg_output"]),
            numeric_delta("avg_output"),
        ],
        [
            "单条平均 reasoning_tokens",
            format_number(base_metrics["avg_reasoning"]),
            format_number(target_metrics["avg_reasoning"]),
            numeric_delta("avg_reasoning"),
        ],
        [
            "千条视频折算成本（CNY / 1,000 条）",
            format_number(base_metrics["cost_per_1000"], 4),
            format_number(target_metrics["cost_per_1000"], 4),
            numeric_delta("cost_per_1000", 4, " CNY"),
        ],
    ]
    print(
        format_table(
            [
                "指标",
                f"Base（{base_run}）",
                f"Target（{target_run}）",
                "Delta（Target − Base）",
            ],
            table_rows,
            "llll",
        )
    )

    changed: list[tuple[str, Mapping[str, Any], Mapping[str, Any]]] = []
    for video_id in common_ids:
        base_row = base_by_id[video_id]
        target_row = target_by_id[video_id]
        if is_correct(base_row) != is_correct(target_row):
            changed.append((video_id, base_row, target_row))
    corrected = sum(
        1 for _, _, target_row in changed if is_correct(target_row)
    )
    regressed = sum(
        1 for _, base_row, _ in changed if is_correct(base_row)
    )
    print(
        f"\n同池 {len(common_ids)} 条样本中正误变化：合计 {len(changed)} 条"
        f"（翻对 {corrected} 条、翻错 {regressed} 条）。"
    )
    if not changed:
        print("无正误变化样本。")
        return True

    def flag_cell(row: Mapping[str, Any]) -> str:
        return (
            f"{int(is_correct(row))} / {row.get('action') or 'N/A'} / "
            f"({row.get('pred_clickbait')},{row.get('pred_ai_slop')})"
        )

    changed_rows: list[list[str]] = []
    for video_id, base_row, target_row in changed:
        direction = "翻对" if is_correct(target_row) else "翻错"
        changed_rows.append(
            [
                video_id,
                str(base_row.get("sample_group") or "N/A"),
                direction,
                f"({base_row.get('gt_clickbait')},"
                f"{base_row.get('gt_ai_slop')})",
                flag_cell(base_row),
                flag_cell(target_row),
                format_number(base_row.get("latency_ms"), 0),
                format_number(target_row.get("latency_ms"), 0),
                format_number(base_row.get("reasoning_tokens"), 0),
                format_number(target_row.get("reasoning_tokens"), 0),
            ]
        )
    print("正误变化样本明细（is_correct / action / pred）：")
    print(
        format_table(
            [
                "video_id",
                "sample_group",
                "方向",
                "GT(clickbait,ai_slop)",
                "Base is_correct / action / pred",
                "Target is_correct / action / pred",
                "Base latency_ms",
                "Target latency_ms",
                "Base reasoning_tokens",
                "Target reasoning_tokens",
            ],
            changed_rows,
            "llllllrrrr",
        )
    )
    return True


def print_pricing_footer(
    price_miss: float, price_hit: float, price_out: float
) -> None:
    print("\n【计价假设与口径（报表底部）】")
    print(f"当前采用的三档假设单价（{PRICE_UNIT}）：")
    print(
        f"  - 输入未命中缓存：{format_price(price_miss)} 元 / 1M tokens"
        "（--price-miss，默认 2.0）"
    )
    print(
        f"  - 输入命中缓存：{format_price(price_hit)} 元 / 1M tokens"
        "（--price-hit，默认 0.2）"
    )
    print(
        f"  - 输出（含思考 Token）：{format_price(price_out)} 元 / 1M tokens"
        "（--price-out，默认 3.0）"
    )
    print(
        "命令行微调：使用 --price-miss / --price-hit / --price-out 调整，"
        "单位均为 CNY / 1M tokens。"
    )
    print(
        "口径：未命中输入 Token = mean(max(0, input_tokens - cached_tokens))；"
    )
    print(
        "      命中缓存输入 Token = mean(max(0, cached_tokens))；"
        "输出 Token = mean(output_tokens)（已含 reasoning_tokens，不重复计费）。"
    )
    print(
        "      单项费用（CNY / 1,000 条）= 单条均值 Token × 1,000 / 1,000,000"
        " × 对应单价；千条总费用为三项之和。"
    )
    print(
        "      区块 4 同池消融使用相同的三档单价与相同公式，"
        "仅对 video_id 交集重新计算。"
    )


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="V1-V3 评测 ROI 与长尾离线分析（只读 SQLite，不调用 API）。"
    )
    parser.add_argument(
        "--db", type=Path, default=DEFAULT_DB_PATH, help="SQLite 数据库路径"
    )
    parser.add_argument(
        "--runs",
        default=DEFAULT_RUNS,
        help="逗号分隔的 run_id 列表（按给定顺序输出）",
    )
    parser.add_argument(
        "--ablation-base",
        default=DEFAULT_ABLATION_BASE,
        help="同池消融对比的基线 run_id",
    )
    parser.add_argument(
        "--ablation-target",
        default=None,
        help="可选：同池消融对比的目标 run_id；存在时额外输出区块 4",
    )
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
    try:
        run_ids = parse_run_ids(args.runs)
    except ValueError as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 1
    ablation_base = args.ablation_base.strip()
    if not ablation_base:
        print("错误：--ablation-base 不能为空。", file=sys.stderr)
        return 1
    ablation_target: str | None = None
    if args.ablation_target is not None:
        ablation_target = args.ablation_target.strip()
        if not ablation_target:
            print("错误：--ablation-target 若提供则不能为空。", file=sys.stderr)
            return 1
    db_path: Path = args.db
    if not db_path.is_file():
        print(f"错误：数据库不存在：{db_path}", file=sys.stderr)
        return 1
    prices = (args.price_miss, args.price_hit, args.price_out)

    rows_by_run: dict[str, list[dict[str, Any]]] = {}
    baseline_rows: list[dict[str, Any]] | None = None
    longtail_rows: list[dict[str, Any]] | None = None
    ablation_base_rows: list[dict[str, Any]] | None = None
    ablation_target_rows: list[dict[str, Any]] | None = None
    conn: sqlite3.Connection | None = None
    try:
        conn = connect_readonly(db_path)
        missing_runs: list[str] = []
        for run_id in run_ids:
            rows = load_eval_run_rows(conn, run_id)
            if rows:
                rows_by_run[run_id] = rows
            else:
                missing_runs.append(run_id)
        if missing_runs:
            print(
                "错误：以下 run_id 在 eval_runs 中无评测记录："
                + ", ".join(missing_runs),
                file=sys.stderr,
            )
            return 1

        baseline_rows = rows_by_run.get("v1_baseline")
        if baseline_rows is None:
            baseline_rows = load_eval_run_rows(conn, "v1_baseline") or None
        longtail_rows = rows_by_run.get(LONGTAIL_RUN_ID)
        if longtail_rows is None:
            longtail_rows = load_eval_run_rows(conn, LONGTAIL_RUN_ID) or None
        if ablation_target is not None:
            ablation_target_rows = rows_by_run.get(ablation_target)
            if ablation_target_rows is None:
                ablation_target_rows = (
                    load_eval_run_rows(conn, ablation_target) or None
                )
            if ablation_target_rows is not None:
                ablation_base_rows = rows_by_run.get(ablation_base)
                if ablation_base_rows is None:
                    ablation_base_rows = (
                        load_eval_run_rows(conn, ablation_base) or None
                    )
    except sqlite3.Error as exc:
        print(f"错误：只读查询数据库失败：{exc}", file=sys.stderr)
        return 1
    finally:
        if conn is not None:
            conn.close()

    host: str | None = None
    model_name: str | None = None
    try:
        host, model_name = read_env_endpoint(DEFAULT_ENV_PATH)
    except (OSError, UnicodeError) as exc:
        print(
            "提示：无法读取 .env 中的平台/模型标注"
            f"（{type(exc).__name__}），仅影响展示。",
            file=sys.stderr,
        )

    print("=" * 100)
    print(
        "视频机审评测 ROI / 长尾 / 成本离线分析"
        "（只读 SQLite；不调用模型 API、不写库）"
    )
    print("=" * 100)
    print(f"数据库：{db_path}")
    print("版本（按 --runs 顺序）：" + ", ".join(run_ids))
    print_distribution_block(run_ids, rows_by_run)
    print_longtail_block(LONGTAIL_RUN_ID, longtail_rows or [])
    print_cost_block(
        run_ids, rows_by_run, host, model_name, prices, baseline_rows
    )

    status = 0
    if ablation_target is not None:
        if ablation_target_rows is None:
            print("\n【区块 4】同池关思考 ROI 消融对比")
            print(
                f"数据库中不存在 ablation_target={ablation_target!r} 的"
                "评测记录，跳过本区块。"
            )
        elif ablation_base_rows is None:
            print(
                f"\n错误：数据库中不存在 ablation_base={ablation_base!r} 的"
                "评测记录，无法输出同池消融对比。",
                file=sys.stderr,
            )
            status = 1
        elif not print_ablation_block(
            ablation_base,
            ablation_target,
            ablation_base_rows,
            ablation_target_rows,
            prices,
        ):
            status = 1
    print_pricing_footer(*prices)
    return status


if __name__ == "__main__":
    raise SystemExit(main())
