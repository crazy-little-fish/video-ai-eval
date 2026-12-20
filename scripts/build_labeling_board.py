"""Build a standalone blind-labeling HTML board from the governance database.

Only the Python standard library is used.  The database is opened read-only and
only the blind fields ``video_id, title, duration_sec, asr_text, keyframe_paths``
are queried, so grouping or source hints never enter the exported board.

Usage:
    python -B scripts/build_labeling_board.py [--db PATH] [--out PATH]
"""

from __future__ import annotations

import argparse
import html
import json
import sqlite3
import sys
from pathlib import Path, PurePosixPath


PROJECT_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = PROJECT_ROOT / "data"
DEFAULT_DB_PATH = DATA_DIR / "governance.db"
DEFAULT_OUT_PATH = DATA_DIR / "labeling_board.html"

QUERY_SQL = (
    "SELECT video_id, title, duration_sec, asr_text, keyframe_paths "
    "FROM videos_dataset ORDER BY video_id ASC"
)

KEYFRAME_SPECS = (
    ("cover.jpg", "封面"),
    ("frame_01.jpg", "帧1"),
    ("frame_02.jpg", "帧2"),
    ("frame_03.jpg", "帧3"),
    ("frame_04.jpg", "帧4"),
    ("frame_05.jpg", "帧5"),
)
EMPTY_ASR_WARNING = "无口播 ASR，请仅依据标题与 6 张关键帧判定"


