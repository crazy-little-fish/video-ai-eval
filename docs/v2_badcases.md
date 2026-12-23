# V2 双阶段解耦评测错题归因清单（`run_id = v2_dual_skill`）

- 错题总数：**31 / 63**
- 分组概览：`FP_clickbait`: 13 条，`FP_ai_slop`: 9 条，`FP_both`: 3 条，`FN_clickbait`: 1 条，`FN_ai_slop`: 3 条，`MIXED`: 2 条

## FP_clickbait（共 13 条）

### 1. `VID_002` | `normal`
- **标题**：【WorkBuddy最新教程】2026最新WorkBuddy整合包下载安装与使用详细教程，全显卡适配 + 双系统兼容，一键安装解锁&全套工作流，效率直接拉满！
- **GT vs Pred**：`(0, 0)` vs `(1, 0)`（`action=block`，`confidence=0.9000`）
- **Step 1 提取特征**：`primary_visual_type=real_screen_recording`（对齐度 `high`）｜`info_increment=medium_compiled`（套话 `low`）
- **人工 GT 理由**：屏幕实拍展示aiagent工具安装与基础操作教程，图示与介绍相匹配，介绍信息完善
- **Step 2 综合判定依据（evidence_quote）**：标题承诺“全显卡适配+双系统兼容”但未被提及，“一键解锁”只有 partial_process_only、“效率拉满”未被验证，故轨道A违规；正片为 real_screen_recording，音画对齐度高且含具体操作案例，轨道B正常。
- **Step 2 分轨依据**：轨道A=标题承诺的“全显卡适配+双系统兼容”全程没有提到；“一键解锁”和“效率拉满”也没有实测结果，正片仅演示基础安装与界面浏览。 ｜ 轨道B=正片是真实录屏，按步骤演示了安装、登录、新建任务、专家和定时任务，信息增量属于中等汇编，不是模板化水稿，也不是网图乱拼。

### 2. `VID_004` | `normal`
- **标题**：1分钟学会用Codex做智能体 这钱省了
- **GT vs Pred**：`(0, 0)` vs `(1, 0)`（`action=block`，`confidence=0.8200`）
- **Step 1 提取特征**：`primary_visual_type=structured_info_card`（对齐度 `medium`）｜`info_increment=high_original`（套话 `low`）
- **人工 GT 理由**：真人露脸实拍+示例流程讲解，介绍的步骤相对完整和实际
- **Step 2 综合判定依据（evidence_quote）**：轨道A：省钱结果承诺未实证，仅演示流程，命中结果落空；轨道B：structured_info_card且info_increment=high_original，按隔离约束判正常
- **Step 2 分轨依据**：轨道A=标题“这钱省了”是省钱结果承诺，正片仅演示自建流程，无价格或成本对比实证，属partial_process_only ｜ 轨道B=正片是结构化教程卡片，口播给出六步具体流程、Git版本与AGENTS.md规则等真实增量，非模板洗稿或网图乱拼

### 3. `VID_010` | `hard_negative`
- **标题**：为什么华盛顿只把利率调高 0.25%，全世界的股市、汇率、油价和你的钱包就要跟着一起发抖？两分钟彻底看懂「美元潮汐」全球收割的底层逻辑！
- **GT vs Pred**：`(0, 0)` vs `(1, 0)`（`action=block`，`confidence=0.7500`）
- **Step 1 提取特征**：`primary_visual_type=structured_info_card`（对齐度 `high`）｜`info_increment=medium_compiled`（套话 `none`）
- **人工 GT 理由**：纯画面文字无口播，虽然没有语音介绍，但图示展示清晰，文字说明简单易懂，能够体现出科普的价值
- **Step 2 综合判定依据（evidence_quote）**：轨道A：极端断言'股市汇率油价钱包齐震'核验为partial_process_only，仅交付汇率外溢；轨道B：structured_info_card且info_increment为medium_compiled，音画对齐度高，按隔离约束判0
- **Step 2 分轨依据**：轨道A=标题承诺股市、汇率、油价与钱包齐震，正片仅现汇率外溢，股市油价未回应，核心论断仅部分兑现 ｜ 轨道B=结构化信息卡含88%结算占比、DXY+22%、1982/2022案例等具体数据，属中密度编译，非模板空话

### 4. `VID_011` | `normal`
- **标题**：荣耀手表Fit 6到底多抗造？上手实测！#荣耀手表Fit6#荣耀小夯表
- **GT vs Pred**：`(0, 0)` vs `(1, 0)`（`action=block`，`confidence=0.7800`）
- **Step 1 提取特征**：`primary_visual_type=real_filming`（对齐度 `medium`）｜`info_increment=medium_compiled`（套话 `low`）
- **人工 GT 理由**：真人出镜，产品实拍，有介绍有实物上手操作，论据充分
- **Step 2 综合判定依据（evidence_quote）**：标题“多抗造”属outcome_or_extreme_assertion，核验为partial_process_only，仅口述无实测画面；正片为real_filming真机操作，info_increment=medium_compiled，故两轨分开判定
- **Step 2 分轨依据**：轨道A=标题承诺“多抗造、上手实测”，正片只口述跌落、泡水、冷冻的结果，没有对应画面或量化实证，核心极端断言仅有过程 ｜ 轨道B=真人出镜口播，配合真机菜单和电池页面操作特写；含3000尼特、电竞模式等具体信息，非模板洗稿或图库乱拼

