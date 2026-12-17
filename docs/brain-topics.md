# Brain MOC 主题管理

MOC 是主题的阅读入口。人工定义主题；活动会话中的 JARVIS 阅读圈选的总结，提炼内容、判断归属并准备请求；本地脚本验证可核对摘录、生成差异和经批准的双向链接。没有后台模型调用、聊天扫描、状态自动晋升或 Router 扩权。

## 首次预览

1. 核对 `python -X utf8 scripts/resolve_environment.py --require-write-ready`；外部连接器提供其实际报告的 `--connector-vault`。注册表正式位置为库内 `05 规则/JARVIS/主题注册表/topics.json`，仅人工维护，不由工具创建。没有注册表时，可在库外基于 [样例](../templates/topics/registry.example.json) 做只读草稿；现有规范 MOC 与旧入口不迁移。
2. 准备 [请求](../templates/topics/request.example.json)，来源限当前项目总结、共享层选定笔记或本仓库的指定任务 `closure/` Markdown；不跟随来源中的链接。“共享”不能靠改字段扩大范围：来源须在共享层、状态现行且有具体共享批准引用；待发布卡片全文也须单独检查并在候选 `share_ref` 引用批准。`source_id` 在输出中用 `id` 表示，请求须为每条来源填写稳定 ID、路径、哈希，建议带 `locator` 和 `origin_ref`。
3. 活动会话先检查已有同义卡片，为每条知识填写 `reuse`、`supplement`、`new`、`unclassified` 或 `no_reuse`；说明理由、适用条件、冲突或缺口。证据摘录须逐字出现于圈选来源（不自动证明语义）。`topic_ids` 首位为主要主题；多主题用 `secondary_reasons` 按每个次主题说明不同理由。复跑沿用来源 ID、内容和规范目标路径；机械防重不代替语义去重。

```powershell
python -X utf8 scripts/brain_topics.py check
python -X utf8 scripts/brain_topics.py preview --request <request.json> --registry-draft <draft-registry.json> --output <proposal.json>
```

`check` 检查正式注册表（含路径、ID/名称/别名歧义）并报告 MOC 是否存在；缺失会报错，不初始化。草稿预览仅接受 `operation: preview`。`vault_fingerprint` 可取 `check` 输出；无正式注册表时由 `brain_wiki.digest(str(Path(vault).resolve()))` 计算。请求、提案、日志及备份留在库外，含私有内容的报告不对外分发。

## 审批、写入与验证

| 请求模式 | 处理 |
| --- | --- |
| `preview` | 只输出归属判断与来源覆盖，无可应用写入 |
| `stage` | 正式注册表存在、具体差异获批时，可创建单来源或多来源的 `review` 知识卡；卡片有来源但不加入 MOC，跨来源综合继续用 [Brain Wiki V1.1](brain-wiki.md) |
| `publish` | 仅现行 `reuse` 卡片/综合/参考资料，更新 `topic_ids` 以及 MOC 和笔记的链接区。加入待审卡、直接补写既有知识正文、移除或迁移旧归属均不在本入口范围 |

两个可写模式都先用 `preview` 命令生成 diff，不传 `--registry-draft`。`targets` 列明确切的笔记/MOC 路径；路径父目录必须已存在。`initialize` 仅列出获准新增受控区的路径，已有错误标记或手工修改过的受控区仍拒绝。既有精选链接与人工正文原样保留。现有笔记若采用复杂 YAML 属性写法，先另行审查；工具只接受 Brain 的简单属性及 JSON 行内 `topic_ids`，不重写 YAML 文档。

```powershell
python -X utf8 scripts/brain_topics.py apply --request <request.json> --proposal <proposal.json> --approved-hash <proposal_hash> --approval <approval-ref> --work <work-dir>
python -X utf8 scripts/brain_topics.py verify --request <request.json> --proposal <proposal.json> --approved-hash <proposal_hash>
```

`--approval` 是已取得的人类授权定位，不是授权本身。审批覆盖本轮来源、目标、共享资格和准确差异。`apply` 重做预览，核对库绑定、来源和基线，再逐一写入和回读。当前阶段不改变源笔记，不改卡片 `status`；`review → active` 仍由原治理流程处理。使用完整库相对路径写链接，以便区分同名笔记。正式 MOC 的已有**人工**历史链接不被这条流程清理；它们不等于受控归属。

## 中断处理

在任何异常后，不直接重放；先 `verify`（`expected` / `baseline` / `drift`），对照 `apply-<hash>.json`、日志和备份。如果已写的一端需要撤回，取得准确回退批准后使用相同参数运行 `restore`，其中 `--approval` 改用回退授权引用。它只恢复仍等于本次写后哈希的原有文件，不覆盖后续人工改动，也不删除新建卡片；新卡片由用户另外决定留存或移出。若决定继续，恢复至原基线后重新预览、核对并取得适用的新批准，使用新运行目录。遗留锁先确认原写入者已停止，不自动移除。

一次只执行一个写入批次，工作目录锁只保护使用同一目录的脚本，不是整个 vault 的锁。非原子多文件更新与应用外编辑仍可能竞态。首版没有全库一致性检查；非本批受控项的清理、主题合并、Obsidian 界面验证及真实任务复用须另行评审和验收。
