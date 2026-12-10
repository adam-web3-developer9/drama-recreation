# Drama Recreation Skills Suite（短剧拉片精拆 · 复刻融合续写 · 上剧包装套装）

按短剧工业化生命周期拆分为 **3 个独立按需加载的专精 Skill**，共用统一的 `参考素材/` 与 `创作项目/` 标准工作区目录，彻底消除单次写作时的跨业务规则过载与注意力稀释：

| Skill 名称 | 职责边界 | 核心脚本 |
| --- | --- | --- |
| [`drama-breakdown`](skills/drama-breakdown/SKILL.md) | **输入拆解端**：视频/剧本拉片还原、逐集五层精拆批注（镜头/功能/6类机制/7类看点L1–L3/微节拍`增：`）、按需导出彩色 HTML、提炼五场概括与**可迁移的动作对白表现手法卡** | `scripts/render_annotated_breakdown.py` |
| [`drama-recreation`](skills/drama-recreation/SKILL.md) | **核心编剧端**：立项方案确认、**一比一复刻（骨同·筋同·肉异）**、多剧融合、续写、网文改编、对标仿写，每批 20 场串行与四道写作闸门闭环 | `scripts/check_script_batch.py` |
| [`drama-packaging`](skills/drama-packaging/SKILL.md) | **提审包装端**：上剧剧壳四件套（短剧名称、4–6 字短剧别名、100–200 字含主角姓名短剧简介、12 字内一句话推荐）生成、驳回词库维护与合规机检 | `scripts/check_submission_meta.py` |

## 安装与同步

支持通过 `skills/<skill-name>/SKILL.md` 标准多技能目录结构安装到 `.agents/skills/`（及 `.claude/skills/` 等 Agent 目录）。
