"""V3：冻结 V2.1 单阶段基座 + 静态全量判例缓存 / 动态对比检索 RAG。

用法：
    python -B scripts/eval_v3.py [--run-id v3_cache_cot]
                                 [--mode static_cache|dynamic_rag]
                                 [--video-ids VID_001,VID_011] [--limit N]
                                 [--force] [--no-thinking]
                                 [--db PATH] [--skill PATH]
                                 [--cases PATH]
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
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from openai import OpenAI


PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DB_PATH = PROJECT_ROOT / "data" / "governance.db"
DEFAULT_SKILL_PATH = PROJECT_ROOT / "skills" / "v2_1_single_stage.md"
DEFAULT_CASES_PATH = PROJECT_ROOT / "knowledge" / "rag_cases_v3.json"
ENV_PATH = PROJECT_ROOT / ".env"

NO_ASR_PLACEHOLDER = "[无口播音频，请仅依据标题与6张关键帧判定]"
IMAGE_ORDER_NOTE = (
    "以下 6 张图片按时间顺序排列：第1张为封面，第2至第6张为按时间抽取的关键帧。"
)
REFERENCE_CASES_HEADER = (
    "以下为系统动态检索的独立通用参考判例，仅用于校准边界口径，"
    "切勿生搬硬套，请严格依据待审视频本身音画证据独立裁决："
)
STATIC_CASES_HEADER = (
    "以下为独立通用边界判例速查表，仅用于校准边界口径；"
    "请严格依据待审视频本身音画证据独立裁决，"
    "只需对照最相关的1~2条校准，切勿逐条罗列无关判例。"
)

RAG_TOP_K = 3
RAG_MIN_SCORE = 0.8
RAG_MIN_PAIR_SCORE = 0.3
MAX_ATTEMPTS = 3
RETRY_DELAY_SECONDS = 2
CODE_FENCE_PATTERN = re.compile(
    r"```(?:json)?\s*(.*?)\s*```", re.DOTALL | re.IGNORECASE
)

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


def read_text_utf8_exact(path: Path) -> str:
    """Read UTF-8 text without newline translation (byte-exact round-trip)."""
    with path.open("r", encoding="utf-8", newline="") as handle:
        return handle.read()


def load_rag_cases(cases_path: Path) -> list[dict[str, Any]]:
    """Read the RAG case bank with an explicit UTF-8 encoding."""
    raw_text = read_text_utf8_exact(cases_path)
    payload = json.loads(raw_text)
    if not isinstance(payload, list):
        raise ValueError("判例库 JSON 根节点必须是数组")
    for index, item in enumerate(payload):
        if not isinstance(item, dict):
            raise ValueError(f"判例库第 {index} 项不是对象")
    return payload


def _safe_text(value: Any) -> str:
    return "" if value is None else str(value)


def _char_bigrams(text: str) -> set[str]:
    if len(text) < 2:
        return set()
    return {text[index : index + 2] for index in range(len(text) - 1)}


def _normalize_for_ngrams(text: str) -> str:
    return "".join(text.split()).lower()


def _unique_lower_keywords(case: Mapping[str, Any]) -> list[str]:
    """Return case-insensitive unique trigger keywords for one case."""
    raw_keywords = case.get("trigger_keywords")
    if not isinstance(raw_keywords, list):
        return []
    keywords: list[str] = []
    seen: set[str] = set()
    for raw_keyword in raw_keywords:
        if not isinstance(raw_keyword, str):
            continue
        keyword_lower = raw_keyword.lower()
        if not keyword_lower or keyword_lower in seen:
            continue
        seen.add(keyword_lower)
        keywords.append(keyword_lower)
    return keywords


def _build_idf_map(cases: Sequence[Mapping[str, Any]]) -> dict[str, float]:
    """Compute smoothed IDF from per-case deduplicated trigger_keywords."""
    total_cases = len(cases)
    document_frequency: dict[str, int] = {}
    for case in cases:
        for keyword_lower in _unique_lower_keywords(case):
            document_frequency[keyword_lower] = (
                document_frequency.get(keyword_lower, 0) + 1
            )
    return {
        keyword_lower: math.log((total_cases + 1) / (freq + 1)) + 1.0
        for keyword_lower, freq in document_frequency.items()
    }


def _score_case(
    title_lower: str,
    asr_lower: str,
    query_bigrams: set[str],
    case: Mapping[str, Any],
    idf_map: Mapping[str, float],
) -> float:
    """Score one case using only keywords, scenario and category fields."""
    keyword_score = 0.0
    for keyword_lower in _unique_lower_keywords(case):
        idf = idf_map.get(keyword_lower, 1.0)
        if keyword_lower in title_lower:
            keyword_score += 2.5 * idf
        if keyword_lower in asr_lower:
            keyword_score += 1.2 * idf

    target_text = _normalize_for_ngrams(
        _safe_text(case.get("scenario")) + _safe_text(case.get("category"))
    )
    target_bigrams = _char_bigrams(target_text)
    union = query_bigrams | target_bigrams
    jaccard = (
        len(query_bigrams & target_bigrams) / len(union) if union else 0.0
    )
    return keyword_score + jaccard * 6.0


def retrieve_rag_cases(
    title: Any,
    asr_text: Any,
    cases: Sequence[Mapping[str, Any]],
    top_k: int = RAG_TOP_K,
    min_score: float = RAG_MIN_SCORE,
    min_pair_score: float = RAG_MIN_PAIR_SCORE,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Retrieve contrast-balanced reference cases and return (cases, meta).

    The retrieval never reads video_id, sample_group, init_sample_group,
    platform, source_url or gt_* fields. Case selection for top_k >= 2 forces
    at most one highest-scoring exempt case and one highest-scoring violation
    case only when they reach min_pair_score, then fills remaining slots with
    cases scoring at least min_score, and finally sorts deterministically by
    (-score, case_id).
    """
    started_at = time.perf_counter()
    if isinstance(top_k, bool) or not isinstance(top_k, int) or top_k < 0:
        raise ValueError("top_k 必须是非负整数")

    case_list = list(cases)
    idf_map = _build_idf_map(case_list)
    title_text = _safe_text(title)
    asr_slice = _safe_text(asr_text)[:500]
    title_lower = title_text.lower()
    asr_lower = asr_slice.lower()
    query_bigrams = _char_bigrams(
        _normalize_for_ngrams(title_text + asr_slice)
    )

    scored_records: list[dict[str, Any]] = []
    for raw_case in case_list:
        case = dict(raw_case)
        case_id = _safe_text(case.get("case_id"))
        score = _score_case(
            title_lower, asr_lower, query_bigrams, case, idf_map
        )
        scored_records.append(
            {"case": case, "case_id": case_id, "score": score}
        )

    ranked = sorted(
        scored_records, key=lambda record: (-record["score"], record["case_id"])
    )

    selected_indices: set[int] = set()
    selected_records: list[dict[str, Any]] = []
    if top_k >= 2:
        for polarity in ("exempt", "violation"):
            for ranked_index, record in enumerate(ranked):
                if ranked_index in selected_indices:
                    continue
                if _safe_text(record["case"].get("polarity")) == polarity:
                    if float(record["score"]) >= min_pair_score:
                        selected_records.append(record)
                        selected_indices.add(ranked_index)
                    break
        if len(selected_records) < top_k:
            for ranked_index, record in enumerate(ranked):
                if ranked_index in selected_indices:
                    continue
                if float(record["score"]) < min_score:
                    break
                selected_records.append(record)
                selected_indices.add(ranked_index)
                if len(selected_records) >= top_k:
                    break
        selected_records = sorted(
            selected_records[:top_k],
            key=lambda record: (-record["score"], record["case_id"]),
        )
    else:
        selected_records = [
            record
            for record in ranked
            if float(record["score"]) >= min_score
        ][:top_k]

    selected_cases = [dict(record["case"]) for record in selected_records]
    retrieved_case_ids = [
        _safe_text(record["case_id"]) for record in selected_records
    ]
    retrieved_scores = [
        round(float(record["score"]), 4) for record in selected_records
    ]
    rag_latency_ms = round((time.perf_counter() - started_at) * 1000.0, 3)
    rag_meta = {
        "retrieved_case_ids": retrieved_case_ids,
        "retrieved_scores": retrieved_scores,
        "rag_latency_ms": rag_latency_ms,
    }
    return selected_cases, rag_meta


