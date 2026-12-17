# 长路径执行

长期研究/学习的 S/L 是编排父任务，不把整个长期过程挂在一个运行账本。其独立 T 子任务可使用本运行器；运行器的 `ready_to_deliver` 不是父会话验收。见 [两层长期任务规程](long-tasks.md)。

明确执行任务默认完整闭环，但不强制调用本运行器。已批准的任务有多步依赖、各步可以验证，且适合由 JARVIS 在本地串行推进时，可选用长路径模式。用户复核任务目标、验收、范围和预算后，JARVIS 连续执行并修复失败。运行器依据任务记录决定下一步是否可领用。任务卡和专属对话仍按任务生命周期管理。

## 启动

在 `.local/tasks/<task_id>/contract.md` 维护当前任务卡。先绑定并完成接收核对，再初始化。运行器将获批正文和固定元数据快照存入事件账本，单独检查执行状态。状态行、标题回读、结论、证据索引、时间及运行记录可更新。正文、绑定关系、批准组合、范围和预算的变化必须重新核对。计划和进展另存。`ready_to_deliver` 只表示步骤证据齐全。

```json
{
  "contract_revision": 1,
  "plan_revision": 1,
  "approval": "用户批准消息的定位",
  "expires_at": "2030-01-01T10:00:00+08:00",
  "max_attempts": 6,
  "max_additional_retries": 2,
  "acceptance": {"tests": "目标回归用例通过"},
  "steps": [
    {"id": "baseline", "depends_on": [], "acceptance": [], "action": "复核基线",
     "verify": "记录待改文件及可复现证据", "failure_key": "baseline"},
    {"id": "fix", "depends_on": ["baseline"], "acceptance": ["tests"], "action": "修复并运行回归用例",
     "verify": "保存回归测试退出码和输出", "failure_key": "regression"}
  ]
}
```

将示例时间和预算换成实际获批值。到期时间限制领用新步骤，所有领用都计入总次数。JARVIS 还需检查契约中的主动执行时间、费用和探索分支预算。步骤按依赖顺序列出，全部验收项须被覆盖。

```powershell
python scripts/task_loop.py TASK-ID init .local/tasks/TASK-ID/plan.json
python scripts/task_loop.py TASK-ID next
python scripts/task_loop.py TASK-ID record <attempt-id> passed --evidence checks/attempt-1.txt
```

## 换路与换版

`card_blocked` 先核对卡片状态或父阶段。`review_contract` 先核实契约差异和授权。保留 `loop.sqlite3`，每次操作前先查 `status`。旧版整卡哈希账本保持原校验方式，获批换版后才进入新模式。

| 情形 | 入口 | 保留与重验 |
| --- | --- | --- |
| 普通 T 内部调整 | `replan <完整新步骤计划> --evidence <本地依据>` | 计划版本加一。依赖、步骤和证据未变的结果可复用 |
| 关联 T 正式计划调整 | 子卡先登记新批准组合，再 `renew <完整计划> --evidence <批准依据>` | `approval` 与子卡批准引用一致。旧步骤按新版本重验 |
| 契约、验收或预算变更 | 先复核登记，再 `renew <完整计划> --evidence <批准依据>` | 契约版本加一，改步骤时计划版本也加一。总预算填写获批的累计上限 |
| 两次连续失败触发 `no_progress` | 结束该路径，或在上述换路命令附 `--switch-reason <新证据支持的原因>` | 计划须有新做法。只重计本路径的无进展次数，保留已用总次数、同类失败和暂停状态 |

各项限制先到先停。`resume` 不清除失败记录。`failure_key` 标识失败原因，换人、换名或重排步骤仍沿用。运行器只能检查动作文本变化和本地证据，是否属于实质换路由管家复核。`renew` 的计划使用 `init` 相同的完整格式，须有新的批准引用。没有可用预算或新证据时交付已有结果和缺口。

## 推进和恢复

1. 每轮先调用 `next`。返回 `execute` 时保存尝试 ID，按指定动作执行、核验实际结果，并把证据保存到任务目录中的独立文件。涉及外部动作时按任务规程额外落盘对象、授权及核对方法。
2. 用 `record` 提交 `passed`、`failed`、`unknown` 或 `not-run`。步骤通过后检查后继。失败后读证据，预算允许时修正并重验。需要改计划时用 `replan <plan.json> --evidence <理由文件>`，递增计划修订号并提交完整步骤列表。运行器保留仍有有效证据且输入步骤有效的成果，重用原失败账本。
3. 中断后按任务 ID 调用 `status`。在途尝试得到 `reconcile` 时，先核实旧执行是否仍活动，再查阅产物或外部回执。仍无法确认时记录 `unknown` 并等待查证。只有证据表明旧动作未发生时才记 `not-run`。数据库在领用前持久化尝试，防止新进程重复领用。
4. 在检查点用 `pause` 和 `resume` 控制运行器。任务卡变化仍按 E11 回写，只有卡片处于执行中且运行器未暂停时才能领用。已有在途动作先查清结果并登记。变更处理见下文。
5. `ready_to_deliver` 返回每项验收的证据位置和文件指纹。JARVIS 核对当前产物和整体结果，然后按任务卡交付或提交用户验收。

运行数据存于任务目录的 `loop.sqlite3`。每次领用与结果都提交到同一数据库，证据文件应按尝试独立保留。运行器校验结构、预算、依赖和证据文件，证据内容及外部事实由 JARVIS 验证。首版由活动对话驱动，停止对话后可从检查点人工唤起。到期时运行器拦截新步骤，已在途的进程由执行者按宿主能力处理。
