"""Minimal multimodal API connectivity test."""

from __future__ import annotations

import base64
import json
import os
import re
import sys
import time
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from openai import OpenAI


PROJECT_ROOT = Path(__file__).resolve().parent.parent
ENV_PATH = PROJECT_ROOT / ".env"
TEST_IMAGE_PATH = PROJECT_ROOT / "data" / "keyframes" / "test.jpg"

PROMPT = (
    "请分析这张图片，并仅以一个纯 JSON 对象返回结果，不要输出任何额外解释或 Markdown 代码块。"
    'JSON 对象必须包含 subject（画面主体）和 ocr_text（图片中识别到的文字，'
    "若无文字则返回空字符串）两个字段。"
)

_CODE_FENCE_PATTERN = re.compile(
    r"```(?:json)?\s*(.*?)\s*```",
    re.DOTALL | re.IGNORECASE,
)


def configure_utf8_output() -> None:
    """Make Windows console output UTF-8 without failing on unsupported streams."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except (AttributeError, OSError, ValueError):
            pass


def strip_markdown_code_block(text: str) -> str:
    """Return the content inside a surrounding Markdown code fence, if present."""
    stripped = text.strip()
    match = _CODE_FENCE_PATTERN.fullmatch(stripped)
    return match.group(1).strip() if match else stripped


def parse_model_json(text: str) -> dict[str, Any]:
    """Strip an optional Markdown code fence and parse the result as JSON."""
    parsed = json.loads(strip_markdown_code_block(text))
    if not isinstance(parsed, dict):
        raise ValueError("模型返回的 JSON 根节点不是对象")
    return parsed


def main() -> int:
    configure_utf8_output()
    load_dotenv(dotenv_path=ENV_PATH, encoding="utf-8")

    api_key = os.getenv("API_KEY", "").strip()
    base_url = os.getenv("BASE_URL", "").strip()
    model_name = os.getenv("MODEL_NAME", "").strip()
    values = {
        "API_KEY": api_key,
        "BASE_URL": base_url,
        "MODEL_NAME": model_name,
    }
    missing = [name for name, value in values.items() if not value]
    if missing:
        print(
            f"错误：缺少必要的环境变量：{', '.join(missing)}。\n"
            f"请检查 {ENV_PATH}，可参考 .env.example 填写后重试。",
            file=sys.stderr,
        )
        return 1

    if not TEST_IMAGE_PATH.is_file():
        print(
            f"错误：测试图片不存在：{TEST_IMAGE_PATH}\n"
            "请将测试图片放到该路径后重试。",
            file=sys.stderr,
        )
        return 1

    image_base64 = base64.b64encode(TEST_IMAGE_PATH.read_bytes()).decode("ascii")
    data_url = f"data:image/jpeg;base64,{image_base64}"

    client = OpenAI(api_key=api_key, base_url=base_url)
    started_at = time.perf_counter()
    response = client.chat.completions.create(
        model=model_name,
        messages=[
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": PROMPT},
                    {"type": "image_url", "image_url": {"url": data_url}},
                ],
            }
        ],
    )
    elapsed_ms = (time.perf_counter() - started_at) * 1000

    raw_content = response.choices[0].message.content or ""
    print("模型完整返回内容（原始）：")
    print(raw_content)

    parse_failed = False
    print("\n解析后的 UTF-8 JSON：")
    try:
        parsed = parse_model_json(raw_content)
        print(json.dumps(parsed, ensure_ascii=False, indent=2))
    except (json.JSONDecodeError, ValueError) as exc:
        parse_failed = True
        print(f"JSON 解析失败：{exc}")
        print("完整原始输出：")
        print(raw_content)

    print(f"\n耗时：{elapsed_ms:.2f} ms")

    usage = response.usage
    if usage is None:
        print("prompt_tokens: N/A")
        print("completion_tokens: N/A")
    else:
        print(f"prompt_tokens: {usage.prompt_tokens}")
        print(f"completion_tokens: {usage.completion_tokens}")

    return 1 if parse_failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