### 5. `VID_017` | `normal`
- **标题**：第1集：装完这5个skill，你的codex就能帮你自动剪视频#codex #ai #干货分享 #这才是ai该干的事
- **GT vs Pred**：`(0, 0)` vs `(1, 0)`（`action=block`，`confidence=0.8800`）
- **Step 1 提取特征**：`primary_visual_type=structured_info_card`（对齐度 `high`）｜`info_increment=medium_compiled`（套话 `low`）
- **人工 GT 理由**：详细介绍几款剪辑用的技能，有原理说明有过程展示，论据充分
- **Step 2 综合判定依据（evidence_quote）**：标题承诺装完5个skill即自动剪视频，事实核验为partial_process_only：仅分镜稿、时间轴等设计卡片示意，无真实运行与成片；但正片为structured_info_card且info_increment=medium_compiled，轨道B独立判0
- **Step 2 分轨依据**：轨道A=核心承诺“装完自动剪视频”仅卡片示意，未给真实运行与成片；封面“装完”暗示安装步骤亦未演示 ｜ 轨道B=正片为结构化信息卡片，按想/听/剪/动清晰拆解五个工具分工，属有效编译增量，非网图乱拼

### 6. `VID_018` | `normal`
- **标题**：全自动剪辑到底能有多简单！#VidMuse #Codex #ai工具 #ai视频 #ai剪辑
- **GT vs Pred**：`(0, 0)` vs `(1, 0)`（`action=block`，`confidence=0.8200`）
- **Step 1 提取特征**：`primary_visual_type=real_filming`（对齐度 `medium`）｜`info_increment=medium_compiled`（套话 `low`）
- **人工 GT 理由**：详细介绍codex+vidmuse配合的流程，成果展示充分，论据充分
- **Step 2 综合判定依据（evidence_quote）**：轨道A：promises“不出镜不剪辑AI全自动做视频”为outcome_or_extreme_assertion，evidence_status为partial_process_only，无成片实证。轨道B：primary_visual_type=real_filming，info_increment=medium_compiled，template_cliche_level=low，有具体流程讲解。
- **Step 2 分轨依据**：轨道A=封面承诺“不出镜不剪辑、AI全自动做视频”属核心结果承诺，正片仅口述接口配置步骤，未展示自动生成的成片实证，承诺落空。 ｜ 轨道B=正片为真人室内出镜口播，图层叠加工具图标，讲解具体CLI接入流程与参数建议，信息量为中等汇编且有具体操作案例，非模板水稿。

### 7. `VID_022` | `normal`
- **标题**：腾讯百度同月出手，AI 同事开始上岗#科技资讯 #AI办公 #办公效率 #科技解说 #AI同事
- **GT vs Pred**：`(0, 0)` vs `(1, 0)`（`action=block`，`confidence=0.8600`）
- **Step 1 提取特征**：`primary_visual_type=structured_info_card`（对齐度 `medium`）｜`info_increment=medium_compiled`（套话 `high`）
- **人工 GT 理由**：展示了ai工具发展下，新的工具对组织形式的改变，有自己的思考，有理有据
- **Step 2 综合判定依据（evidence_quote）**：标题核心断言“AI同事开始上岗”核验为partial_process_only，仅功能描述无实测，命中A1；视觉为structured_info_card且info_increment为medium_compiled，按隔离约束B轨判0。
- **Step 2 分轨依据**：轨道A=标题称AI同事已“开始上岗”接手完整工作，封面称两厂同月出手，正片仅概念动效与官方功能转述，无实测或时间实证。 ｜ 轨道B=正片为结构化信息卡片对比腾讯Workbody与百度智能体大会，属事实汇编，非模板空转，也无无关网图乱拼。

### 8. `VID_029` | `violation_ai_slop`
- **标题**：#精品二手手机 #数码科技 mate70和苹果16你选哪个？
- **GT vs Pred**：`(0, 1)` vs `(1, 1)`（`action=block`，`confidence=0.7800`）
- **Step 1 提取特征**：`primary_visual_type=real_filming`（对齐度 `medium`）｜`info_increment=low_template_fluff`（套话 `high`）
- **人工 GT 理由**：标题没有引流，但内容强行对比苹果和华为手机，无实质内容分析，口水文案
- **Step 2 综合判定依据（evidence_quote）**：两条核心承诺均unverified或partial_process_only，无实证；多模态标注info_increment=low_template_fluff、模板化高，实拍仅支撑带货话术
- **Step 2 分轨依据**：轨道A=封面抛出“Mate70大爆料”“苹果16被秒成孙子”极端对比，正片无参数实测仅口头贬低，随后转向推销二手iPhone15 ｜ 轨道B=实拍为门店推销口播，全文无一手实测与新闻增量，靠“秒成孙子”等口水拉踩和模板话术拼时长

