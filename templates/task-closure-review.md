# TASK-ID：三层本地候选复核

交付落卡后运行 `python -X utf8 scripts/task_closure.py TASK-ID --baseline-pin`，把返回对象放入清单的 `contract`。新模式固定获批内容及交付版本。旧清单未指定 `mode` 时仍核验整卡字节。复核前重新核对本次交付物和决定。用 `python -X utf8 scripts/task_closure.py TASK-ID` 查看与决定相符的状态，再按 J06 回填。

简单 T 默认合用 `closure/brief.md`。交付落卡后，填写以下唯一、非空的二级小节，将示例来源和覆盖说明换成本任务实际内容。

```markdown
## 任务总结
交付结果、验收方法与证据位置
## 复用建议
可复用结论及适用条件
## 过程归档
主要决定、操作、核验结果及遗漏
## 风险与复核
剩余风险、证据缺口及复核建议
```

```text
python -X utf8 scripts/task_closure.py TASK-ID --compact-manifest --source checks.md --coverage "核对本次检查记录，未包含完整聊天"
```

预览按交付版本和文件内容生成指纹，业务与笔记均为 `pending`。核对后将 JSON 保存为 `closure/manifest.json` 并运行只读核验。已有决定应保留原版本与凭据。可重复 `--source`，用 `--brief` 指定其他合并文件。没有新知识时传 `--no-wiki-reason "具体原因"`，可省去复用建议小节。用户限定层级或跳过笔记时按完整清单登记相应决定。业务通过后笔记退回标为“笔记待修改”。

- 来源白名单与覆盖：当前任务、指定聊天/卡片/产物；记录哈希、可读来源及压缩、继承、附件和未取得原文的缺口。
- 业务验收：pending / accepted / not_required / returned；用户消息依据或明确无需验收的依据及证据文件。自检不得填 accepted。
- 笔记复核：pending / approved / skipped / returned；用户决定及适用候选版本。接受候选不批准正式写库。
- 当前状态：业务待验收优先用“已交付待验收”；业务已满足而笔记待审用“已交付待笔记复核”。

| 层级 | 本地文件或不生成理由 | 来源与验证证据 | 风险/证据缺口 | 建议结论 |
| --- | --- | --- | --- | --- |
| 任务总结 | 目标、改动、验收、结果与边界 | | | 接受/修改/保留待证据 |
| wiki 候选 | 可复用结论、条件、反例；无新增知识可记无候选 | | | 接受为候选/不采纳/继续验证 |
| 过程归档 | 必要业务要求、决定、发现和失败路径，标明筛选和缺失 | | | 接受覆盖/补来源 |

默认只保存在本任务 closure/；用户明确不整理或限定层级优先，已有旧卡的明确选择沿用。正式写库另提交具体目标、diff、基线、预算和冲突处理；候选复核不触发写库、发布或删除。

可使用 `scripts/task_closure.py TASK-ID` 对 `closure/manifest.json` 做只读核对。manifest 字段：schema_version=1、task_id、contract（file/sha256）、business 和 notes（status；非 pending 状态须 basis、decision 文件引用）、sources（任务内 file/sha256 列表）、coverage、layers（summary/wiki/archive）、risk_review（file/sha256）。引用均为任务目录相对路径。candidate 文件限于 closure/，wiki 可 no_candidate 并附 reason；用户限定的层可 excluded 并附 reason、decision 文件引用。notes=skipped 仍须具体决定证据。此工具不认证用户身份、不代替语义复核，也不生成正式库内容。
