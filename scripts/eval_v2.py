"""V2：双阶段串行解耦评测（多模态事实提取 → 纯文本双轨裁决）。

用法：
    python -B scripts/eval_v2.py [--run-id v2_dual_skill]
                                 [--video-ids VID_001,VID_020] [--limit N]
                                 [--force] [--db PATH]
                                 [--extractor-skill PATH] [--judge-skill PATH]
"""

from __future__ import annotations

import argparse
import base64
import json
import math
import os
import re
import sqlite3
import sys
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from openai import OpenAI


PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DB_PATH = PROJECT_ROOT / "data" / "governance.db"
DEFAULT_EXTRACTOR_SKILL_PATH = PROJECT_ROOT / "skills" / "fact_extractor.md"
DEFAULT_JUDGE_SKILL_PATH = PROJECT_ROOT / "skills" / "governance_judge.md"
ENV_PATH = PROJECT_ROOT / ".env"

NO_ASR_EXTRACTOR_PLACEHOLDER = "[无口播音频，请仅依据标题与6张关键帧判定]"
NO_ASR_JUDGE_PLACEHOLDER = "[无口播音频，请仅依据标题与多模态客观事实判定]"
IMAGE_ORDER_NOTE = (
    "以下 6 张图片按时间顺序排列：第1张为封面，第2至第6张为按时间抽取的关键帧。"
)

MAX_ATTEMPTS = 3
RETRY_DELAY_SECONDS = 2
CODE_FENCE_PATTERN = re.compile(
    r"```(?:json)?\s*(.*?)\s*```", re.DOTALL | re.IGNORECASE
)
PROMISE_REQUIRED_FIELDS = ("claim", "claim_type", "evidence_status")
RESERVED_STORAGE_FIELDS = frozenset({"_step_stats", "_judge_reasons"})

UPSERT_EVAL_SQL = """
INSERT INTO eval_runs (
    run_id, version, video_id, model_name,
    pred_clickbait, pred_ai_slop, confidence, action,
    extracted_facts, rag_cases_used, evidence_quote,
    is_correct, badcase_type, input_tokens, output_tokens,
    cached_tokens, reasoning_tokens, latency_ms
) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
ON CONFLICT(run_id, video_id) DO UPDATE SET
    version = excluded.version,
    model_name = excluded.model_name,
    pred_clickbait = excluded.pred_clickbait,
    pred_ai_slop = excluded.pred_ai_slop,
    confidence = excluded.confidence,
    action = excluded.action,
    extracted_facts = excluded.extracted_facts,
    rag_cases_used = excluded.rag_cases_used,
    evidence_quote = excluded.evidence_quote,
    is_correct = excluded.is_correct,
    badcase_type = excluded.badcase_type,
    input_tokens = excluded.input_tokens,
    output_tokens = excluded.output_tokens,
    cached_tokens = excluded.cached_tokens,
    reasoning_tokens = excluded.reasoning_tokens,
    latency_ms = excluded.latency_ms,
    created_at = CURRENT_TIMESTAMP
"""

EVAL_RUNS_OPTIONAL_COLUMNS = (
    ("cached_tokens", "INTEGER DEFAULT 0"),
    ("reasoning_tokens", "INTEGER DEFAULT 0"),
)