def format_reference_cases(cases: Sequence[Mapping[str, Any]]) -> str:
    """Format retrieved cases; an empty list yields an empty string."""
    if not cases:
        return ""

    lines = [REFERENCE_CASES_HEADER]
    for index, case in enumerate(cases, start=1):
        case_id = _safe_text(case.get("case_id"))
        gt_clickbait = case.get("gt_clickbait")
        gt_ai_slop = case.get("gt_ai_slop")
        scenario = _safe_text(case.get("scenario"))
        ruling_principle = _safe_text(case.get("ruling_principle"))
        lines.append("")
        lines.append(f"【参考判例 {index}】")
        lines.append(f"case_id：{case_id}")
        lines.append(
            f"标准裁决：(clickbait={gt_clickbait}, ai_slop={gt_ai_slop})"
        )
        lines.append(f"scenario：{scenario}")
        lines.append(f"ruling_principle：{ruling_principle}")
    return "\n".join(lines)


def format_static_cases_appendix(
    cases: Sequence[Mapping[str, Any]],
) -> str:
    """Format all cases compactly, keeping only allowed whitelist fields.

    trigger_keywords and polarity are intentionally never read into output.
    """
    lines = [STATIC_CASES_HEADER]
    for case in cases:
        case_id = _safe_text(case.get("case_id"))
        gt_clickbait = case.get("gt_clickbait")
        gt_ai_slop = case.get("gt_ai_slop")
        category = _inline(_safe_text(case.get("category")))
        scenario = _inline(_safe_text(case.get("scenario")))
        ruling_principle = _inline(_safe_text(case.get("ruling_principle")))
        lines.append(
            f"{case_id} | 标准裁决(A={gt_clickbait},B={gt_ai_slop}) | "
            f"category：{category} | scenario：{scenario} | "
            f"ruling_principle：{ruling_principle}"
        )
    return "\n".join(lines)


