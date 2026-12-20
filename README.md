# 泛科技与数码资讯短视频内容治理与评测

## 项目定位

本项目是面向泛科技与数码资讯类短视频的多模态内容治理与评测流水线。系统联合标题、关键帧画面与清洗后的 ASR 文本，分别判断 `clickbait`（标题党 / 货不对板）与 `ai_slop`（AI 拼凑低质水稿）。两项标签相互独立，单条视频可以同时命中。

工程坚持极简原则：零重型框架，以 SQLite 单库衔接数据、标注与评测；兼容 Windows UTF-8 终端与 `pathlib` 路径处理。当前已完成 V1 基线评测，V2、V3 为后续迭代规划。

## 目录结构说明

```text
video-ai-eval/
├─ .env.example
├─ .gitignore
├─ README.md
├─ requirements.txt
├─ scripts/
│  ├─ test_api.py
│  ├─ init_db.py
│  ├─ fast_collect_bilibili.py
│  ├─ download_bilibili.py
│  ├─ audit_dataset.py
│  ├─ extract_frames.py
│  ├─ ingest_data.py
│  ├─ export_labeling_sheet.py
│  ├─ build_labeling_board.py
│  ├─ import_gt.py
│  ├─ freeze_dataset.py
│  ├─ eval_v1.py
│  └─ calc_metrics.py
├─ knowledge/
│  └─ rules_v1.md
├─ docs/
│  └─ v1_badcases.md
├─ data/
│  ├─ metadata_template.csv
│  ├─ metadata.csv
│  ├─ todo_bilibili.csv
│  ├─ raw_videos/
│  ├─ keyframes/
│  ├─ raw_asr/
│  ├─ governance.db
│  ├─ asr_preview.md
│  ├─ gt_labeling.csv
│  └─ labeling_board.html
├─ skills/                         # 后续扩展预留
└─ app/                            # 后续扩展预留
```

- `scripts/`：API 测试、数据库初始化、采集下载、数据质检与抽帧、ASR 清洗入库、盲标导出、GT 导入、数据集冻结、评测及指标核算。
- `knowledge/rules_v1.md`：判定规范 V1.0；`docs/v1_badcases.md`：V1 基线错题归因清单。
- `data/`：Git 仅追踪 `data/metadata_template.csv`。其余样本音视频、关键帧、ASR、SQLite 与标注文件均被 `.gitignore` 忽略，不入库；采用本地 / 网盘冷备份。
- `skills/`、`app/`：后续扩展预留目录。

## 核心技术架构与 V1 → V3 迭代规划

### 端到端流水线

1. **采集与质检**：从待办清单采集、下载视频与封面，校验元数据、音视频和关键帧的一致性与完整性。
2. **抽帧与 ASR 清洗**：为每个视频抽取封面及 5 张关键帧；从 ASR 原始文本提取口播正文、清理时间戳和说话人标记等噪声，并将素材信息写入 SQLite。
3. **盲标与 GT 冻结**：导出不含分组提示的盲标表和看板；人工回填 GT 后校验导入，再冻结样本分组，形成可复现的评测集。
4. **多模态评测与指标核算**：将判定规范、标题、时长、ASR 和 6 张图片送入模型，输出两项独立标签、置信度与证据，核算任务效果、治理风险与推理成本指标。

### V1：Naive Baseline（已完成）

将 V1.0 规范直译为提示词，完成 63 条全量基线评测：

| 指标 | 结果 |
| --- | ---: |
| Exact Match | 73.02% |
| clickbait F1 | 66.67% |
| ai_slop F1 | 75.00% |
| 整体误杀率 | 13.16% |
| 整体漏检率 | 16.00% |
| 输入缓存命中率 | 25.81% |
| 思考 Token 占输出 | 91.40% |

错题明细与归因见 [docs/v1_badcases.md](docs/v1_badcases.md)。

### V2：规则精修与成本优化（规划中）

- 基于错题归因精修规则，重点处理边界样本与跨标签混淆。
- 增加结构化事实抽取，并依据置信度将样本分流至 `pass` / `manual_review` / `block`。
- 优化推理成本，降低无增量推理与无效输出开销。

### V3：案例增强与纵向回归（规划中）

- 引入案例检索增强（RAG），以历史错题和典型案例辅助边界判定。
- 建立多版本纵向回归对比，持续核对效果、稳定性与成本变化。

## 环境配置与运行方式

### 前置条件与依赖

- Python >= 3.10。
- `ffmpeg`、`ffprobe` 已安装并可在 `PATH` 中调用。

以下命令均在项目根目录的 PowerShell 中执行，直接使用 `.venv\Scripts\` 下的可执行文件，无需激活虚拟环境或修改 PowerShell 执行策略：

```powershell
python -m venv .venv
.\.venv\Scripts\pip.exe install -r requirements.txt
```

`requirements.txt` 仅列出项目显式使用的 5 个直接依赖：`openai`、`python-dotenv`、`pandas`、`pillow`、`yt-dlp`。

### 环境变量

复制模板并填写 `API_KEY`、`BASE_URL`、`MODEL_NAME`：

```powershell
Copy-Item .env.example .env
```

`.env`、`cookies.txt` 与样本数据均不入库，请勿提交或外传。

### 主要流水线命令

```powershell
# 0）按需采集：准备待办清单，再下载待处理视频（download_bilibili.py 需要登录态时追加 --cookies-file cookies.txt）
.\.venv\Scripts\python.exe scripts\fast_collect_bilibili.py
.\.venv\Scripts\python.exe scripts\download_bilibili.py

# 1）API 连通性、初始化数据库、质检、抽帧、清洗入库
.\.venv\Scripts\python.exe scripts\test_api.py
.\.venv\Scripts\python.exe scripts\init_db.py
.\.venv\Scripts\python.exe scripts\audit_dataset.py
.\.venv\Scripts\python.exe scripts\extract_frames.py
.\.venv\Scripts\python.exe scripts\ingest_data.py

# 2）导出盲标材料；人工填写 data/gt_labeling.csv 后导入 GT 并冻结数据集
.\.venv\Scripts\python.exe scripts\export_labeling_sheet.py
.\.venv\Scripts\python.exe scripts\build_labeling_board.py
.\.venv\Scripts\python.exe scripts\import_gt.py
.\.venv\Scripts\python.exe scripts\freeze_dataset.py

# 3）运行 V1 基线评测并核算指标
.\.venv\Scripts\python.exe scripts\eval_v1.py
.\.venv\Scripts\python.exe scripts\calc_metrics.py
```

评测与指标脚本默认使用 `--run-id v1_baseline`；`eval_v1.py` 默认断点续跑，需要覆盖重跑时追加 `--force`。