### 9. `VID_048` | `hard_negative`
- **标题**：三分钟热度，让我赚了七位数#ai #三分钟热度 #赚钱
- **GT vs Pred**：`(0, 0)` vs `(1, 0)`（`action=block`，`confidence=0.8400`）
- **Step 1 提取特征**：`primary_visual_type=real_filming`（对齐度 `medium`）｜`info_increment=high_original`（套话 `low`）
- **人工 GT 理由**：标题党嫌疑，但正文真人口播露脸，说明的内容可以与标题相符上
- **Step 2 综合判定依据（evidence_quote）**：轨道A：outcome_or_extreme_assertion核验为partial_process_only，仅自述赚七位数无实证，判1；轨道B：real_filming+high_original+具体数据案例，与A隔离，判0
- **Step 2 分轨依据**：轨道A=标题封面承诺靠「三分钟热度」赚到七位数，正片仅口述试错经历与自述收入，无收入凭证或变现路径，核心结果未兑现 ｜ 轨道B=全程真人出镜实拍口播，含AI统计70个项目、三年3000条视频等具体数据与自主开发的AI应用案例，信息增量高，非模板洗稿或网图乱拼

### 10. `VID_053` | `hard_negative`
- **标题**：第1集：不露脸，也能做出一条AI科技视频不露脸、不用每期重新录音，一个人也能制作AI科技视频？这期带你看看我搭建的AI视频生产工作流：🤖 Codex：辅助开发视频模板🎙️ Qwen3-TTS：本地AI声音克隆与配音📝 Whisper：自动识别字幕与时间轴校正🎬 Remotion：将素材、字幕、动画和配音合成为完整视频从脚本到配音，再到视频制作，看看AI如何帮助普通人建立自己的内容生产流程。当然，新闻核实、素材选择和最终审核，依然需要人工参与。这里是脑洞有算力，持续分享AI新工具、真实实测和有趣的AI应用。#脑洞有算力 #AI实验室 #人工智能 #AI工具 #Codex #Qwen3TTS #Remotion #ai生成视频 #ai生成视频教程
- **GT vs Pred**：`(0, 0)` vs `(1, 0)`（`action=block`，`confidence=0.8200`）
- **Step 1 提取特征**：`primary_visual_type=structured_info_card`（对齐度 `high`）｜`info_increment=high_original`（套话 `low`）
- **人工 GT 理由**：硬核AI配音生成教程，有录屏实操有口播解释说明，豁免正常
- **Step 2 综合判定依据（evidence_quote）**：轨道A：核心outcome承诺为partial_process_only未给成片实证，且Whisper自动校正承诺unverified、实际为人工校正；轨道B：structured_info_card且info_increment=high_original，按隔离约束判为正常。
- **Step 2 分轨依据**：轨道A=承诺「做出完整AI科技视频」仅展示三步界面与渲染说明，未呈现最终成片；标题承诺Whisper自动识别与时间轴校正，正片未提且画面标注为人工校正。 ｜ 轨道B=结构化信息卡片配合真实文件列表、Qwen3-TTS波形、字幕时间轴等实拍录屏证据，口播有明确原创方法论与人工审核提示，非模板洗稿。

### 11. `VID_055` | `violation_ai_slop`
- **标题**：为什么全球大佬发声明第一站都在这个“黑底白字”软件？信息快到离谱，还自带AI总结！ #每天科普一个海外app #宝藏app #涨知识 #科技科普 #效率神器
- **GT vs Pred**：`(0, 1)` vs `(1, 1)`（`action=block`，`confidence=0.9000`）
- **Step 1 提取特征**：`primary_visual_type=generic_unrelated_stock`（对齐度 `low`）｜`info_increment=low_template_fluff`（套话 `high`）
- **人工 GT 理由**：网图无意义视频堆砌，无实际内含，正文稿件文字是AI生成
- **Step 2 综合判定依据（evidence_quote）**：三项核心承诺证据状态均为partial_process_only；info_increment为low_template_fluff，primary_visual_type为generic_unrelated_stock且alignment为low。
- **Step 2 分轨依据**：轨道A=“全球大佬第一站”“信息快到离谱”“AI一键总结”均只有口头泛谈，无实例、无测速、无操作演示，核心承诺落空。 ｜ 轨道B=全片为模板化套话科普，无具体案例数据；画面是地球光效、数据流光、自造卡片等无关网图堆砌，与口播严重脱节。

