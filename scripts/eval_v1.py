"""Day 5: Naive Baseline (V1) 多模态评测，支持断点续跑与离线 mock 测试。

用法：
    python -B scripts/eval_v1.py [--run-id v1_baseline] [--limit N]
                                 [--force] [--db PATH] [--rules PATH]
"""

from __future__ import annotations

import argparse
import base64
import dataclasses
import json
import math
import os
import re
import sqlite3
import sys
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from openai import OpenAI


PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DB_PATH = PROJECT_ROOT / "data" / "governance.db"
DEFAULT_RULES_PATH = PROJECT_ROOT / "knowledge" / "rules_v1.md"
ENV_PATH = PROJECT_ROOT / ".env"

NO_ASR_PLACEHOLDER = "[无口播音频，请仅依据标题与6张关键帧判定]"
IMAGE_ORDER_NOTE = (
    "以下 6 张图片按时间顺序排列：第1张为封面，第2至第6张为按时间抽取的关键帧。"
)
OUTPUT_FORMAT = """【输出格式约束】
仅返回一个合法的 JSON 对象；不要输出 Markdown 代码块、解释或其他多余文字。
该对象必须且只能包含以下 4 个字段：
- "pred_clickbait"：整数，只能为 0 或 1。
- "pred_ai_slop"：整数，只能为 0 或 1。
- "confidence"：0.0 到 1.0 之间的小数。
- "evidence_quote"：字符串，简明引用命中的规则编号与标题/画面/口播的客观依据，不超过 120 字。"""

REQUIRED_PREDICTION_FIELDS = frozenset(
    {"pred_clickbait", "pred_ai_slop", "confidence", "evidence_quote"}
)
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