def configure_utf8_output() -> None:
    """Make Windows console streams safe for Chinese output."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except (AttributeError, OSError, ValueError):
            pass


def ensure_eval_runs_columns(conn: sqlite3.Connection) -> None:
    """Idempotently add token-detail columns without touching existing rows."""
    columns = {
        str(row[1]) for row in conn.execute("PRAGMA table_info(eval_runs)")
    }
    if not columns:
        raise sqlite3.OperationalError("eval_runs 表不存在")

    try:
        for column_name, column_definition in EVAL_RUNS_OPTIONAL_COLUMNS:
            if column_name not in columns:
                conn.execute(
                    f"ALTER TABLE eval_runs ADD COLUMN "
                    f"{column_name} {column_definition}"
                )
                columns.add(column_name)
        conn.commit()
    except sqlite3.Error:
        conn.rollback()
        raise


def strip_markdown_code_block(text: str) -> str:
    """Strip one surrounding ```json / ``` fence, leaving plain JSON untouched."""
    stripped = text.strip()
    match = CODE_FENCE_PATTERN.fullmatch(stripped)
    return match.group(1).strip() if match else stripped


def parse_fact_extraction(raw_content: Any) -> dict[str, Any]:
    """Parse Step 1 JSON and validate core structure, not prose lengths."""
    if not isinstance(raw_content, str):
        raise ValueError("Step 1 模型 content 不是字符串")
    payload = json.loads(strip_markdown_code_block(raw_content))
    if not isinstance(payload, dict):
        raise ValueError("Step 1 返回的 JSON 根节点不是对象")

    if not isinstance(payload.get("cover_ocr_hooks"), list):
        raise ValueError("cover_ocr_hooks 必须是 list")
    promises = payload.get("promises")
    if not isinstance(promises, list):
        raise ValueError("promises 必须是 list")
    for index, item in enumerate(promises):
        if not isinstance(item, dict):
            raise ValueError(f"promises[{index}] 必须是对象")
        missing = [
            field for field in PROMISE_REQUIRED_FIELDS if field not in item
        ]
        if missing:
            raise ValueError(
                f"promises[{index}] 缺少必需字段：{', '.join(missing)}"
            )
    if not isinstance(payload.get("visual_analysis"), dict):
        raise ValueError("visual_analysis 必须是对象")
    if not isinstance(payload.get("asr_analysis"), dict):
        raise ValueError("asr_analysis 必须是对象")

    # Keep extra fields returned by the model; only the core contract is strict.
    return payload


def parse_judge_prediction(raw_content: Any) -> dict[str, Any]:
    """Parse Step 2 JSON and validate the required verdict fields."""
    if not isinstance(raw_content, str):
        raise ValueError("Step 2 模型 content 不是字符串")
    payload = json.loads(strip_markdown_code_block(raw_content))
    if not isinstance(payload, dict):
        raise ValueError("Step 2 返回的 JSON 根节点不是对象")

    for field_name in ("pred_clickbait", "pred_ai_slop"):
        value = payload.get(field_name)
        if type(value) is not int or value not in (0, 1):
            raise ValueError(f"{field_name} 必须为整数 0 或 1")

    confidence = payload.get("confidence")
    if isinstance(confidence, bool) or not isinstance(confidence, (int, float)):
        raise ValueError("confidence 必须为数字")
    confidence = float(confidence)
    if not math.isfinite(confidence) or not 0.0 <= confidence <= 1.0:
        raise ValueError("confidence 必须在 0.0 到 1.0 之间")

    evidence_quote = payload.get("evidence_quote")
    if not isinstance(evidence_quote, str):
        raise ValueError("evidence_quote 必须为字符串")
    evidence_quote = evidence_quote.strip()
    if not evidence_quote:
        raise ValueError("evidence_quote 不能为空")

    reasons: dict[str, str | None] = {}
    for field_name in ("clickbait_reason", "ai_slop_reason"):
        value = payload.get(field_name)
        if value is not None and not isinstance(value, str):
            raise ValueError(f"{field_name} 存在时必须是字符串")
        reasons[field_name] = value

    return {
        "pred_clickbait": payload["pred_clickbait"],
        "pred_ai_slop": payload["pred_ai_slop"],
        "confidence": confidence,
        "evidence_quote": evidence_quote,
        **reasons,
    }


def classify_badcase(
    gt_cb: int, gt_ai: int, pred_cb: int, pred_ai: int
) -> str:
    """Map all 16 binary GT/Pred combinations to the standard badcase enum."""
    values = (gt_cb, gt_ai, pred_cb, pred_ai)
    if any(type(value) is not int or value not in (0, 1) for value in values):
        raise ValueError("classify_badcase 的四个标签都必须是整数 0 或 1")

    fp_cb = gt_cb == 0 and pred_cb == 1
    fp_ai = gt_ai == 0 and pred_ai == 1
    fn_cb = gt_cb == 1 and pred_cb == 0
    fn_ai = gt_ai == 1 and pred_ai == 0

    if not (fp_cb or fp_ai or fn_cb or fn_ai):
        return "OK"
    if (fp_cb or fp_ai) and (fn_cb or fn_ai):
        return "MIXED"
    if fp_cb and fp_ai:
        return "FP_both"
    if fp_cb:
        return "FP_clickbait"
    if fp_ai:
        return "FP_ai_slop"
    if fn_cb and fn_ai:
        return "FN_both"
    if fn_cb:
        return "FN_clickbait"
    if fn_ai:
        return "FN_ai_slop"
    raise RuntimeError("无法分类的 badcase 组合")


def parse_keyframe_paths(
    raw_paths: Any, project_root: Path | None = None
) -> list[Path]:
    """Parse exactly six JPEG paths, resolving relative paths from project root."""
    if not isinstance(raw_paths, str):
        raise ValueError("keyframe_paths 不是 JSON 字符串")
    values = json.loads(raw_paths)
    if not isinstance(values, list) or len(values) != 6:
        raise ValueError("keyframe_paths 必须恰好包含 6 张图片")

    root = PROJECT_ROOT if project_root is None else project_root
    paths: list[Path] = []
    for value in values:
        if not isinstance(value, str) or not value.strip():
            raise ValueError("keyframe_paths 中存在空路径或非字符串路径")
        path = Path(value)
        if not path.is_absolute():
            path = root / path
        if path.suffix.lower() not in {".jpg", ".jpeg"}:
            raise ValueError(f"关键帧不是 JPG 文件：{path}")
        paths.append(path)
    return paths


def build_step1_messages(
    system_prompt: str,
    title: Any,
    duration_sec: Any,
    asr_text: Any,
    keyframe_paths: Any,
    project_root: Path | None = None,
) -> list[dict[str, Any]]:
    """Build Step 1 messages using only title, duration, ASR and six images."""
    title_text = "" if title is None else str(title)
    duration_text = "" if duration_sec is None else str(duration_sec)
    asr_value = "" if asr_text is None else str(asr_text)
    asr_block = (
        asr_value.strip()
        if asr_value.strip()
        else NO_ASR_EXTRACTOR_PLACEHOLDER
    )
    user_text = (
        f"视频标题：{title_text}\n"
        f"视频时长（秒）：{duration_text}\n"
        f"口播语音转写（ASR）：\n{asr_block}\n\n"
        f"{IMAGE_ORDER_NOTE}"
    )

    user_content: list[dict[str, Any]] = [
        {"type": "text", "text": user_text}
    ]
    for path in parse_keyframe_paths(keyframe_paths, project_root):
        if not path.is_file():
            raise FileNotFoundError(f"关键帧文件不存在：{path}")
        encoded = base64.b64encode(path.read_bytes()).decode("ascii")
        user_content.append(
            {
                "type": "image_url",
                "image_url": {"url": f"data:image/jpeg;base64,{encoded}"},
            }
        )

    return [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_content},
    ]


def build_step2_messages(
    system_prompt: str,
    title: Any,
    duration_sec: Any,
    asr_text: Any,
    pure_facts_json: str,
) -> list[dict[str, str]]:
    """Build Step 2 messages as plain text; never attach an image."""
    title_text = "" if title is None else str(title)
    duration_text = "" if duration_sec is None else str(duration_sec)
    asr_value = "" if asr_text is None else str(asr_text)
    asr_block = (
        asr_value.strip() if asr_value.strip() else NO_ASR_JUDGE_PLACEHOLDER
    )
    user_text = (
        f"视频标题：{title_text}\n"
        f"视频时长（秒）：{duration_text}\n"
        f"口播语音转写（ASR）：\n{asr_block}\n\n"
        f"多模态客观事实 JSON：\n{pure_facts_json}"
    )
    return [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_text},
    ]


def _lookup_usage_field(value: Any, field_name: str) -> Any:
    """Read a non-None field from a mapping, an attribute, or model_extra."""
    field_value: Any = None
    if isinstance(value, Mapping):
        field_value = value.get(field_name)
    elif value is not None:
        field_value = getattr(value, field_name, None)
    if field_value is not None:
        return field_value
    extras = getattr(value, "model_extra", None)
    if isinstance(extras, Mapping):
        extra_value = extras.get(field_name)
        if extra_value is not None:
            return extra_value
    return None


def _as_token_int(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return None


def get_usage_int(usage: Any, *field_names: str) -> int | None:
    """Read the first available integer token count from a usage object."""
    for field_name in field_names:
        value = _as_token_int(_lookup_usage_field(usage, field_name))
        if value is not None:
            return value
    return None


def extract_cached_tokens(usage: Any) -> int:
    """Prefer prompt_cache_hit_tokens, then prompt_tokens_details.cached_tokens."""
    prompt_details = _lookup_usage_field(usage, "prompt_tokens_details")
    candidates = (
        _lookup_usage_field(usage, "prompt_cache_hit_tokens"),
        _lookup_usage_field(prompt_details, "cached_tokens"),
    )
    for raw_value in candidates:
        value = _as_token_int(raw_value)
        if value is not None:
            return value
    return 0


def extract_reasoning_tokens(usage: Any) -> int:
    """Prefer completion_tokens_details.reasoning_tokens, then the top level."""
    completion_details = _lookup_usage_field(
        usage, "completion_tokens_details"
    )
    candidates = (
        _lookup_usage_field(completion_details, "reasoning_tokens"),
        _lookup_usage_field(usage, "reasoning_tokens"),
    )
    for raw_value in candidates:
        value = _as_token_int(raw_value)
        if value is not None:
            return value
    return 0


def get_reasoning_content(message: Any) -> str | None:
    """Read reasoning_content from the attribute or message.model_extra."""
    direct = getattr(message, "reasoning_content", None)
    if isinstance(direct, str) and direct:
        return direct
    extras = getattr(message, "model_extra", None)
    if isinstance(extras, Mapping):
        value = extras.get("reasoning_content")
        if isinstance(value, str) and value:
            return value
    return None


def get_response_message(response: Any) -> Any:
    choices = getattr(response, "choices", None)
    if not choices:
        raise ValueError("响应缺少 choices")
    message = getattr(choices[0], "message", None)
    if message is None:
        raise ValueError("响应缺少 choices[0].message")
    return message


def extract_call_stats(response: Any, latency_ms: int) -> dict[str, Any]:
    """Collect per-step latency, token details and reasoning text length."""
    message = get_response_message(response)
    usage = getattr(response, "usage", None)
    input_tokens = get_usage_int(usage, "prompt_tokens", "input_tokens")
    output_tokens = get_usage_int(usage, "completion_tokens", "output_tokens")
    reasoning_content = get_reasoning_content(message)
    return {
        "latency_ms": latency_ms,
        "input_tokens": input_tokens if input_tokens is not None else 0,
        "output_tokens": output_tokens if output_tokens is not None else 0,
        "cached_tokens": extract_cached_tokens(usage),
        "reasoning_tokens": extract_reasoning_tokens(usage),
        "reasoning_length": (
            len(reasoning_content) if reasoning_content is not None else None
        ),
    }


def call_model_with_retries(
    client: Any,
    model_name: str,
    messages: list[dict[str, Any]],
    response_parser: Callable[[Any], dict[str, Any]],
    step_label: str,
) -> dict[str, Any] | None:
    """Call one stage at most three times, waiting two seconds between tries."""
    for attempt in range(1, MAX_ATTEMPTS + 1):
        started_at = time.perf_counter()
        try:
            response = client.chat.completions.create(
                model=model_name,
                messages=messages,
                temperature=0.1,
            )
            latency_ms = max(
                0, int(round((time.perf_counter() - started_at) * 1000))
            )
            message = get_response_message(response)
            parsed = response_parser(getattr(message, "content", None))
            return {
                "data": parsed,
                "stats": extract_call_stats(response, latency_ms),
            }
        except Exception as exc:
            print(
                f"  {step_label} 第 {attempt}/{MAX_ATTEMPTS} 次尝试失败："
                f"{type(exc).__name__}: {exc}"
            )
            if attempt < MAX_ATTEMPTS:
                print(f"  等待 {RETRY_DELAY_SECONDS} 秒后重试...")
                time.sleep(RETRY_DELAY_SECONDS)
    return None


def parse_video_ids(raw: str | None) -> list[str] | None:
    """Split, trim and de-duplicate --video-ids while preserving first order."""
    if raw is None:
        return None
    ordered: list[str] = []
    seen: set[str] = set()
    for part in raw.split(","):
        video_id = part.strip()
        if video_id and video_id not in seen:
            seen.add(video_id)
            ordered.append(video_id)
    if not ordered:
        raise ValueError("--video-ids 至少需要一个非空 ID")
    return ordered


def non_negative_int(value: str) -> int:
    parsed = int(value)
    if parsed < 0:
        raise argparse.ArgumentTypeError("--limit 必须是非负整数")
    return parsed


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="运行 V2 双阶段解耦评测（默认断点续跑）。"
    )
    parser.add_argument("--run-id", default="v2_dual_skill")
    parser.add_argument(
        "--video-ids",
        default=None,
        help="逗号分隔的 video_id；去空白、去重并保持给定顺序",
    )
    parser.add_argument(
        "--limit",
        type=non_negative_int,
        default=None,
        help="对筛选后的列表截取前 N 条",
    )
    parser.add_argument(
        "--force", action="store_true", help="覆盖重跑已有的 (run_id, video_id)"
    )
    parser.add_argument("--db", type=Path, default=DEFAULT_DB_PATH)
    parser.add_argument(
        "--extractor-skill",
        type=Path,
        default=DEFAULT_EXTRACTOR_SKILL_PATH,
    )
    parser.add_argument(
        "--judge-skill", type=Path, default=DEFAULT_JUDGE_SKILL_PATH
    )
    return parser.parse_args(argv)


def select_dataset_rows(
    dataset_rows: list[dict[str, Any]],
    requested_ids: list[str] | None,
    limit: int | None,
) -> list[dict[str, Any]]:
    """Filter in requested order (or sorted baseline), then apply --limit."""
    by_id = {str(row["video_id"]): row for row in dataset_rows}
    if requested_ids is not None:
        missing = [video_id for video_id in requested_ids if video_id not in by_id]
        if missing:
            raise ValueError(
                "--video-ids 包含库中不存在的 ID：" + ", ".join(missing)
            )
        selected = [by_id[video_id] for video_id in requested_ids]
    else:
        selected = list(dataset_rows)
    if limit is not None:
        selected = selected[:limit]
    return selected


def save_eval_result(
    conn: sqlite3.Connection,
    *,
    run_id: str,
    video_id: str,
    model_name: str,
    facts: dict[str, Any],
    judge: dict[str, Any],
    step1_stats: dict[str, Any],
    step2_stats: dict[str, Any],
    action: str,
    is_correct: int,
    badcase_type: str,
) -> None:
    """Upsert one completed sample and immediately commit it."""
    stored_facts = {
        key: value
        for key, value in facts.items()
        if key not in RESERVED_STORAGE_FIELDS
    }
    stored_facts["_step_stats"] = {
        "step1": dict(step1_stats),
        "step2": dict(step2_stats),
    }
    stored_facts["_judge_reasons"] = {
        "clickbait_reason": judge.get("clickbait_reason"),
        "ai_slop_reason": judge.get("ai_slop_reason"),
    }
    extracted_facts_json = json.dumps(
        stored_facts, ensure_ascii=False, separators=(",", ":")
    )
    total_input_tokens = (
        int(step1_stats["input_tokens"]) + int(step2_stats["input_tokens"])
    )
    total_output_tokens = (
        int(step1_stats["output_tokens"]) + int(step2_stats["output_tokens"])
    )
    total_cached_tokens = (
        int(step1_stats["cached_tokens"]) + int(step2_stats["cached_tokens"])
    )
    total_reasoning_tokens = (
        int(step1_stats["reasoning_tokens"])
        + int(step2_stats["reasoning_tokens"])
    )
    total_latency_ms = int(step1_stats["latency_ms"]) + int(
        step2_stats["latency_ms"]
    )
    params = (
        run_id,
        "V2",
        video_id,
        model_name,
        judge["pred_clickbait"],
        judge["pred_ai_slop"],
        judge["confidence"],
        action,
        extracted_facts_json,
        None,
        judge["evidence_quote"],
        is_correct,
        badcase_type,
        total_input_tokens,
        total_output_tokens,
        total_cached_tokens,
        total_reasoning_tokens,
        total_latency_ms,
    )
    try:
        conn.execute(UPSERT_EVAL_SQL, params)
        conn.commit()
    except sqlite3.Error:
        conn.rollback()
        raise


def _inline(value: Any) -> str:
    return " ".join(str(value).split())


def summarize_promises(promises: list[dict[str, Any]]) -> str:
    parts: list[str] = []
    for promise in promises:
        claim = _inline(promise.get("claim", ""))
        if len(claim) > 80:
            claim = claim[:78] + "..."
        parts.append(
            f"[{promise.get('claim_type')}/{promise.get('evidence_status')}] "
            f"{claim}"
        )
    return "；".join(parts) if parts else "（无）"


def _display_width(text: str) -> int:
    return sum(2 if ord(char) > 127 else 1 for char in text)


def format_table(
    headers: tuple[str, ...],
    rows: list[tuple[str, ...]],
    right_columns: set[int] | None = None,
) -> str:
    """Render a compact plain-text table with CJK-aware alignment."""
    right = right_columns or set()
    widths = [
        max(_display_width(row[index]) for row in (headers, *rows))
        for index in range(len(headers))
    ]

    def render(row: tuple[str, ...]) -> str:
        cells: list[str] = []
        for index, value in enumerate(row):
            padding = " " * (widths[index] - _display_width(value))
            cells.append(
                padding + value if index in right else value + padding
            )
        return " | ".join(cells).rstrip()

    lines = [
        render(tuple(headers)),
        "-+-".join("-" * width for width in widths),
        *(render(row) for row in rows),
    ]
    return "\n".join(lines)


def print_success_cost_table(samples: list[dict[str, Any]]) -> None:
    print("\n本次成功样本 Step 1 vs Step 2 平均耗时与 Token 拆解：")
    if not samples:
        print("无成功样本（N/A）")
        return

    fields = (
        "latency_ms",
        "input_tokens",
        "output_tokens",
        "cached_tokens",
        "reasoning_tokens",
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
    for label, key in (("Step 1", "step1"), ("Step 2", "step2")):
        averages = [
            sum(float(sample[key][field]) for sample in samples) / len(samples)
            for field in fields
        ]
        table_rows.append(
            (
                label,
                f"{averages[0]:.1f}",
                f"{averages[1]:.1f}",
                f"{averages[2]:.1f}",
                f"{averages[3]:.1f}",
                f"{averages[4]:.1f}",
            )
        )
    total_averages = [
        sum(
            float(sample["step1"][field]) + float(sample["step2"][field])
            for sample in samples
        )
        / len(samples)
        for field in fields
    ]
    table_rows.append(
        (
            "合计",
            f"{total_averages[0]:.1f}",
            f"{total_averages[1]:.1f}",
            f"{total_averages[2]:.1f}",
            f"{total_averages[3]:.1f}",
            f"{total_averages[4]:.1f}",
        )
    )
    print(format_table(headers, table_rows, right_columns={1, 2, 3, 4, 5}))


def main(argv: list[str] | None = None) -> int:
    configure_utf8_output()
    args = parse_args(argv)
    run_id: str = args.run_id.strip()
    db_path: Path = args.db
    if not run_id:
        print("错误：--run-id 不能为空。", file=sys.stderr)
        return 1
    if not db_path.is_file():
        print(f"错误：数据库不存在：{db_path}", file=sys.stderr)
        return 1

    try:
        extractor_system_prompt = args.extractor_skill.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        print(
            f"错误：无法读取事实提取 Skill 文件 {args.extractor_skill}：{exc}",
            file=sys.stderr,
        )
        return 1
    try:
        judge_system_prompt = args.judge_skill.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        print(
            f"错误：无法读取裁决 Skill 文件 {args.judge_skill}：{exc}",
            file=sys.stderr,
        )
        return 1
    try:
        requested_ids = parse_video_ids(args.video_ids)
    except ValueError as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 1

    conn: sqlite3.Connection | None = None
    try:
        try:
            conn = sqlite3.connect(db_path)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA busy_timeout = 5000")
            dataset_rows = [
                dict(row)
                for row in conn.execute(
                    "SELECT video_id, title, duration_sec, asr_text, "
                    "keyframe_paths, gt_clickbait, gt_ai_slop "
                    "FROM videos_dataset ORDER BY video_id ASC"
                ).fetchall()
            ]
            try:
                selected_rows = select_dataset_rows(
                    dataset_rows, requested_ids, args.limit
                )
            except ValueError as exc:
                print(f"错误：{exc}", file=sys.stderr)
                return 1
            ensure_eval_runs_columns(conn)
            existing_ids: set[str] = set()
            if not args.force:
                existing_ids = {
                    str(item[0])
                    for item in conn.execute(
                        "SELECT video_id FROM eval_runs WHERE run_id = ?",
                        (run_id,),
                    )
                }
        except sqlite3.Error as exc:
            print(f"错误：读取数据库失败：{exc}", file=sys.stderr)
            return 1

        load_dotenv(dotenv_path=ENV_PATH, encoding="utf-8")
        api_key = os.getenv("API_KEY", "").strip()
        base_url = os.getenv("BASE_URL", "").strip()
        model_name = os.getenv("MODEL_NAME", "").strip()
        env_values = {
            "API_KEY": api_key,
            "BASE_URL": base_url,
            "MODEL_NAME": model_name,
        }
        missing_env = [name for name, value in env_values.items() if not value]
        if missing_env:
            print(
                f"错误：缺少必要的环境变量：{', '.join(missing_env)}。"
                f"请检查 {ENV_PATH}。",
                file=sys.stderr,
            )
            return 1

        client = OpenAI(api_key=api_key, base_url=base_url)
        completed = 0
        skipped = 0
        failed = 0
        successful_stats: list[dict[str, Any]] = []
        total_selected = len(selected_rows)
        for index, row in enumerate(selected_rows, start=1):
            video_id = str(row["video_id"])
            print(f"\n[{index}/{total_selected}] video_id={video_id}")
            if not args.force and video_id in existing_ids:
                skipped += 1
                print("  已存在评测结果，跳过（使用 --force 可覆盖重跑）。")
                continue

            gt_cb = row["gt_clickbait"]
            gt_ai = row["gt_ai_slop"]
            try:
                if type(gt_cb) is not int or gt_cb not in (0, 1):
                    raise ValueError("数据库中的 gt_clickbait 不是整数 0/1")
                if type(gt_ai) is not int or gt_ai not in (0, 1):
                    raise ValueError("数据库中的 gt_ai_slop 不是整数 0/1")
                step1_messages = build_step1_messages(
                    extractor_system_prompt,
                    row["title"],
                    row["duration_sec"],
                    row["asr_text"],
                    row["keyframe_paths"],
                )
            except Exception as exc:
                failed += 1
                print(
                    f"  本条失败：准备 Step 1 输入失败："
                    f"{type(exc).__name__}: {exc}"
                )
                continue

            step1_result = call_model_with_retries(
                client,
                model_name,
                step1_messages,
                parse_fact_extraction,
                "Step 1",
            )
            if step1_result is None:
                failed += 1
                print("  本条失败：Step 1 三次尝试均未成功。")
                continue

            facts = step1_result["data"]
            step1_stats = step1_result["stats"]
            pure_facts = {
                key: value
                for key, value in facts.items()
                if key not in RESERVED_STORAGE_FIELDS
            }
            pure_facts_json = json.dumps(
                pure_facts, ensure_ascii=False, separators=(",", ":")
            )
            try:
                step2_messages = build_step2_messages(
                    judge_system_prompt,
                    row["title"],
                    row["duration_sec"],
                    row["asr_text"],
                    pure_facts_json,
                )
            except Exception as exc:
                failed += 1
                print(
                    f"  本条失败：准备 Step 2 输入失败："
                    f"{type(exc).__name__}: {exc}"
                )
                continue

            step2_result = call_model_with_retries(
                client,
                model_name,
                step2_messages,
                parse_judge_prediction,
                "Step 2",
            )
            if step2_result is None:
                failed += 1
                print("  本条失败：Step 2 三次尝试均未成功。")
                continue

            judge = step2_result["data"]
            step2_stats = step2_result["stats"]
            pred_cb = judge["pred_clickbait"]
            pred_ai = judge["pred_ai_slop"]
            action = "block" if (pred_cb == 1 or pred_ai == 1) else "pass"
            is_correct = int(pred_cb == gt_cb and pred_ai == gt_ai)
            badcase_type = classify_badcase(gt_cb, gt_ai, pred_cb, pred_ai)
            try:
                save_eval_result(
                    conn,
                    run_id=run_id,
                    video_id=video_id,
                    model_name=model_name,
                    facts=facts,
                    judge=judge,
                    step1_stats=step1_stats,
                    step2_stats=step2_stats,
                    action=action,
                    is_correct=is_correct,
                    badcase_type=badcase_type,
                )
            except sqlite3.Error as exc:
                failed += 1
                print(f"  本条失败：写入数据库失败，已回滚：{exc}")
                continue

            completed += 1
            existing_ids.add(video_id)
            successful_stats.append(
                {"step1": step1_stats, "step2": step2_stats}
            )
            print(
                f"  GT vs Pred：GT(clickbait={gt_cb}, ai_slop={gt_ai}) → "
                f"Pred(clickbait={pred_cb}, ai_slop={pred_ai}) | "
                f"badcase_type={badcase_type} | "
                f"confidence={judge['confidence']:.4f}"
            )
            print(
                f"  Step 1: latency_ms={step1_stats['latency_ms']}, "
                f"tokens={step1_stats['input_tokens']}/"
                f"{step1_stats['output_tokens']}/"
                f"{step1_stats['cached_tokens']}/"
                f"{step1_stats['reasoning_tokens']} "
                f"(in/out/cached/reasoning) | "
                f"promises：{summarize_promises(facts['promises'])}"
            )
            print(
                f"  Step 2: latency_ms={step2_stats['latency_ms']}, "
                f"tokens={step2_stats['input_tokens']}/"
                f"{step2_stats['output_tokens']}/"
                f"{step2_stats['cached_tokens']}/"
                f"{step2_stats['reasoning_tokens']} "
                f"(in/out/cached/reasoning) | "
                f"clickbait_reason={_inline(judge['clickbait_reason'] or '（未提供）')} | "
                f"ai_slop_reason={_inline(judge['ai_slop_reason'] or '（未提供）')} | "
                f"evidence_quote={_inline(judge['evidence_quote'])}"
            )
    finally:
        if conn is not None:
            conn.close()

    print(
        f"\n评测运行汇总（run_id={run_id}）："
        f"完成数：{completed}，跳过数：{skipped}，失败数：{failed}"
    )
    print_success_cost_table(successful_stats)
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
