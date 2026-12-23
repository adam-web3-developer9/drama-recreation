# Drama Recreation Skills Suite（短剧拉片精拆 · 爆款开头 · 复刻融合续写 · 上剧包装套装）

按短剧工业化生命周期拆分为 **3 个独立按需加载的专精 Skill**，共用统一的 `参考素材/` 与 `创作项目/` 标准工作区目录，彻底消除单次写作时的跨业务规则过载与注意力稀释：

| Skill 名称 | 职责边界 | 核心脚本 |
| --- | --- | --- |
| [`drama-breakdown`](skills/drama-breakdown/SKILL.md) | **输入拆解端**：视频/剧本拉片还原、逐集五层精拆批注（镜头/功能/6类机制/7类看点L1–L3/微节拍`增：`）、按需导出彩色 HTML、提炼五集概括与**可迁移的动作对白表现手法卡** | `scripts/render_annotated_breakdown.py` |
| [`drama-recreation`](skills/drama-recreation/SKILL.md) | **核心编剧端**：[爆款开头](skills/drama-recreation/references/opening/guide.md)、[高光猎奇开头](skills/drama-recreation/references/highlight/guide.md)、内置[榆钱·爆款编剧与审稿引擎](skills/drama-recreation/references/yuqian/engine.md)（选题、原创、六分法则审改）、立项方案确认、[逐集复刻受众情绪](skills/drama-recreation/references/recreation.md)（骨同·筋同·肉异）、多剧融合、续写、网文改编、对标仿写，每批最多 5 集串行与四道写作闸门闭环 | `scripts/check_script_batch.py` |
| [`drama-packaging`](skills/drama-packaging/SKILL.md) | **提审包装端**：上剧剧壳四件套（短剧名称、4–6 字短剧别名、100–200 字含主角姓名短剧简介、12 字内一句话推荐）生成、驳回词库维护与合规机检 | `scripts/check_submission_meta.py` |

## 爆款开头（drama-recreation 内置功能）

- `用 $drama-recreation 全面分析这几部第一集开头，约 30 秒，先逐句还原再比较。` 有独立片头就找正片接点，直接起戏就看第一次冲突，按剧分别判界，不展开整集。
- `用 $drama-recreation 按这份剧本写四版爆款开头，每句下配一行画面。` 默认围绕全剧看点自由设计新戏、对白和画面，检查正片能否兑现。需要保真可指定“严格依原文，不加戏”“一比一换皮”，或给定口播要求“一句话一切，不改口播”。新写解说先读[端木课例](skills/drama-recreation/references/opening/course.md)和[五部样片](skills/drama-recreation/references/opening/cases.md)中的两部解说声画记录，另三部按需借鉴现场戏。

## 高光猎奇开头（drama-recreation 内置功能）

- `用 $drama-recreation 按这份剧本写高光开头。` 与第一集爆款开头分轨，只做 18–28 秒外挂猎奇前贴与高光接点，不做后段混剪。默认先挖全剧“具象冤仇＋反常识破局奇招”双核弹，一次交付**冲突＋轻恶心、小动物说人话、空衣服说人话各一版**（带主角造型锚点、声线反差、AI 可拍声画与合规复核），可指定单一母型或数量。
- `用 $drama-recreation 反推这条高光开头并入库。` 按[高光开头处理](skills/drama-recreation/references/highlight/guide.md)逐镜核验声画与高光接点；已入库实片标杆见[《拆了祖宅改鱼塘》高光片头](skills/drama-recreation/references/highlight/examples/pond-highlight.md)。

## 按集使用

- **一集是一次完整的观看单元**。拉片逐集留原片时码、交锋与集末，分析每五集一组。写作、进度、验收和采用都数集；场号只定位集内的戏，不按场数推算集数。
- **完整立项**：原创、复刻、融合、仿写、改编共用[创作方案](skills/drama-recreation/references/project-records.md#首次创作方案保存与模板)。先定谁想看什么，再定背景、人物关系和选题，最后排阶段大纲与前三集。选题看 7 分，成稿看 10 分。局部任务只做所求，已有项目承接实际稿件。
- **单案例复刻**：指定第 1–12 集，按 1–5、6–10、11–12 集串行交付。默认一比一对齐具体受众的代入、期待变化与集末兑现程度，用本剧条件原创冲突，不按原事件逐场换皮。明确指定时才额外锁定相应事件或演法。逐集复刻融合只跟主案例分集；仅借多剧手法不强制配对。
- **核验**：见[写作闸门](skills/drama-recreation/references/writing-gates.md)。脚本可用 `--check-plan` 单独排查新版完整方案的漏项；正文检查集号、覆盖和对应记录，逐集给出对白及动作统计；故事等效须回读，时长须成片实测。历史按场稿仅显式复查，不自动迁移。

## 安装与同步

支持通过 `skills/<skill-name>/SKILL.md` 标准多技能目录结构安装到 `.agents/skills/`（及 `.claude/skills/` 等 Agent 目录）。