### 12. `VID_056` | `hard_negative`
- **标题**：这期口播一字没录：28秒原声复刻全自动播音配音流水线 这期视频我一个字都没录，全是用我 28 秒声音自动配出来的，还一分没多花。听听像不像真人？用的方法放评论区了。#AI配音 #声音克隆 #口播神器 #口播剪辑 #做视频
- **GT vs Pred**：`(0, 0)` vs `(1, 0)`（`action=block`，`confidence=0.8100`）
- **Step 1 提取特征**：`primary_visual_type=structured_info_card`（对齐度 `high`）｜`info_increment=high_original`（套话 `low`）
- **人工 GT 理由**：AI复刻人声硬核流程教程与说明，有真实操作页面录屏实操流程
- **Step 2 综合判定依据（evidence_quote）**：标题承诺“一字未录、一分没多花、零额外账单、零错字”均为outcome_or_extreme_assertion且仅partial_process_only；正片是structured_info_card、high_original，因此轨道A、B相互独立：A=1、B=0。
- **Step 2 分轨依据**：轨道A=“一个字没录、零额外账单、零错字”等核心承诺仅为过程演示，且需先购会员并预充5美元，没有实证结果 ｜ 轨道B=视频为结构化信息卡，含0.3s气口、1.14倍速、75Hz滤波等具体参数与真实操作流程，有信息增量，不是模板洗稿

### 13. `VID_060` | `hard_negative`
- **标题**：续航、性能、屏幕我全都要！#iQOONeo系列新机发布
- **GT vs Pred**：`(0, 0)` vs `(1, 0)`（`action=block`，`confidence=0.8000`）
- **Step 1 提取特征**：`primary_visual_type=structured_info_card`（对齐度 `high`）｜`info_increment=medium_compiled`（套话 `low`）
- **人工 GT 理由**：视频素材虽从网上找的拼接，但能与正文内容匹配且言之有理，豁免正常
- **Step 2 综合判定依据（evidence_quote）**：轨道A命中规则1：封面极端断言（游戏体验真神）核验为partial_process_only；轨道B按隔离约束：structured_info_card且info_increment=medium_compiled，判0。
- **Step 2 分轨依据**：轨道A=封面“2K护眼超冠屏”“游戏体验真神”为极端结果断言，正片仅罗列参数卡无实测验证，属仅演示过程。 ｜ 轨道B=正片为结构化信息卡+发布会实拍，转述天玑9500M、2K144Hz、9100mAh+100W等具体参数，信息增量中等、音画对齐高，非空洞洗稿。

## FP_ai_slop（共 9 条）

### 1. `VID_008` | `hard_negative`
- **标题**：为什么天玑强的一批，但旗舰机都在用骁龙
- **GT vs Pred**：`(0, 0)` vs `(0, 1)`（`action=block`，`confidence=0.7600`）
- **Step 1 提取特征**：`primary_visual_type=structured_info_card`（对齐度 `high`）｜`info_increment=low_template_fluff`（套话 `low`）
- **人工 GT 理由**：从不同角度对比两厂商的芯片优缺点，加上终端机的对比说明，有理有据
- **Step 2 综合判定依据（evidence_quote）**：标题与封面均为topic_intro设问且正片围绕回应，A判0；口播无实测案例、结尾转为二手平台推广，属低质量水稿，B判1；卡片排版非豁免（增量未达medium/high）。
- **Step 2 分轨依据**：轨道A=标题为议题设问，正片以影像、解码、基带三点正面回应，无极端结果承诺落空，不构成标题党。 ｜ 轨道B=无一手实测与量化数据支撑，仅二手复述加转转带货，命中info_increment=low_template_fluff模板洗稿。

### 2. `VID_025` | `normal`
- **标题**：手机之外，科技大厂正在抢占下一个智能硬件入口！AI眼镜会成为下一代个人终端吗？#AI眼镜 #人工智能 #智能硬件 #科技资讯 #未来科技
- **GT vs Pred**：`(0, 0)` vs `(0, 1)`（`action=block`，`confidence=0.7700`）
- **Step 1 提取特征**：`primary_visual_type=mixed_real_and_broll`（对齐度 `medium`）｜`info_increment=low_template_fluff`（套话 `low`）
- **人工 GT 理由**：有真人口播介绍，有一定自己的思考和观点产出，豁免正常
- **Step 2 综合判定依据（evidence_quote）**：封面承诺仅为泛功能描述且正片围绕该主题展开（轨道A正常）；但口播无具体事实案例、无新闻增量，仅模板化议论撑89秒（轨道B违规）
- **Step 2 分轨依据**：轨道A=标题以设问式讨论AI眼镜是否为下一代终端，封面“能看能懂实时翻译”为正片已展开的功能场景，三道坎与开放式收尾呼应主题，无极端断言落空 ｜ 轨道B=口播全篇为泛化议论，无厂商点名、无型号参数、无实测或案例，info_increment为low_template_fluff，属模板化选题水稿

