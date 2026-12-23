# 泛科技与数码资讯短视频内容治理与评测

## 项目定位

本项目是面向泛科技与数码资讯类短视频的多模态内容治理与评测流水线。系统联合标题、关键帧画面（封面 + 5 帧）与清洗后的 ASR 文本，独立判定 `clickbait`（标题党 / 货不对板）与 `ai_slop`（AI 拼凑低质水稿）两项标签（相互独立，可同时命中）。

工程坚持极简原则：零重型框架（无 LangChain / LlamaIndex / Docker），以 SQLite 单库衔接数据、盲标 GT 与多版本评测；显式 UTF-8 读写与 `pathlib` 路径处理，原生兼容 Windows 环境。当前已完成 **63 条评测集冻结** 及 **`V1 → V2 → V2.1 → V3a → V3b` 全链路迭代与 ROI 消融闭环**。

## 目录结构说明

```text
video-ai-eval/
├─ .env.example
├─ .gitignore
├─ README.md
├─ requirements.txt
├─ scripts/
│  ├─ test_api.py                 # API 多模态连通性探路
│  ├─ init_db.py                  # SQLite 建库（videos_dataset / eval_runs）
│  ├─ fast_collect_bilibili.py    # B 站链接预检与极速采集
│  ├─ download_bilibili.py        # 按 metadata.csv 批量补下载
│  ├─ audit_dataset.py            # 7 项只读全量数据体检
│  ├─ extract_frames.py           # 封面 + 5 关键帧压缩抽取（JPG <= 800px）
│  ├─ ingest_data.py              # ASR 去噪清洗与 UPSERT 入库
│  ├─ export_labeling_sheet.py    # 导出盲标预览与待填 CSV
│  ├─ build_labeling_board.py     # 生成单文件静态 HTML 看图盲标看板
│  ├─ import_gt.py                # 盲标 GT 格式校验回写与一致率核算
│  ├─ freeze_dataset.py           # 备份初筛分组并冻结 63 条评测集
│  ├─ eval_v1.py                  # V1：规范直译单阶段基线评测
│  ├─ eval_v2.py                  # V2：双阶段解耦（取证 → 纯文本裁决）评测
│  ├─ eval_v2_1.py                # V2.1：单阶段多模态结构化双轨 CoT 评测
│  ├─ eval_v3.py                  # V3：去噪 IDF 动态 RAG / 静态缓存 / 关思考评测
│  ├─ eval_v3_routing.py          # V3b：离线双信号人审分流 Pareto 与五阶段总览
│  ├─ eval_cascade.py             # L1→L2→L3 三级级联离线分析与 V1 全面超越判定
│  ├─ calc_metrics.py             # 单版本全套效果、治理风险与 Token 报表
│  ├─ compare_runs.py             # 任意两版本并排对比（含修复与回退清单）
│  └─ analyze_roi.py              # 长尾分位数、去极值均值、千条成本账本与消融分析
├─ knowledge/
│  ├─ rules_v1.md                 # 判定规范 V1.0
│  └─ rag_cases_v3.json           # 14 条独立零泄漏边界判例库（7 豁免 + 7 违规）
├─ skills/
│  ├─ fact_extractor.md           # V2 Step 1 多模态事实提取 Skill
│  ├─ governance_judge.md         # V2 Step 2 纯文本双轨裁决 Skill
│  └─ v2_1_single_stage.md        # V2.1 / V3 冻结单阶段双轨 CoT Skill
├─ docs/
│  ├─ v1_badcases.md              # V1 错题归因清单（17/63）
│  ├─ v2_badcases.md              # V2 错题归因清单（31/63）
│  ├─ v2_1_badcases.md            # V2.1 错题归因清单（19/63）
│  ├─ v3_badcases.md              # V3a 错题归因清单（14/63，含召回判例）
│  └─ cascade_ablation.md         # L1 关思考全量评测与 L1→L2→L3 级联税研究报告
├─ data/
│  └─ metadata_template.csv       # Git 仅追踪模板；样本音视频、DB 与标注文件均被忽略
└─ app/                           # 后续可视化展示预留
```

- `data/`：Git 仅追踪 `data/metadata_template.csv`；其余音视频、关键帧、ASR、`governance.db`、标注 CSV 与看板 HTML 均由 `.gitignore` 严格忽略，采用本地 / 网盘冷备份。

## 核心架构与 `V1 → V3b` 全链路迭代结果

### 1. 冻结评测集（N = 63，盲标校验并冻结）

- **双 0 洁净样本（38 条，60.32%）**：`normal` 19 条（30.16%）+ `hard_negative` 19 条（30.16%）
- **违规样本（25 条，39.68%）**：`violation_clickbait` 10 条（15.87%）+ `violation_ai_slop` 8 条（12.70%）+ `violation_both` 7 条（11.11%），其中 `gt_clickbait=1` 共 17 条、`gt_ai_slop=1` 共 15 条