def configure_utf8_output() -> None:
    """Make Windows console streams safe for Chinese output."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except (AttributeError, OSError, ValueError):
            pass


def strip_markdown_code_block(text: str) -> str:
    """Strip one surrounding ```json / ``` fence, leaving plain JSON untouched."""
    stripped = text.strip()
    match = CODE_FENCE_PATTERN.fullmatch(stripped)
    return match.group(1).strip() if match else stripped


def parse_prediction(raw_content: Any) -> dict[str, Any]:
    """Parse model text and strictly validate the four required fields."""
    if not isinstance(raw_content, str):
        raise ValueError("模型 content 不是字符串")
    payload = json.loads(strip_markdown_code_block(raw_content))
    if not isinstance(payload, dict):
        raise ValueError("模型返回的 JSON 根节点不是对象")

    actual_fields = set(payload)
    if actual_fields != REQUIRED_PREDICTION_FIELDS:
        missing = sorted(REQUIRED_PREDICTION_FIELDS - actual_fields)
        extra = sorted(actual_fields - REQUIRED_PREDICTION_FIELDS)
        raise ValueError(f"返回字段不符：缺少 {missing}，多余 {extra}")

    for field_name in ("pred_clickbait", "pred_ai_slop"):
        value = payload[field_name]
        if type(value) is not int or value not in (0, 1):
            raise ValueError(f"{field_name} 必须为整数 0 或 1")

    confidence = payload["confidence"]
    if isinstance(confidence, bool) or not isinstance(confidence, (int, float)):
        raise ValueError("confidence 必须为数字")
    confidence = float(confidence)
    if not math.isfinite(confidence) or not 0.0 <= confidence <= 1.0:
        raise ValueError("confidence 必须在 0.0 到 1.0 之间")

    evidence_quote = payload["evidence_quote"]
    if not isinstance(evidence_quote, str):
        raise ValueError("evidence_quote 必须为字符串")
    evidence_quote = evidence_quote.strip()
    if not evidence_quote:
        raise ValueError("evidence_quote 不能为空")

    return {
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


def _jsonable(value: Any) -> Any:
    """Recursively convert SDK/Pydantic/dataclass values without losing fields."""
    if value is None or isinstance(value, (str, int, float, bool)):
        return value

    original = value
    model_dump = getattr(value, "model_dump", None)
    if callable(model_dump):
        try:
            value = model_dump()
        except Exception as exc:  # Diagnostics must never hide the raw object.
            return {
                "_serialization_error": f"{type(exc).__name__}: {exc}",
                "_repr": repr(value),
            }

    if isinstance(value, Mapping):
        result = {str(key): _jsonable(item) for key, item in value.items()}
        # Pydantic keeps unrecognized provider fields in model_extra. Merge
        # them at every nesting level, not only on the top-level usage object.
        extras = getattr(original, "model_extra", None)
        if isinstance(extras, Mapping):
            for key, item in extras.items():
                result.setdefault(str(key), _jsonable(item))
        return result
    if isinstance(value, (list, tuple)):
        return [_jsonable(item) for item in value]
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return _jsonable(dataclasses.asdict(value))
    if hasattr(value, "__dict__"):
        return _jsonable(vars(value))
    return repr(value)


def serialize_usage(usage: Any) -> Any:
    """Prefer model_dump(), retain model_extra, and support dict/plain objects."""
    raw = _jsonable(usage)
    if isinstance(raw, dict):
        extras = getattr(usage, "model_extra", None)
        if isinstance(extras, Mapping):
            for key, value in extras.items():
                raw.setdefault(str(key), _jsonable(value))
    return raw


def get_reasoning_content(message: Any) -> str | None:
    """Read reasoning_content from the attribute or message.model_extra."""

    def non_empty_text(value: Any) -> str | None:
        return value if isinstance(value, str) and value else None

    direct = non_empty_text(getattr(message, "reasoning_content", None))
    if direct is not None:
        return direct
    extra = getattr(message, "model_extra", None)
    if isinstance(extra, Mapping):
        return non_empty_text(extra.get("reasoning_content"))
    return None


def get_usage_int(usage: Any, *field_names: str) -> int | None:
    """Read a token count from a mapping, SDK object, or its model_extra."""
    for field_name in field_names:
        value = _as_token_int(_lookup_usage_field(usage, field_name))
        if value is not None:
            return value
    return None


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


def print_call_diagnostics(response: Any) -> dict[str, Any]:
    """Print one compact token line and only the reasoning_content length."""
    usage = getattr(response, "usage", None)
    input_tokens = get_usage_int(usage, "prompt_tokens", "input_tokens")
    output_tokens = get_usage_int(
        usage, "completion_tokens", "output_tokens"
    )
    cached_tokens = extract_cached_tokens(usage)
    reasoning_tokens = extract_reasoning_tokens(usage)
    input_display = input_tokens if input_tokens is not None else 0
    output_display = output_tokens if output_tokens is not None else 0
    print(
        f"  tokens: input={input_display} (cached={cached_tokens}), "
        f"output={output_display} (reasoning={reasoning_tokens})"
    )

    choices = getattr(response, "choices", None)
    message = getattr(choices[0], "message", None) if choices else None
    reasoning_content = get_reasoning_content(message)
    if reasoning_content is None:
        print("  reasoning_content：无")
        reasoning_length: int | None = None
    else:
        reasoning_length = len(reasoning_content)
        print(f"  reasoning_content 长度：{reasoning_length} 字")
    return {
        "usage_raw": serialize_usage(usage),
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "cached_tokens": cached_tokens,
        "reasoning_tokens": reasoning_tokens,
        "reasoning_length": reasoning_length,
    }


def build_system_prompt(rules_text: str) -> str:
    """Use the complete rules text and append the pure-JSON output contract."""
    return f"{rules_text}\n\n{OUTPUT_FORMAT}"


def parse_keyframe_paths(
    raw_paths: Any, project_root: Path | None = None
) -> list[Path]:
    """Parse the six keyframe paths, resolving relative paths from project root."""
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
    project_root: Path | None = None,
) -> list[dict[str, Any]]:
    """Build model messages using ONLY content, duration, ASR and six images."""
    title_text = "" if title is None else str(title)
    duration_text = "" if duration_sec is None else str(duration_sec)
    asr_value = "" if asr_text is None else str(asr_text)
    asr_block = (
        asr_value.strip() if asr_value.strip() else NO_ASR_PLACEHOLDER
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


def call_model_with_retries(
    client: Any, model_name: str, messages: list[dict[str, Any]]
) -> dict[str, Any] | None:
    """Call the model with at most three attempts and two 2-second waits."""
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
            diagnostics = print_call_diagnostics(response)

            choices = getattr(response, "choices", None)
            if not choices:
                raise ValueError("响应缺少 choices")
            message = getattr(choices[0], "message", None)
            if message is None:
                raise ValueError("响应缺少 choices[0].message")

            prediction = parse_prediction(getattr(message, "content", None))
            return {
                **prediction,
                "input_tokens": diagnostics["input_tokens"],
                "output_tokens": diagnostics["output_tokens"],
                "cached_tokens": diagnostics["cached_tokens"],
                "reasoning_tokens": diagnostics["reasoning_tokens"],
                "latency_ms": latency_ms,
                "usage_raw": diagnostics["usage_raw"],
                "reasoning_length": diagnostics["reasoning_length"],
            }
        except Exception as exc:
            print(
                f"  第 {attempt}/{MAX_ATTEMPTS} 次尝试失败："
                f"{type(exc).__name__}: {exc}"
            )
            if attempt < MAX_ATTEMPTS:
                print(f"  等待 {RETRY_DELAY_SECONDS} 秒后重试...")
                time.sleep(RETRY_DELAY_SECONDS)
    return None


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
) -> None:
    """Upsert and immediately commit one completed evaluation sample."""
    params = (
        run_id,
        "V1",
        video_id,
        model_name,
        result["pred_clickbait"],
        result["pred_ai_slop"],
        result["confidence"],
        action,
        None,
        None,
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


def non_negative_int(value: str) -> int:
    parsed = int(value)
    if parsed < 0:
        raise argparse.ArgumentTypeError("--limit 必须是非负整数")
    return parsed


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="运行 V1 Naive Baseline 多模态评测（默认断点续跑）。"
    )
    parser.add_argument("--run-id", default="v1_baseline")
    parser.add_argument(
        "--limit", type=non_negative_int, default=None, help="只评测 video_id 升序前 N 条"
    )
    parser.add_argument("--force", action="store_true", help="覆盖重跑已有结果")
    parser.add_argument("--db", type=Path, default=DEFAULT_DB_PATH)
    parser.add_argument("--rules", type=Path, default=DEFAULT_RULES_PATH)
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    configure_utf8_output()
    args = parse_args(argv)
    db_path: Path = args.db
    rules_path: Path = args.rules
    run_id: str = args.run_id

    load_dotenv(dotenv_path=PROJECT_ROOT / ".env", encoding="utf-8")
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
    if not run_id:
        print("错误：--run-id 不能为空。", file=sys.stderr)
        return 1
    if not db_path.is_file():
        print(f"错误：数据库不存在：{db_path}", file=sys.stderr)
        return 1
    try:
        rules_text = rules_path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        print(f"错误：无法读取规则文件 {rules_path}：{exc}", file=sys.stderr)
        return 1

    system_prompt = build_system_prompt(rules_text)
    completed = 0
    skipped = 0
    failed = 0
    conn: sqlite3.Connection | None = None
    try:
        try:
            conn = sqlite3.connect(db_path)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA busy_timeout = 5000")
            ensure_eval_runs_columns(conn)
            query = (
                "SELECT video_id, title, duration_sec, asr_text, keyframe_paths, "
                "gt_clickbait, gt_ai_slop FROM videos_dataset "
                "ORDER BY video_id ASC"
            )
            params: tuple[Any, ...] = ()
            if args.limit is not None:
                query += " LIMIT ?"
                params = (args.limit,)
            rows = conn.execute(query, params).fetchall()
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

        client = OpenAI(api_key=api_key, base_url=base_url)
        total_selected = len(rows)
        for index, row in enumerate(rows, start=1):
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
                messages = build_messages(
                    system_prompt,
                    row["title"],
                    row["duration_sec"],
                    row["asr_text"],
                    row["keyframe_paths"],
                )
            except Exception as exc:
                failed += 1
                print(
                    f"  本条失败：准备模型输入失败："
                    f"{type(exc).__name__}: {exc}"
                )
                continue

            result = call_model_with_retries(client, model_name, messages)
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
                )
            except sqlite3.Error as exc:
                failed += 1
                print(f"  本条失败：写入数据库失败，已回滚：{exc}")
                continue

            completed += 1
            existing_ids.add(video_id)
            print(
                f"  GT：clickbait={gt_cb}, ai_slop={gt_ai} | "
                f"Pred：clickbait={pred_cb}, ai_slop={pred_ai}"
            )
            print(
                f"  action={action} | is_correct={is_correct} | "
                f"badcase_type={badcase_type} | "
                f"confidence={result['confidence']:.4f} | "
                f"latency_ms={result['latency_ms']}"
            )
            print(f"  evidence_quote：{result['evidence_quote']}")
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