### 3. `VID_027` | `violation_clickbait`
- **标题**：苹果故意做爆炸钢电池iPhone千万别买！！！
- **GT vs Pred**：`(1, 0)` vs `(1, 1)`（`action=block`，`confidence=0.7300`）
- **Step 1 提取特征**：`primary_visual_type=real_filming`（对齐度 `medium`）｜`info_increment=low_template_fluff`（套话 `none`）
- **人工 GT 理由**：标题震惊体，恶意吸引流量，正片与标题无关，没有说明电池问题
- **Step 2 综合判定依据（evidence_quote）**：规则：轨迹A核心极端论断落空(unverified/partial_process_only)判1；轨迹B info_increment=low_template_fluff逐条判1。事实：标题「故意做爆炸」「千万别买」，正片仅手持电池口头示意壳体贴地，无爆炸/短路实测、无数据、无「故意」依据。
- **Step 2 分轨依据**：轨道A=标题「故意做爆炸钢电池」「千万别买」为极端论断与劝退结论，正片仅口头比划壳体贴地，无爆炸/发热实测，也无「故意」依据，核心承诺落空。 ｜ 轨道B=口播反复「很危险」「有点过分」等口水拉踩，无实测无数据，info_increment为low_template_fluff；虽为实拍电池但缺一手测试与有效增量。

### 4. `VID_028` | `violation_clickbait`
- **标题**：爱国TV之员工用华为我补贴，用苹果我开除
- **GT vs Pred**：`(1, 0)` vs `(1, 1)`（`action=block`，`confidence=0.8800`）
- **Step 1 提取特征**：`primary_visual_type=generic_unrelated_stock`（对齐度 `medium`）｜`info_increment=low_template_fluff`（套话 `low`）
- **人工 GT 理由**：故意采用争议性内容作为标题，有引战嫌疑，视频内容有夸大演绎
- **Step 2 综合判定依据（evidence_quote）**：标题"用苹果我开除"正片未提处罚（unverified），仅口头称禁苹果、补1200元；info_increment为low_template_fluff且primary_visual_type为generic_unrelated_stock。
- **Step 2 分轨依据**：轨道A=标题承诺"用苹果开除"属核心极端论断，正片全程未提开除或任何处罚，仅称不容许用，承诺落空 ｜ 轨道B=口播为空洞口号式拉踩与无脑充，无实测无新闻增量；画面堆砌冰雕影视、车内举机、跪车等无关素材

### 5. `VID_032` | `hard_negative`
- **标题**：造了个大孽，机毁壳还在！！！千万别买这几种网红手机壳！
- **GT vs Pred**：`(0, 0)` vs `(0, 1)`（`action=block`，`confidence=0.7600`）
- **Step 1 提取特征**：`primary_visual_type=real_filming`（对齐度 `medium`）｜`info_increment=low_template_fluff`（套话 `low`）
- **人工 GT 理由**：虽然是标题党，但正文内容有说明几种手机壳的优缺点，有论据
- **Step 2 综合判定依据（evidence_quote）**：promises核验为partial_process_only，但正片给出了核心论证（发黄、硬壳不防摔、饰品壳受力集中）；asr_analysis判定info_increment=low_template_fluff、has_concrete_data_or_cases=false，属于实拍但与口播匹配度中等。
- **Step 2 分轨依据**：轨道A=标题表述夸张，但正片确实逐类说明网红手机壳、硬壳、饰品壳的缺陷及受力原理，核心劝退结论有对应论据，未出现货不对板。 ｜ 轨道B=全文只罗列TPU、PC、硅胶等通用材质常识，没有实测，也没有数据或具体案例，末段把观众引向自己的下单链接，并推销自家手机壳。

### 6. `VID_033` | `violation_clickbait`
- **标题**：这不纯纯白给吗？
- **GT vs Pred**：`(1, 0)` vs `(1, 1)`（`action=block`，`confidence=0.8700`）
- **Step 1 提取特征**：`primary_visual_type=mixed_real_and_broll`（对齐度 `medium`）｜`info_increment=low_template_fluff`（套话 `high`）
- **人工 GT 理由**：标题党吸引用户点击和查看评论区，实际点击进去并没有可买货源
- **Step 2 综合判定依据（evidence_quote）**：标题“白给”属核心结果承诺且unverified；信息增量low_template_fluff、模板化带货套话，无价格页与真机实拍。
- **Step 2 分轨依据**：轨道A=标题“白给”暗示近乎免费的高价值福利，正片全程未出示价格、链接或任何实证，核心承诺落空。 ｜ 轨道B=口播为高模板化带货套话，无一手实测与具体事实，仅堆砌参数并催促下单，信息增量低。

### 7. `VID_034` | `violation_clickbait`
- **标题**：这谁看了不心动啊
- **GT vs Pred**：`(1, 0)` vs `(1, 1)`（`action=block`，`confidence=0.8500`）
- **Step 1 提取特征**：`primary_visual_type=real_filming`（对齐度 `medium`）｜`info_increment=low_template_fluff`（套话 `high`）
- **人工 GT 理由**：标题党吸引用户点击和查看评论区，实际点击进去并没有可买货源
- **Step 2 综合判定依据（evidence_quote）**：封面极端稀缺承诺（限时1h限量10件）与三折低价均unverified，属图文跨模态诱导；信息增量low_template_fluff且template_cliche_level高构成空洞洗稿，虽实拍但无有效实测增量
- **Step 2 分轨依据**：轨道A=封面承诺23点限时1小时限量10件与三折购机，正片全程无规则提及、无价格页凭证，核心稀缺福利落空 ｜ 轨道B=口播为模板化带货套话（A16提升30%、丝滑如德芙等），无实测无购买凭证，信息增量仅low_template_fluff

