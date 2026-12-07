# 新用户默认 Skill 清单

默认同步补齐通用知识库工作和技术绘图能力，不复制维护者机器上的全部个人 Skill。机器清单为 `config/default-skills.json`；来源固定到提交，更新清单属于维护变更，不在每次启动时追踪最新版本。

| 默认补齐 | 用途 | 上游仓库 |
| --- | --- | --- |
| diagram-design | 架构图、流程图、软件方案图核心入口 | cathrynlavery/diagram-design |
| obsidian-markdown | Obsidian 笔记、链接、属性与 callout | obsidianmd/obsidian-skills |
| obsidian-bases | Bases 数据视图 | obsidianmd/obsidian-skills |
| json-canvas | Canvas 节点与关系图 | obsidianmd/obsidian-skills |

## 随项目下载，排除重复同步

| Skill | 项目位置 |
| --- | --- |
| codex-memory-sync | skills/codex-memory-sync |
| obsidian-curator | skills/obsidian-curator |
| task-knowledge-use | .agents/skills/task-knowledge-use |

同步器每次扫描项目 `skills/`、`.agents/skills/`、`.codex/skills/` 中有有效 SKILL.md 的直接子目录；这些目录已随项目取得，不再下载安装到用户目录。未来外部清单中的 Skill 被收入项目后，也会自动排除。依据当前下载副本实际文件，不为排除项再次联网查询 GitHub。

项目 skills/ 文件存在表示可按路径读取，不据此宣称宿主自动发现。`task_knowledge.py skill <name>` 已包含该目录，用于显式定位；宿主没有列出时直接读取真实入口。

## 宿主提供与按需能力

- skill-installer、skill-creator 等系统 Skill 由 Codex 提供，不重复下载。缺少安装 helper 时报告缺口，恢复系统能力后重试。
- 文档、表格、PPT、PDF、图片生成、可视化等由对应宿主插件提供；不复制插件缓存或把它们当作公开可下载 Skill。
- 项目脚本负责活动库选择、检索和知识路由。obsidian-kb 是可选辅助，当前无核定公开来源，不列入自动下载。
- ADB、算法人力图谱、星云工作量、iCenter、宠物、课程、逆向工程等专项 Skill 按任务安装，不属于所有新用户默认集。
- diagram-design 的 PNG/PDF 与截图另需 Playwright/Chromium；本步骤同步 Skill 文件，不自动下载浏览器或安装其他应用。实际制图时按需要和授权补齐依赖。

## 激活与故障处理

1. 知识库 prepare 完成后进入 skills，保留原用户请求。
2. 运行 `python -X utf8 scripts/onboarding.py skills-plan`。只读展示目的、固定来源、目标、已有和项目排除项，不创建目录。
3. 将计划展示给新用户，取得对缺失项下载和目标目录的明确授权。批准码只绑定计划，不认证人类授权。全部就绪时属于检查，无需下载许可。
4. 运行 `python -X utf8 scripts/onboarding.py skills-prepare --approved <approval_code>`。目标为实例 skill_roots 首项；未配置时是 `~/.codex/skills`，同时检查 `~/.agents/skills`。已有有效同名 Skill 跳过、不强制升级；同名目录缺入口或名字不符时停止并保护内容。
5. 使用 Codex skill-installer helper 按固定提交下载到目标根内的临时目录，成功核对入口后才移入正式位置。失败记录在 `.local/default-skills.json`。重跑 skills-plan，对新计划确认后续作，仅补剩余项。进程异常退出残留的 `.jarvis-skill-*` 不视为正式 Skill，不自动删除未知残留。
6. 全部默认项可定位并核验后进入 verified，随后在同一轮运行 display，复验默认 Skill、活动库和规则原文后自动激活并返回完整使用说明。无需用户回执；激活前若 Skill 被删除或修改，须重新检查并准备。

已有激活实例不强制撤销激活。旧实例可只读运行 skills-plan 检查；本次不增加老用户迁移安装入口，明确重跑引导时沿原 restart 处理。新安装 Skill 下一轮可用，宿主实际发现和文件核验分开报告。

安装记录不证明其他运行依赖就绪，也不证明真实业务效果。没有后台安装服务。未发布时，GitHub 新用户仍取得上一发布版本。