### 2. 五阶段全量评测总览（控制变量：同 63 条、`deepseek-flash`、`temperature=0.1`）

| 指标 | V1 (`v1_baseline`) | V2 (`v2_dual_skill`) | V2.1 (`v2_1_single_cot`) | **V3a (`v3_rag_cot`)** | **V3b（含双信号分流）** |
| :--- | :---: | :---: | :---: | :---: | :---: |
| **策略架构** | 规范直译基线 | 两段串行盲审 | 单阶段双轨 CoT | 冻结基座 + 去噪 IDF 动态 RAG | V3a + `pred_block AND conf<0.85` 转审 |
| **Exact Match** | 73.02% (46/63) | 50.79% (32/63) | 69.84% (44/63) | **77.78% (49/63)** | **89.58% (43/48)**\* |
| **clickbait P/R/F1 (%)** | 68.75 / 64.71 / 66.67 | 47.06 / 94.12 / 62.75 | 61.90 / 76.47 / 68.42 | **73.68 / 82.35 / 77.78** | **87.50 / 77.78 / 82.35**\* |
| **ai_slop P/R/F1 (%)** | 70.59 / 80.00 / 75.00 | 45.45 / 66.67 / 54.05 | 65.00 / 86.67 / 74.29 | 68.75 / 73.33 / 70.97 | **87.50 / 77.78 / 82.35**\* |
| **人工复核率 (/63)** | 0.00% (0/63) | 0.00% (0/63) | 0.00% (0/63) | 0.00% (0/63) | **23.81% (15/63)** |
| **机审直拦误杀率 (/38)** | 13.16% (5/38) | 50.00% (19/38) | 26.32% (10/38) | **13.16% (5/38)** | **2.63% (1/38)** |
| └ `normal` 直拦误杀 (/19) | 21.05% (4/19) | 52.63% (10/19) | 26.32% (5/19) | 15.79% (3/19) | **5.26% (1/19)** |
| └ `hard_negative` 直拦误杀 (/19) | 5.26% (1/19) | 47.37% (9/19) | 26.32% (5/19) | 10.53% (2/19) | **0.00% (0/19)** |
| **机审直放漏检率 (/25)** | 16.00% (4/25) | 8.00% (2/25) | 12.00% (3/25) | **12.00% (3/25)** | **12.00% (3/25)** |
| **平均耗时 / P50 (ms)** | 7,239 / 4,987 | 15,338 / 14,031 | 7,338 / 5,287 | 15,650 / 9,412 | 15,650 / 9,412 |
| **输入缓存命中率** | 25.81% | 46.13% | 37.60% | 36.15% | 36.15% |
| **单条均输出 / 思考 Token** | 1,128 / 1,031 | 3,185 / 2,558 | 1,618 / 1,405 | 2,319 / 2,095 | 2,319 / 2,095 |
| **千条折算成本 (CNY)**\*\* | ¥7.72 | ¥15.89 | ¥8.92 | **¥11.82** | **¥11.82** |

- \* V3b 的 Exact Match 与 P/R/F1 按机审直判池（48 条）计算；直拦误杀率与直放漏检率仍以全量 38 条双 0 / 25 条违规为分母，仅计未转审样本。
- \*\* 成本账本默认按阶梯假设单价核算（未命中输入 ¥2.0 / 1M，命中缓存输入 ¥0.2 / 1M，输出含思考 ¥3.0 / 1M），可通过 `scripts/analyze_roi.py` 参数按实际账单微调。

### 3. 关键迭代与消融发现