def configure_utf8_output() -> None:
    """Make Windows console streams safe for Chinese output."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except (AttributeError, OSError, ValueError):
            pass


def clean_asr_text(value: object) -> str:
    """Normalize line endings and trim surrounding/line whitespace."""
    if value is None:
        return ""
    text = str(value).replace("\r\n", "\n").replace("\r", "\n")
    lines = [line.strip() for line in text.split("\n")]
    return "\n".join(lines).strip()


def count_effective_chars(text: str) -> int:
    """Count non-whitespace characters in *text*."""
    return sum(1 for char in text if not char.isspace())


def format_duration(duration_sec: object) -> str:
    if duration_sec is None:
        return "N/A"
    try:
        return f"{float(duration_sec):.2f} 秒"
    except (TypeError, ValueError):
        return "N/A"


def parse_keyframe_paths(value: object) -> list[str]:
    """Return stored keyframe paths from the JSON field in the database."""
    if value is None:
        return []
    text = str(value).strip()
    if not text:
        return []
    try:
        parsed = json.loads(text)
    except (json.JSONDecodeError, TypeError):
        parsed = [part.strip() for part in text.splitlines() if part.strip()]
    if isinstance(parsed, str):
        parsed = [parsed]
    if not isinstance(parsed, list):
        return []
    return [
        item.strip()
        for item in parsed
        if isinstance(item, str) and item.strip()
    ]


def to_board_relative(stored_path: str, out_path: Path) -> str:
    """Convert a stored project-relative path to one relative to the HTML file."""
    stored_posix = stored_path.replace("\\", "/")
    pure_path = PurePosixPath(stored_posix)
    out_dir = out_path.resolve().parent

    if pure_path.is_absolute():
        absolute_target = Path(stored_posix).resolve()
    else:
        absolute_target = (PROJECT_ROOT / stored_posix).resolve()

    try:
        return absolute_target.relative_to(out_dir).as_posix()
    except ValueError:
        pass

    data_base = (PROJECT_ROOT / "data").resolve()
    try:
        return absolute_target.relative_to(data_base).as_posix()
    except ValueError:
        pass

    if pure_path.parts and pure_path.parts[0] == "data":
        return PurePosixPath(*pure_path.parts[1:]).as_posix()
    return pure_path.as_posix()


def ordered_keyframes(value: object) -> list[tuple[str, str]]:
    """Pair stored keyframe paths with the fixed cover/frame labels."""
    stored_paths = parse_keyframe_paths(value)
    by_name: dict[str, list[str]] = {}
    for stored_path in stored_paths:
        name = PurePosixPath(stored_path.replace("\\", "/")).name
        by_name.setdefault(name, []).append(stored_path)

    ordered: list[tuple[str, str]] = []
    for filename, label in KEYFRAME_SPECS:
        matches = by_name.get(filename)
        if matches:
            ordered.append((matches[0], label))

    if ordered:
        return ordered

    return [
        (stored_path, label)
        for stored_path, (_, label) in zip(stored_paths, KEYFRAME_SPECS)
    ]


def fetch_rows(db_path: Path) -> list[tuple[object, ...]]:
    """Query the blind fields read-only, ordered by video_id."""
    db_uri = db_path.resolve().as_uri() + "?mode=ro"
    conn = sqlite3.connect(db_uri, uri=True)
    try:
        return conn.execute(QUERY_SQL).fetchall()
    finally:
        conn.close()


def render_keyframes_html(
    keyframe_paths: object,
    out_path: Path,
    video_id: str,
) -> str:
    figures: list[str] = []
    for stored_path, label in ordered_keyframes(keyframe_paths):
        relative_path = to_board_relative(stored_path, out_path)
        href = html.escape(relative_path, quote=True)
        alt = html.escape(f"{video_id} {label}", quote=True)
        escaped_label = html.escape(label, quote=True)
        figures.append(
            "        <figure class=\"thumb\">\n"
            f"          <a href=\"{href}\" target=\"_blank\" rel=\"noopener\">"
            f"<img src=\"{href}\" alt=\"{alt}\" loading=\"lazy\"></a>\n"
            f"          <figcaption class=\"thumb-label\">{escaped_label}</figcaption>\n"
            "        </figure>"
        )
    return "\n".join(figures)


def render_card_html(
    row: tuple[object, ...],
    out_path: Path,
) -> str:
    video_id, title, duration_sec, asr_text, keyframe_paths = row
    video_id_text = "" if video_id is None else str(video_id)
    title_text = "" if title is None else str(title)
    cleaned_asr = clean_asr_text(asr_text)
    asr_chars = count_effective_chars(cleaned_asr)

    escaped_id = html.escape(video_id_text, quote=True)
    escaped_title = html.escape(title_text, quote=True)
    escaped_asr = html.escape(cleaned_asr, quote=True)
    duration_text = html.escape(format_duration(duration_sec), quote=True)

    keyframes_html = render_keyframes_html(
        keyframe_paths, out_path, video_id_text
    )
    warning_html = ""
    if asr_chars == 0:
        warning_html = (
            f"      <div class=\"warning\" role=\"alert\">"
            f"{html.escape(EMPTY_ASR_WARNING, quote=True)}</div>\n"
        )
    asr_body = escaped_asr if escaped_asr else "（无口播 ASR）"

    return (
        f"    <article class=\"card\" id=\"{escaped_id}\">\n"
        "      <div class=\"card-head\">\n"
        f"        <span class=\"video-id\">{escaped_id}</span>\n"
        f"        <span class=\"duration\">时长：{duration_text}</span>\n"
        f"        <span class=\"asr-count\">ASR 有效字数：{asr_chars} 字</span>\n"
        "        <label class=\"review-box\">"
        f"<input type=\"checkbox\" class=\"review-check\" "
        f"data-video-id=\"{escaped_id}\"> 已核对</label>\n"
        "      </div>\n"
        f"      <h2 class=\"title\">{escaped_title}</h2>\n"
        "      <div class=\"thumbs\">\n"
        f"{keyframes_html}\n"
        "      </div>\n"
        f"{warning_html}"
        "      <details open class=\"asr-panel\">\n"
        f"        <summary>完整 ASR 文本（有效字数：{asr_chars} 字）</summary>\n"
        f"        <div class=\"asr-text\">{asr_body}</div>\n"
        "      </details>\n"
        "    </article>"
    )


PAGE_TEMPLATE = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>视频盲标审阅板</title>
  <style>
    * { box-sizing: border-box; }
    html { scroll-behavior: smooth; }
    body {
      margin: 0;
      font-family: "Microsoft YaHei", "PingFang SC", "Segoe UI", sans-serif;
      color: #1f2937;
      background: #f3f4f6;
      line-height: 1.5;
    }
    .topbar {
      position: sticky;
      top: 0;
      z-index: 20;
      background: #111827;
      color: #ffffff;
      box-shadow: 0 2px 8px rgba(0, 0, 0, 0.25);
    }
    .topbar-main {
      display: flex;
      flex-wrap: wrap;
      gap: 12px;
      align-items: center;
      justify-content: space-between;
      padding: 12px 20px 8px;
    }
    .topbar h1 {
      margin: 0;
      font-size: 20px;
      font-weight: 700;
    }
    .summary {
      font-size: 14px;
      color: #e5e7eb;
    }
    .summary strong { color: #ffffff; }
    #progress { color: #93c5fd; font-weight: 700; }
    .anchors {
      display: flex;
      gap: 8px;
      overflow-x: auto;
      padding: 8px 20px 12px;
      scrollbar-width: thin;
    }
    .anchors a {
      flex: 0 0 auto;
      color: #dbeafe;
      text-decoration: none;
      font-size: 13px;
      padding: 3px 9px;
      border: 1px solid rgba(255, 255, 255, 0.25);
      border-radius: 999px;
      white-space: nowrap;
    }
    .anchors a:hover { background: rgba(255, 255, 255, 0.14); }
    .anchors a.top-link {
      color: #fde68a;
      border-color: rgba(253, 230, 138, 0.55);
    }
    main { padding: 4px 0 28px; }
    .card {
      background: #ffffff;
      border: 1px solid #d1d5db;
      border-radius: 12px;
      margin: 20px;
      padding: 18px;
      scroll-margin-top: 150px;
      box-shadow: 0 1px 3px rgba(0, 0, 0, 0.06);
    }
    .card-head {
      display: flex;
      flex-wrap: wrap;
      gap: 10px 16px;
      align-items: center;
      font-size: 14px;
      color: #374151;
    }
    .video-id {
      font-size: 17px;
      font-weight: 800;
      color: #1d4ed8;
    }
    .duration, .asr-count {
      background: #eef2ff;
      border-radius: 6px;
      padding: 2px 8px;
    }
    .review-box {
      margin-left: auto;
      display: inline-flex;
      align-items: center;
      gap: 6px;
      cursor: pointer;
      font-weight: 700;
      color: #065f46;
      background: #ecfdf5;
      border: 1px solid #a7f3d0;
      border-radius: 8px;
      padding: 4px 10px;
    }
    .review-box input { width: 16px; height: 16px; cursor: pointer; }
    .title {
      margin: 10px 0 14px;
      font-size: 22px;
      font-weight: 800;
      color: #111827;
      line-height: 1.45;
      word-break: break-word;
    }
    .thumbs {
      display: grid;
      grid-template-columns: repeat(6, minmax(0, 1fr));
      gap: 10px;
      margin: 12px 0 16px;
    }
    .thumb { margin: 0; min-width: 0; }
    .thumb a {
      display: block;
      aspect-ratio: 4 / 3;
      overflow: hidden;
      border: 1px solid #d1d5db;
      border-radius: 8px;
      background: #111827;
    }
    .thumb a:hover { border-color: #2563eb; }
    .thumb img {
      display: block;
      width: 100%;
      height: 100%;
      object-fit: contain;
    }
    .thumb-label {
      margin-top: 4px;
      text-align: center;
      font-size: 12px;
      font-weight: 600;
      color: #374151;
    }
    .warning {
      margin: 10px 0 12px;
      padding: 12px 14px;
      background: #fef3c7;
      border: 2px solid #f59e0b;
      border-radius: 8px;
      color: #92400e;
      font-size: 16px;
      font-weight: 800;
    }
    details.asr-panel {
      border: 1px solid #d1d5db;
      border-radius: 8px;
      padding: 10px 12px;
      background: #f9fafb;
    }
    details.asr-panel summary {
      cursor: pointer;
      font-weight: 700;
      color: #111827;
    }
    .asr-text {
      margin-top: 10px;
      white-space: pre-wrap;
      line-height: 1.7;
      word-break: break-word;
      color: #1f2937;
    }
    @media (max-width: 1100px) {
      .thumbs { grid-template-columns: repeat(3, minmax(0, 1fr)); }
    }
    @media (max-width: 640px) {
      .card { margin: 12px; padding: 14px; }
      .thumbs { grid-template-columns: repeat(2, minmax(0, 1fr)); }
      .title { font-size: 19px; }
      .review-box { margin-left: 0; }
    }
  </style>
</head>
<body id="top">
  <header class="topbar">
    <div class="topbar-main">
      <h1>视频盲标审阅板</h1>
      <div class="summary">共 <strong>__TOTAL__</strong> 条 · <span id="progress">已核对 0 / __TOTAL__</span></div>
    </div>
    <nav class="anchors" aria-label="样本锚点跳转">
__ANCHORS__
      <a class="top-link" href="#top">回到顶部</a>
    </nav>
  </header>
  <main>
__CARDS__
  </main>
  <script>
    (function () {
      var storageKey = "video_eval_labeling_board_checked_v1";
      var checks = Array.prototype.slice.call(document.querySelectorAll(".review-check"));
      var progress = document.getElementById("progress");
      var saved = [];
      try {
        saved = JSON.parse(window.localStorage.getItem(storageKey) || "[]");
      } catch (error) {
        saved = [];
      }
      if (!Array.isArray(saved)) {
        saved = [];
      }
      var checkedSet = {};
      saved.forEach(function (id) {
        if (typeof id === "string") {
          checkedSet[id] = true;
        }
      });
      function updateProgress() {
        var done = 0;
        checks.forEach(function (box) {
          if (box.checked) {
            done += 1;
          }
        });
        if (progress) {
          progress.textContent = "已核对 " + done + " / " + checks.length;
        }
      }
      function saveState() {
        var doneIds = [];
        checks.forEach(function (box) {
          if (box.checked) {
            doneIds.push(box.getAttribute("data-video-id"));
          }
        });
        try {
          window.localStorage.setItem(storageKey, JSON.stringify(doneIds));
        } catch (error) {}
      }
      checks.forEach(function (box) {
        var id = box.getAttribute("data-video-id");
        if (id && checkedSet[id]) {
          box.checked = true;
        }
        box.addEventListener("change", function () {
          updateProgress();
          saveState();
        });
      });
      updateProgress();
    })();
  </script>
</body>
</html>
"""