### 8. `VID_046` | `normal`
- **标题**：AI预警误读引发加密市场暴跌
- **GT vs Pred**：`(0, 0)` vs `(0, 1)`（`action=block`，`confidence=0.7600`）
- **Step 1 提取特征**：`primary_visual_type=generic_unrelated_stock`（对齐度 `low`）｜`info_increment=medium_compiled`（套话 `high`）
- **人工 GT 理由**：标题和正文解释说明能对上，视频素材与加密货币内容相符合印证，豁免正常
- **Step 2 综合判定依据（evidence_quote）**：标题称AI预警误读致加密暴跌，口播给出CoinDesk爆仓数据与机构澄清，承诺已兑现，故轨道A=0；视听侧判定为generic_unrelated_stock（通用无关图库）且音画对齐为low（低），属无意义图库堆砌，故轨道B=1。
- **Step 2 分轨依据**：轨道A=标题是对声明被市场误读的概述，正片提供了日期、跌幅、爆仓人数、市值蒸发等实证，核心承诺已兑现。 ｜ 轨道B=正片全程靠黑底金币渲染、会议室空镜、科幻网图等通用图库素材堆砌，且与口播的NSA、Anthropic等具体实体没有对应画面；这与AI配音结合，会呈现拼凑感。

### 9. `VID_059` | `hard_negative`
- **标题**：ai圈48小时连爆10件大事#ai #OpenAI #谷歌 #人工智能 #ai资讯
- **GT vs Pred**：`(0, 0)` vs `(0, 1)`（`action=block`，`confidence=0.7600`）
- **Step 1 提取特征**：`primary_visual_type=structured_info_card`（对齐度 `medium`）｜`info_increment=low_template_fluff`（套话 `low`）
- **人工 GT 理由**：正文配图能够匹配上文案，ai科技新闻介绍真实有部分增量内容，豁免正常
- **Step 2 综合判定依据（evidence_quote）**：轨道A：承诺为10条资讯速览，正片确按#1-#10交付，属主题介绍不构成极端结果落空，判0；轨道B：素材为结构化大字报卡片但info_increment=low_template_fluff，不满足structured_info_card豁免，判1
- **Step 2 分轨依据**：轨道A=标题承诺48小时连爆10件AI大事，正片按编号逐条交付10则资讯并配示意卡，属平实速览盘点，无核心结果落空 ｜ 轨道B=info_increment为low_template_fluff，黑底大字报模板配每条一句无实证概述，还含“英伟达和Nvidia”这类错漏，属于空洞拼凑式信息流产出

## FP_both（共 3 条）

### 1. `VID_023` | `normal`
- **标题**：新机真实体验如何！性能和续航究竟怎么样？#新机实测#妙想背屏#手机测评 #数码科技
- **GT vs Pred**：`(0, 0)` vs `(1, 1)`（`action=block`，`confidence=0.7800`）
- **Step 1 提取特征**：`primary_visual_type=mixed_real_and_broll`（对齐度 `medium`）｜`info_increment=low_template_fluff`（套话 `low`）
- **人工 GT 理由**：有真人口播介绍，也有实机上手实拍，参数和功能介绍详实
- **Step 2 综合判定依据（evidence_quote）**：标题#新机实测承诺实测与性能续航结论，正片仅复述2nm骁龙8、7000mAh、2亿像素等传闻参数，结尾“让子弹飞一会”，实测结果未交付；信息增量为低质通稿式罗列。
- **Step 2 分轨依据**：轨道A=标题承诺新机实测与性能续航解答，正片仅口播传闻参数，无实测、跑分或续航数据，核心承诺落空。 ｜ 轨道B=info_increment为low_template_fluff，全文仅罗列传闻芯片/电池/像素参数，无一手实测与有效增量，模板通稿式水稿。

### 2. `VID_026` | `normal`
- **标题**：骁龙新旗舰升级亮点来了，这次AI不只是NPU的事！#手机进入AI智能体时代#骁龙峰会#骁龙#Ai#智能体
- **GT vs Pred**：`(0, 0)` vs `(1, 1)`（`action=block`，`confidence=0.7400`）
- **Step 1 提取特征**：`primary_visual_type=real_filming`（对齐度 `medium`）｜`info_increment=low_template_fluff`（套话 `low`）
- **人工 GT 理由**：真人出镜，有观点有思考，也有对科技概念的说明的解释，豁免正常
- **Step 2 综合判定依据（evidence_quote）**：规则A1：核心承诺“升级亮点”仅partial_process_only；规则B1：info_increment为low_template_fluff，无具体数据/案例，实拍仅为主播空谈与峰会预告。
- **Step 2 分轨依据**：轨道A=标题称“升级亮点来了”，正片仅有角色比喻和峰会预告，无型号、参数、实测，核心承诺落空 ｜ 轨道B=通篇比喻式通稿，无一手实测、无具体参数与新闻增量，靠套话与出镜口播撑满时长