def build_static_system_prompt(
    skill_text: str, cases: Sequence[Mapping[str, Any]]
) -> str:
    """Prefix the unchanged skill text with a compact static case appendix."""
    appendix = format_static_cases_appendix(cases)
    return f"{skill_text}\n\n---\n\n{appendix}\n"


def strip_markdown_code_block(text: str) -> str:
    """Strip one surrounding ```json / ``` fence, leaving plain JSON untouched."""
    stripped = text.strip()
    match = CODE_FENCE_PATTERN.fullmatch(stripped)
    return match.group(1).strip() if match else stripped


def parse_prediction(raw_content: Any) -> dict[str, Any]:
    """Parse V2.1/V3 JSON and validate required fields; never enforce lengths."""
    if not isinstance(raw_content, str):
        raise ValueError("模型 content 不是字符串")
    payload = json.loads(strip_markdown_code_block(raw_content))
    if not isinstance(payload, dict):
        raise ValueError("模型返回的 JSON 根节点不是对象")

    for field_name in ("cover_and_title_check", "visual_and_info_check"):
        value = payload.get(field_name)
        if not isinstance(value, str):
            raise ValueError(f"{field_name} 必须是字符串")
        if not value.strip():
            raise ValueError(f"{field_name} 不能为空")
        payload[field_name] = value.strip()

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
        raise ValueError("evidence_quote 必须是字符串")
    evidence_quote = evidence_quote.strip()
    if not evidence_quote:
        raise ValueError("evidence_quote 不能为空")

    return {
        "cover_and_title_check": payload["cover_and_title_check"],
        "visual_and_info_check": payload["visual_and_info_check"],
        "pred_clickbait": payload["pred_clickbait"],
        "pred_ai_slop": payload["pred_ai_slop"],
        "confidence": confidence,
        "evidence_quote": evidence_quote,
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


def build_messages(
    system_prompt: str,
    title: Any,
    duration_sec: Any,
    asr_text: Any,
    keyframe_paths: Any,
    rag_cases: Sequence[Mapping[str, Any]] | None = None,
    project_root: Path | None = None,
) -> list[dict[str, Any]]:
    """Build messages with static system prompt, RAG cases and pending video.

    Only title, duration, ASR, retrieved case content and six images are used;
    no dataset identifier or label metadata is passed to the model.
    """
    title_text = _safe_text(title)
    duration_text = _safe_text(duration_sec)
    asr_value = _safe_text(asr_text)
    asr_block = (
        asr_value.strip() if asr_value.strip() else NO_ASR_PLACEHOLDER
    )
    reference_block = format_reference_cases(list(rag_cases or []))
    reference_prefix = f"{reference_block}\n\n" if reference_block else ""
    user_text = (
        f"{reference_prefix}"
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
    """Collect latency, token details and reasoning_content length."""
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
    no_thinking: bool = False,
) -> dict[str, Any] | None:
    """Call the model at most three times, waiting two seconds between tries."""
    request_kwargs: dict[str, Any] = {
        "model": model_name,
        "messages": messages,
        "temperature": 0.1,
    }
    if no_thinking:
        request_kwargs["extra_body"] = {"thinking": {"type": "disabled"}}
    for attempt in range(1, MAX_ATTEMPTS + 1):
        started_at = time.perf_counter()
        try:
            response = client.chat.completions.create(**request_kwargs)
            latency_ms = max(
                0, int(round((time.perf_counter() - started_at) * 1000))
            )
            message = get_response_message(response)
            prediction = parse_prediction(getattr(message, "content", None))
            stats = extract_call_stats(response, latency_ms)
            return {**prediction, **stats}
        except Exception as exc:
            print(
                f"  第 {attempt}/{MAX_ATTEMPTS} 次尝试失败："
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
        description="运行 V3（V2.1 基座 + 静态判例缓存 / 动态 RAG）评测（默认断点续跑）。"
    )
    parser.add_argument("--run-id", default="v3_cache_cot")
    parser.add_argument(
        "--mode",
        choices=("static_cache", "dynamic_rag"),
        default="static_cache",
        help="static_cache 为静态全量判例前缀缓存模式（默认），"
        "dynamic_rag 为原动态对比检索模式",
    )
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
    parser.add_argument(
        "--no-thinking",
        action="store_true",
        default=False,
        help="关闭 DeepSeek 思考模式（传入 extra_body.thinking.type=disabled）",
    )
    parser.add_argument(
        "--dry-run-rag",
        action="store_true",
        help="只读预检：dynamic_rag 逐条检索；static_cache 打印静态 system 概况",
    )
    parser.add_argument("--db", type=Path, default=DEFAULT_DB_PATH)
    parser.add_argument("--skill", type=Path, default=DEFAULT_SKILL_PATH)
    parser.add_argument("--cases", type=Path, default=DEFAULT_CASES_PATH)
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
    result: dict[str, Any],
    action: str,
    is_correct: int,
    badcase_type: str,
    rag_meta: Mapping[str, Any],
) -> None:
    """Upsert one completed V3 sample with RAG metadata and commit."""
    retrieved_case_ids = list(rag_meta.get("retrieved_case_ids", []))
    case_count = rag_meta.get("case_count")
    if case_count is None:
        case_count = len(retrieved_case_ids)
    rag_cases_used_json = json.dumps(
        retrieved_case_ids,
        ensure_ascii=False,
        separators=(",", ":"),
    )
    extracted_facts_json = json.dumps(
        {
            "cover_and_title_check": result["cover_and_title_check"],
            "visual_and_info_check": result["visual_and_info_check"],
            "_rag_meta": {
                "mode": rag_meta.get("mode"),
                "case_count": case_count,
                "retrieved_case_ids": retrieved_case_ids,
                "retrieved_scores": list(rag_meta.get("retrieved_scores", [])),
                "rag_latency_ms": rag_meta.get("rag_latency_ms"),
                "thinking_enabled": bool(rag_meta.get("thinking_enabled", True)),
            },
        },
        ensure_ascii=False,
        separators=(",", ":"),
    )
    params = (
        run_id,
        "V3",
        video_id,
        model_name,
        result["pred_clickbait"],
        result["pred_ai_slop"],
        result["confidence"],
        action,
        extracted_facts_json,
        rag_cases_used_json,
        result["evidence_quote"],
        is_correct,
        badcase_type,
        result["input_tokens"],
        result["output_tokens"],
        result["cached_tokens"],
        result["reasoning_tokens"],
        result["latency_ms"],
    )
    try:
        conn.execute(UPSERT_EVAL_SQL, params)
        conn.commit()
    except sqlite3.Error:
        conn.rollback()
        raise


