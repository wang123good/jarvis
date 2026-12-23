# cell_su7 科研图重建

JARVIS 集成 `yrui-cmd/cell_su7` 的 MIT 组件快照，将科研图片或已认可的 SVG 重建为可编辑 PowerPoint / Illustrator 图形。项目 Skill 入口为 `.agents/skills/cell-su7/SKILL.md`，原组件位于 `integrations/cell_su7/`。

来源固定为提交 `209ced088b4fa5056b01dbd15e6fe3df100d2364`，插件标记版本 `0.4.9`。`integrations/cell_su7/UPSTREAM.json` 记录每份原文件哈希；作者许可保留在组件的 `LICENSE` 中。上游安装器、参考文档与离线测试保留在组件自己的目录，JARVIS 的规则和依赖不被替换。上游 CI 不随本项目启用。

## 本机准备

在项目根运行。运行环境写入已忽略的 `.local/`，不提交凭据、缓存或生成文件。

```powershell
python -m venv .local/cell-su7/venv
.local/cell-su7/venv/Scripts/python.exe -m pip install -r integrations/cell_su7/requirements.lock Pillow
python scripts/cell_su7.py doctor --json
```

macOS 的解释器路径为 `.local/cell-su7/venv/bin/python`。依赖及操作系统支持以组件的 `runtime-lock.json` 为准；Pillow 为播放与图像辅助所需依赖。PowerPoint 文件后端可离线生成原生 PPTX；Illustrator 和桌面播放需要对应应用与平台桥接。

## 调用

在 Codex 中提出「用 cell-su7 将这张科研图重建为可编辑 PPT」，或指定 Illustrator。新会话可发现项目 Skill；当前会话也可直接读取实际 Skill。图片流程先记录文字和坐标、去字并检查布局，再识别路径和恢复文字；原图始终保留。

已认可 SVG 的离线路径：

```powershell
python scripts/cell_su7.py draw --input-svg integrations/cell_su7/tests/fixtures/editable.svg --output-root .local/cell-su7/demo --application ppt
```

输出位于 `.local/cell-su7/demo/shibielujingN/`。已有 PPT 的追加参数通过组件 `run_from_svg.py --input-pptx` 提供，使用前读取对应后端规程。

图片识别会访问上游小描服务，并可能消耗额度。只有具体图片任务和费用已获授权时才执行；本集成验证只用离线样例。凭据使用组件的 DPAPI/Keychain 入口，不随仓库发布。上游依赖同步只针对库外本机安装，不静默改变受版本控制的快照。

## 验证与更新

记录固定源提交，先在本地替换组件快照，再跑其相关离线测试及 SVG→PPTX 验证。不要直接合并上游根目录或加入嵌套 `.git`。原研究目录为本机留存，不作为项目模块提交。移除集成可回退对应 Git 提交；本机运行环境与用户产物另行保留。

本次环境诊断通过；离线样例生成 1 页、4 个原生对象的 PPTX，文字可编辑，宽高比 2:1，无栅格媒体。8 个离线测试脚本通过（其中 21 个 unittest 用例），90 份上游原文件哈希与来源清单一致。真实付费识别、Windows 应用内播放与 macOS 桌面能力须在各自任务中实测；需要联网更新安装器的跨平台测试未执行。