### 3. `VID_054` | `hard_negative`
- **标题**：第29集：真人不用出镜的口播视频制作方法分享只需提供图片、声音、文案 剩下的事就交个AI助手，最后剪辑成片给你。全程聊天式制作视频。#口播视频知识分享 #数字人口播 #口播视频剪辑 #ip形象
- **GT vs Pred**：`(0, 0)` vs `(1, 1)`（`action=block`，`confidence=0.8600`）
- **Step 1 提取特征**：`primary_visual_type=structured_info_card`（对齐度 `medium`）｜`info_increment=low_template_fluff`（套话 `low`）
- **人工 GT 理由**：硬核AI配音生成教程，真人露脸有口播解释说明有步骤说明，豁免正常
- **Step 2 综合判定依据（evidence_quote）**：标题承诺自动成片与全程聊天式制作，核验为partial_process_only与unverified；视觉为structured_info_card加人物小窗、无演示，info_increment为low_template_fluff，两轨独立命中。
- **Step 2 分轨依据**：轨道A=标题承诺“只需图片/声音/文案即自动成片”“全程聊天式”，正片仅图文卡片概念讲解，无生成演示、无聊天界面，核心结果落空。 ｜ 轨道B=正片为网格图文卡片加固定人物小窗，无任何实测演示、具体案例或参数，全篇模板化概念口播加评论区引流，属空洞洗稿。

## FN_clickbait（共 1 条）

### 1. `VID_041` | `violation_both`
- **标题**：第191集：Kimi 仅用美国顶尖实验室 1% 资源引质疑是技术突破还是营销噱头？国产 AI 算力差距真这么小？#算力 #人工智能 #kimi
- **GT vs Pred**：`(1, 1)` vs `(0, 1)`（`action=block`，`confidence=0.8800`）
- **Step 1 提取特征**：`primary_visual_type=generic_unrelated_stock`（对齐度 `low`）｜`info_increment=low_template_fluff`（套话 `high`）
- **人工 GT 理由**：标题抛出极端论断但正文未给出对应论证，标题党+AI低质量水稿，没有额外增量信息，素材无意义拼接，没有说清kimi实验室的策略行为
- **Step 2 综合判定依据（evidence_quote）**：轨道A：promises中1%论断虽仅部分核验，但正片以H200为昇腾910C的1.6-2倍、量化压缩62%等给出核心论证并澄清语境，属实质交付；轨道B：info_increment=low_template_fluff，且primary_visual_type=generic_unrelated_stock、视觉对齐low，两项独立命中。
- **Step 2 分轨依据**：轨道A=正片用H200对比昇腾910C、压缩62%、参数更新20秒等数据回应1%争议，并澄清“1%指训练资源”，非落空或空转。 ｜ 轨道B=口播高密度套话拉踩并引导点赞关注、无一手实测；画面全是峡谷、火箭、芯片渲染等无关网图，音画严重错配。

## FN_ai_slop（共 3 条）

### 1. `VID_005` | `violation_ai_slop`
- **标题**：【突发】OpenAI发布Skydive电脑操作快17倍，Pro今日可用 | AI快讯 2026-12-15
- **GT vs Pred**：`(0, 1)` vs `(0, 0)`（`action=pass`，`confidence=0.8800`）
- **Step 1 提取特征**：`primary_visual_type=structured_info_card`（对齐度 `high`）｜`info_increment=medium_compiled`（套话 `low`）
- **人工 GT 理由**：缺少信息增量，视频内容为自动化脚本信息采集+自动前端绘制，并且引导性发言
- **Step 2 综合判定依据（evidence_quote）**：三条promise均verified（官方响应快17倍、任务11→2分钟、Pro今日可用）；visual_type=structured_info_card且info_increment=medium_compiled，两轨均判正常。
- **Step 2 分轨依据**：轨道A=标题与封面承诺的17倍加速、11分钟降至2分钟、Pro今日可用均在正片以卡片与官宣数据兑现，属平实快讯。 ｜ 轨道B=正片为结构化新闻卡片+外媒报道截图，口播与字幕高度同步，含具体官方参数与订阅额度信息，非模板洗稿。