def build_labeling_board(
    db_path: Path = DEFAULT_DB_PATH,
    out_path: Path = DEFAULT_OUT_PATH,
) -> int:
    """Export the static blind-labeling board and return the row count."""
    db_path = Path(db_path)
    out_path = Path(out_path)
    rows = fetch_rows(db_path)

    anchors: list[str] = []
    cards: list[str] = []
    for row in rows:
        video_id = "" if row[0] is None else str(row[0])
        escaped_id = html.escape(video_id, quote=True)
        anchors.append(f'      <a href="#{escaped_id}">{escaped_id}</a>')
        cards.append(render_card_html(row, out_path))

    html_content = (
        PAGE_TEMPLATE.replace("__TOTAL__", str(len(rows)))
        .replace("__ANCHORS__", "\n".join(anchors))
        .replace("__CARDS__", "\n".join(cards))
    )

    out_path.parent.mkdir(parents=True, exist_ok=True)
    with out_path.open("w", encoding="utf-8", newline="\n") as handle:
        handle.write(html_content)
    return len(rows)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="导出单文件静态盲标审阅板（data/labeling_board.html）"
    )
    parser.add_argument(
        "--db", type=Path, default=DEFAULT_DB_PATH, help="SQLite 数据库路径"
    )
    parser.add_argument(
        "--out", type=Path, default=DEFAULT_OUT_PATH, help="HTML 输出路径"
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    configure_utf8_output()
    args = parse_args(argv)
    try:
        count = build_labeling_board(args.db, args.out)
    except (sqlite3.Error, OSError) as exc:
        print(f"错误：导出失败：{exc}", file=sys.stderr)
        return 1

    print(f"导出条数：{count}")
    print(f"输出路径：{args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
