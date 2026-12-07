# diagram-design 本机安装与使用

用户于 2026-11-26 指定为架构图、流程图、软件方案图核心 Skill；项目入口 AGENTS.md S01 优先路由。

## 安装来源
- 仓库：cathrynlavery/diagram-design
- 固定提交：b228c5d77794a84150fca41b22940bb316b1398d
- 上游入口版本：2.6，MIT
- 安装子目录：skills/diagram-design
- 本地：`$CODEX_HOME/skills/diagram-design`（以当前实例实际 Skill 根目录为准）
- 安装方式：skill-installer 官方 helper，独立 Skill 安装。没有安装插件 slash commands，也没有配置自动更新。
- 当前会话可按绝对路径读取；下一轮应可发现，宿主目录呈现仍待下一轮实际核验。

## 能力判断
适合做技术文档、架构评审、方案汇报的图稿核心：52种视觉类型；先建语义，再选布局；单图通常不超过9个节点、12条连接，复杂内容拆总览和详图；连线有正交、端口、遮罩与避让约束。包含四类内容提取器（draw.io/Mermaid/Excalidraw/PlantUML），输出重新排版并报告合并和删减，不承诺无损往返。

默认交付HTML加内联SVG；PNG/PDF依赖Playwright与Chromium。可编辑PPT需组合演示文稿Skill，不是本Skill原生格式。现有 blueprint-technical-illustration 仅在明确蓝绿技术插画风格需求时补充；不同时混用两套互相矛盾的布局语法。

## 执行入口
1. 从当前实例配置解析 skill_roots，找到 diagram-design/SKILL.md；每次按实际任务加载对应type reference。
2. 解析项目 .diagram-design profile；首次制图无已确认风格时按上游门槛确认。安装授权不等于默认品牌选择。
3. 简述图型、尺寸与简化边界；依现有用户授权连续执行，非阻塞实现选择无需重复审批。
4. 先自检，再几何检查，再截图目视。Python命令在Windows用 python，不直接照抄python3。
5. 校验器使用标准库。PNG/PDF与截图使用用户目录下独立环境 ~/.diagram-design/runtime/Scripts/python.exe；脚本在Skill scripts/。运行环境状态见本任务runtime-check.json。
6. 中文需核对字体回退与文字宽度。离线输出采用上游系统字体流程，默认网页字体依赖网络。

## 验证与维护
326个上游文件逐个SHA256匹配；架构、流程、时序、部署4种示例共8项自检/几何检查通过。证据在 .local/tasks/JV-20261126-DIAGRAM-DESIGN/verification.json。
更新须固定新提交、比较差异并重新核验。上游原件不掺本地修改，配置和运行环境在安装目录外维护。用户请求可直接指定 diagram-design。

运行环境已就绪：独立环境Playwright 1.65.2，Chromium 159.0.8154.6；浏览器启动与架构示例PNG截图成功并已目视。PDF导出未单独实测。上游示例留白较大、辅助标签偏小偏淡，业务图仍需按实际内容复核。