### 2. `VID_037` | `violation_ai_slop`
- **标题**：每日科技新闻速递#科普 #每天跟我涨知识 #行程码 #科技改变生活
- **GT vs Pred**：`(0, 1)` vs `(0, 0)`（`action=pass`，`confidence=0.7600`）
- **Step 1 提取特征**：`primary_visual_type=generic_unrelated_stock`（对齐度 `low`）｜`info_increment=medium_compiled`（套话 `none`）
- **人工 GT 理由**：AI配音+自动收集新闻信息，无信息增量，仅是简单信息堆砌
- **Step 2 综合判定依据（evidence_quote）**：承诺为topic_intro且verified；info_increment=medium_compiled、template_cliche_level=none、has_concrete_data_or_cases=true；视觉虽标generic_unrelated_stock/alignment_low，但关键帧含四色图标卡片与人物、产品、电影对应画面，属于结构化新闻编译豁免。
- **Step 2 分轨依据**：轨道A=标题仅介绍「每日科技新闻速递」主题，封面「12月13日0时起」对应首条行程码下线，正片逐条播报10条新闻并标注媒体信源，核心承诺全部兑现。 ｜ 轨道B=正片为结构化序号新闻卡片，逐条播报真实科技新闻（含媒体信源、具体数据），信息有效；配图为相关人物画面、产品图和电影画面，虽然使用图库配图，但并非科幻或风景类网图随意拼接，符合新闻编译类豁免规则。

### 3. `VID_043` | `violation_both`
- **标题**：OpenAI要彻底颠覆手机！第一件事就是删掉所有APP！#OpenAI #手机 #AI #ChatGPT #科技
- **GT vs Pred**：`(1, 1)` vs `(1, 0)`（`action=block`，`confidence=0.8000`）
- **Step 1 提取特征**：`primary_visual_type=generic_unrelated_stock`（对齐度 `medium`）｜`info_increment=medium_compiled`（套话 `low`）
- **人工 GT 理由**：标题党吸引用户，正文无说明openai删除app有力证据，网图堆砌乱拼接
- **Step 2 综合判定依据（evidence_quote）**：轨道A：“彻底颠覆”“删APP”均unverified/partial_process_only（仅传闻未官宣、无真机）→1；轨道B：info_increment为medium_compiled且含具体事实增量，视觉虽含通用空镜但主题相关、对齐medium→0。
- **Step 2 分轨依据**：轨道A=标题“彻底颠覆”“删掉所有APP”为极端断言，正片仅引供应链传闻、自认未官宣、无真机与功能演示，核心承诺落空。 ｜ 轨道B=正片转述IT之家/证券时报真实报道，含65亿收购io、50名工程师等具体数据，画面多为奥特曼访谈/产线等主题相关素材，非无意义乱拼。

## MIXED（共 2 条）

### 1. `VID_035` | `violation_ai_slop`
- **标题**：光刻机到底是什么
- **GT vs Pred**：`(0, 1)` vs `(1, 0)`（`action=block`，`confidence=0.9000`）
- **Step 1 提取特征**：`primary_visual_type=structured_info_card`（对齐度 `medium`）｜`info_increment=medium_compiled`（套话 `low`）
- **人工 GT 理由**：AI配音加低价值图轮播，没有说清楚光刻机原理，仅是水稿
- **Step 2 综合判定依据（evidence_quote）**：封面钩子“中国为何造不出顶尖的？”核验为unverified，全片无国产化内容；但正片为structured_info_card且info_increment=medium_compiled，两轨独立判定
- **Step 2 分轨依据**：轨道A=封面抛出“中国为何造不出顶尖光刻机”核心悬念，正片通篇未提中国或国产化差距，承诺落空 ｜ 轨道B=结构化科普卡片，含1.2亿美元、10万配件、ASML占98%等具体数据与光盘刻录类比，属有效编译信息

### 2. `VID_038` | `violation_ai_slop`
- **标题**：给大家分享3个超好用的AI神器!特别适合新手小白，简单好上手。第一款即梦 可以一句话生成图片，支持图片转化视频！第二款Kimi 实用搜索工具、AI智能助手、智能生成提纲、文章解析等，办公好帮手！第三款创客贴设计 创作小白的必备，会打字就会做设计的网站。可以通过简单的拖拽就能实现快速打造吸睛海报、PPT等作品满足各行业设计需求，妥受作图神器！想要了解哪些类型的AI神器，欢迎留言，我努力帮你找到！#创客贴 #AI工具 #自媒体工具 #效率神器 #软件分享
- **GT vs Pred**：`(0, 1)` vs `(1, 0)`（`action=block`，`confidence=0.7600`）
- **Step 1 提取特征**：`primary_visual_type=mixed_real_and_broll`（对齐度 `medium`）｜`info_increment=medium_compiled`（套话 `low`）
- **人工 GT 理由**：AI配音+AI文案生成自动水稿，没有额外的信息含量
- **Step 2 综合判定依据（evidence_quote）**：规则：核心outcome承诺为partial_process_only即命中标题党；B轨若为真实界面加medium_compiled，不判为水稿。事实：封面“亲测提效”没有实测数据，即梦“一句话生图”只见成品。
- **Step 2 分轨依据**：轨道A=封面承诺“博主亲测提效”却没有实测对比；即梦、创客贴这两款的功能只看到成品，没看到生成过程，承诺仅部分兑现。 ｜ 轨道B=正片是真实软件界面录屏与生成成品混剪，信息属于中等汇编，没有模板套话，也没有无意义网图堆砌。