def _inline(value: Any) -> str:
    return " ".join(str(value).split())


def run_dry_run_rag(
    db_path: Path,
    rag_cases: Sequence[Mapping[str, Any]],
    requested_ids: list[str] | None,
    limit: int | None,
) -> int:
    """Run a read-only RAG retrieval preflight without env or API access."""
    conn: sqlite3.Connection | None = None
    try:
        db_uri = f"{db_path.resolve().as_uri()}?mode=ro"
        conn = sqlite3.connect(db_uri, uri=True)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout = 5000")
        dataset_rows = [
            dict(row)
            for row in conn.execute(
                "SELECT video_id, title, asr_text "
                "FROM videos_dataset ORDER BY video_id ASC"
            ).fetchall()
        ]
        selected_rows = select_dataset_rows(
            dataset_rows, requested_ids, limit
        )
    except sqlite3.Error as exc:
        print(f"错误：读取数据库失败：{exc}", file=sys.stderr)
        return 1
    except ValueError as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 1
    finally:
        if conn is not None:
            conn.close()

    hit_frequency: dict[str, int] = {}
    total_selected = len(selected_rows)
    print(f"[dry-run-rag] 只读 RAG 检索预检，共 {total_selected} 条样本")
    for index, row in enumerate(selected_rows, start=1):
        video_id = str(row["video_id"])
        title_text = _safe_text(row.get("title"))
        _, rag_meta = retrieve_rag_cases(
            row.get("title"),
            row.get("asr_text"),
            rag_cases,
            top_k=RAG_TOP_K,
        )
        retrieved_case_ids = rag_meta["retrieved_case_ids"]
        for case_id in retrieved_case_ids:
            hit_frequency[case_id] = hit_frequency.get(case_id, 0) + 1
        print(f"\n[{index}/{total_selected}] video_id={video_id}")
        print(f"  title（前40字）：{title_text[:40]}")
        print(
            f"  RAG 召回：retrieved_case_ids={retrieved_case_ids} | "
            f"retrieved_scores={rag_meta['retrieved_scores']} | "
            f"rag_latency_ms={rag_meta['rag_latency_ms']:.3f}"
        )

    print("\ncase_id 命中频次汇总：")
    if hit_frequency:
        for case_id, count in sorted(
            hit_frequency.items(), key=lambda item: (-item[1], item[0])
        ):
            print(f"  {case_id}: {count}")
    else:
        print("  （无命中）")
    return 0