1. **V2 踩坑 → V2.1 反转**：两段式串行盲审因中间离散枚举丢失视觉语义，误杀率飙升至 50% 且成本翻倍；切回单阶段多模态结构化 CoT（V2.1）后，耗时与成本回归 V1 水平且双轨召回显著提升。
2. **动态 RAG vs 静态全量缓存消融（10 条痛点门禁）**：将 14 条判例全量静态前置虽将前缀缓存命中率推至 58.62%，但引发“宽容度串扰 + 思考链膨胀（均 4,266 tokens）”，违规拦截从 4/4 跌至 2/4；改用**垂类停用词清洗 + 平滑 IDF + 低分截断动态 RAG（V3a）**后，全量 Exact Match 跃升至 **77.78%**、`clickbait F1` 达 **77.78%（+11.11% vs V1）**、误杀较 V2.1 腰斩。
3. **V3b 双信号人审分流**：以 `pred_block AND (conf < 0.85)` 仅转审 23.81%（15/63）灰区样本，即可将直拦误杀压至 **2.63%（< 5% 治理红线）**、`hard_negative` 误杀清零（0/19），机审直判 Exact Match 达 **89.58%**。
4. **63 条全量 L1 关思考与 `L1→L2→L3` 三级级联实证（“级联税”发现）**：
   - **纯 L1（`v3_l1_nothink`，`reasoning_tokens = 0`）**：全量 Exact Match 达 **76.19%（48/63，高于 V1 基线 +3.17pp）**、均耗时 **`1,397 ms`**（P95 `1,965 ms`，较 V3a 提速 **11.2x**）、缓存命中率 **48.39%**、千条成本仅 **¥4.63**（较 V1 省 40.08%，较 V3a 省 60.84%）；在 `l1_conf >= 0.90` 的 46.0%（29/63）样本上实现 **0 误杀、0 漏放**，但 `0.85–0.89` 区间存在高置信压缩（28 条样本占 6/7 误杀与 4/6 漏放）。
   - **两级与三级级联亮点**：`T2-3`（`l1_conf < 0.90` 升级 L2）创全项目纯机审最高 **Exact Match `79.37%`（50/63）**；`T3-2`（`L2(<0.90) → L3(l2_blk & <0.85)`）以 **20.63%（13/63）人审率**（较 V3b 省 3.18pp 人工）达到 **90.00%（45/50）直判 ExactMatch** 与 **2.63%（1/38）直拦误杀**，均耗时 `13,953 ms`（快于 V3b 10.8%）。
   - **“级联税（Cascade Tax）”根因**：同构模型+全量 6 图下，L1 固定入场费（¥4.63）已占纯 L2 总成本 39.2%，叠加 54% 升级流量几乎囊括 L2 全部重尾思考开销，导致 `T2-3/T3-2` 累加成本（¥12.83）反超纯 L2（¥11.82）+8.58%，从而证实下一代级联必须通过 **L1 异构输入降维（如单封面+文本）+ L2 思考熔断** 才能消除级联税。

错题归因与级联消融报告见：[docs/v1_badcases.md](docs/v1_badcases.md)、[docs/v2_badcases.md](docs/v2_badcases.md)、[docs/v2_1_badcases.md](docs/v2_1_badcases.md)、[docs/v3_badcases.md](docs/v3_badcases.md)、[docs/cascade_ablation.md](docs/cascade_ablation.md)。

## 环境配置与运行方式

### 前置条件与依赖

- Python >= 3.10，`ffmpeg` / `ffprobe` 已安装并在 `PATH` 中可用。
- Windows PowerShell 下直接使用 `.venv\Scripts\` 可执行文件，无需修改执行策略：

```powershell
python -m venv .venv
.\.venv\Scripts\pip.exe install -r requirements.txt
```

`requirements.txt` 仅含 5 个显式直接依赖：`openai`、`python-dotenv`、`pandas`、`pillow`、`yt-dlp`。

### 环境变量

复制模板并填入 `API_KEY`、`BASE_URL`、`MODEL_NAME`：

```powershell
Copy-Item .env.example .env
```

`.env`、`cookies.txt` 与所有样本数据均已加入 `.gitignore`，严禁提交或外传。

### 主要流水线命令

```powershell
# 1）建库、采集、质检、抽帧、ASR 清洗入库
.\.venv\Scripts\python.exe scripts\init_db.py
.\.venv\Scripts\python.exe scripts\audit_dataset.py
.\.venv\Scripts\python.exe scripts\extract_frames.py
.\.venv\Scripts\python.exe scripts\ingest_data.py

# 2）盲标看板、GT 回写校验与数据集冻结
.\.venv\Scripts\python.exe scripts\build_labeling_board.py
.\.venv\Scripts\python.exe scripts\import_gt.py
.\.venv\Scripts\python.exe scripts\freeze_dataset.py

# 3）多版本评测（均支持断点续跑，--force 可覆盖重跑）
.\.venv\Scripts\python.exe scripts\eval_v1.py --run-id v1_baseline
.\.venv\Scripts\python.exe scripts\eval_v2.py --run-id v2_dual_skill
.\.venv\Scripts\python.exe scripts\eval_v2_1.py --run-id v2_1_single_cot
.\.venv\Scripts\python.exe scripts\eval_v3.py --mode dynamic_rag --run-id v3_rag_cot
.\.venv\Scripts\python.exe scripts\eval_v3.py --mode dynamic_rag --no-thinking --run-id v3_l1_nothink

# 4）指标核算、版本对比、V3b 分流 Pareto、ROI 成本账本与三级级联分析（全为纯本地只读）
.\.venv\Scripts\python.exe scripts\calc_metrics.py --run-id v3_rag_cot
.\.venv\Scripts\python.exe scripts\compare_runs.py --base v1_baseline --target v3_rag_cot
.\.venv\Scripts\python.exe scripts\eval_v3_routing.py --run-id v3_rag_cot
.\.venv\Scripts\python.exe scripts\analyze_roi.py --ablation-target v3_ablation_nothink
.\.venv\Scripts\python.exe scripts\eval_cascade.py
```