def main(argv: list[str] | None = None) -> int:
    configure_utf8_output()
    args = parse_args(argv)
    thinking_label = "disabled" if args.no_thinking else "enabled"
    print(f"[eval_v3] thinking={thinking_label}")
    run_id: str = args.run_id.strip()
    db_path: Path = args.db
    cases_path: Path = args.cases
    if not run_id:
        print("错误：--run-id 不能为空。", file=sys.stderr)
        return 1
    if not db_path.is_file():
        print(f"错误：数据库不存在：{db_path}", file=sys.stderr)
        return 1
    try:
        rag_cases = load_rag_cases(cases_path)
    except (OSError, UnicodeError, json.JSONDecodeError, ValueError) as exc:
        print(
            f"错误：无法读取判例库 {cases_path}：{exc}",
            file=sys.stderr,
        )
        return 1
    try:
        requested_ids = parse_video_ids(args.video_ids)
    except ValueError as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 1

    if args.dry_run_rag:
        if args.mode == "static_cache":
            try:
                skill_text = read_text_utf8_exact(args.skill)
            except (OSError, UnicodeError) as exc:
                print(
                    f"错误：无法读取 Skill 文件 {args.skill}：{exc}",
                    file=sys.stderr,
                )
                return 1
            static_system_prompt = build_static_system_prompt(
                skill_text, rag_cases
            )
            has_trigger_keywords = (
                "trigger_keywords" in static_system_prompt
            )
            print(
                "[dry-run-rag] mode=static_cache 只读预检"
                "（不加载 .env、不调用模型、不写库）"
            )
            print(
                f"  static_system_chars={len(static_system_prompt)} | "
                f"case_count={len(rag_cases)}"
            )
            print(
                "  trigger_keywords 残留："
                + ("有" if has_trigger_keywords else "无")
            )
            return 1 if has_trigger_keywords else 0
        return run_dry_run_rag(
            db_path, rag_cases, requested_ids, args.limit
        )

    try:
        skill_text = read_text_utf8_exact(args.skill)
    except (OSError, UnicodeError) as exc:
        print(
            f"错误：无法读取 Skill 文件 {args.skill}：{exc}",
            file=sys.stderr,
        )
        return 1

    if args.mode == "static_cache":
        static_system_prompt = build_static_system_prompt(
            skill_text, rag_cases
        )
        static_case_ids = [
            _safe_text(case.get("case_id")) for case in rag_cases
        ]
    else:
        static_system_prompt = skill_text
        static_case_ids = []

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
                if args.mode == "static_cache":
                    system_prompt = static_system_prompt
                    user_rag_cases: Sequence[Mapping[str, Any]] | None = None
                    rag_meta = {
                        "mode": "static_cache",
                        "case_count": len(rag_cases),
                        "retrieved_case_ids": list(static_case_ids),
                        "retrieved_scores": [],
                        "rag_latency_ms": 0.0,
                        "thinking_enabled": not args.no_thinking,
                    }
                else:
                    retrieved_cases, dynamic_rag_meta = retrieve_rag_cases(
                        row["title"],
                        row["asr_text"],
                        rag_cases,
                        top_k=RAG_TOP_K,
                    )
                    system_prompt = skill_text
                    user_rag_cases = retrieved_cases
                    rag_meta = {
                        "mode": "dynamic_rag",
                        "case_count": len(
                            dynamic_rag_meta["retrieved_case_ids"]
                        ),
                        **dynamic_rag_meta,
                        "thinking_enabled": not args.no_thinking,
                    }
                messages = build_messages(
                    system_prompt,
                    row["title"],
                    row["duration_sec"],
                    row["asr_text"],
                    row["keyframe_paths"],
                    rag_cases=user_rag_cases,
                )
            except Exception as exc:
                failed += 1
                print(
                    f"  本条失败：准备模型输入失败："
                    f"{type(exc).__name__}: {exc}"
                )
                continue

            result = call_model_with_retries(
                client,
                model_name,
                messages,
                no_thinking=args.no_thinking,
            )
            if result is None:
                failed += 1
                print("  本条失败：3 次尝试均未成功。")
                continue

            pred_cb = result["pred_clickbait"]
            pred_ai = result["pred_ai_slop"]
            action = "block" if (pred_cb == 1 or pred_ai == 1) else "pass"
            is_correct = int(pred_cb == gt_cb and pred_ai == gt_ai)
            badcase_type = classify_badcase(gt_cb, gt_ai, pred_cb, pred_ai)
            try:
                save_eval_result(
                    conn,
                    run_id=run_id,
                    video_id=video_id,
                    model_name=model_name,
                    result=result,
                    action=action,
                    is_correct=is_correct,
                    badcase_type=badcase_type,
                    rag_meta=rag_meta,
                )
            except sqlite3.Error as exc:
                failed += 1
                print(f"  本条失败：写入数据库失败，已回滚：{exc}")
                continue

            completed += 1
            existing_ids.add(video_id)
            reasoning_length = result["reasoning_length"]
            reasoning_display = (
                "无" if reasoning_length is None else f"{reasoning_length} 字"
            )
            print(
                f"  RAG：mode={rag_meta['mode']} | "
                f"case_count={rag_meta['case_count']} | "
                f"retrieved_case_ids="
                f"{rag_meta['retrieved_case_ids']} | "
                f"retrieved_scores={rag_meta['retrieved_scores']} | "
                f"rag_latency_ms={rag_meta['rag_latency_ms']:.3f} | "
                f"thinking={thinking_label}"
            )
            print(
                f"  GT vs Pred：GT(clickbait={gt_cb}, ai_slop={gt_ai}) → "
                f"Pred(clickbait={pred_cb}, ai_slop={pred_ai}) | "
                f"action={action} | is_correct={is_correct} | "
                f"badcase_type={badcase_type} | "
                f"confidence={result['confidence']:.4f}"
            )
            print(
                f"  latency_ms={result['latency_ms']} | "
                f"tokens={result['input_tokens']}/"
                f"{result['output_tokens']}/"
                f"{result['cached_tokens']}/"
                f"{result['reasoning_tokens']} "
                f"(in/out/cached/reasoning) | "
                f"reasoning_content 长度：{reasoning_display}"
            )
            print(
                f"  cover_and_title_check："
                f"{_inline(result['cover_and_title_check'])}"
            )
            print(
                f"  visual_and_info_check："
                f"{_inline(result['visual_and_info_check'])}"
            )
            print(f"  evidence_quote：{_inline(result['evidence_quote'])}")
    finally:
        if conn is not None:
            conn.close()

    print(
        f"\n评测运行汇总（run_id={run_id}）："
        f"完成数：{completed}，跳过数：{skipped}，失败数：{failed}"
    )
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
