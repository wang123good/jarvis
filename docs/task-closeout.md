# 任务复核、归档与清理闭环

`scripts/task_closeout.py` 是任务级受控入口。它把复核决定、资料留存、任务总结、来源 thread 回执和临时文件清理串成可恢复流程。它不认证用户身份，不代替业务或笔记复核，也不直接操作宿主会话数据库。

## 文件与权威

| 文件 | 位置 | 用途 |
| --- | --- | --- |
| `review.json` | 本任务目录 | 验收项、复核事件及业务/知识/归档/回执/清理/thread 分类状态 |
| `materials.json` | 本任务目录 | 用户原件、最终输出、必要证据、临时项的快照和目标 |
| `closure/manifest.json` | 本任务目录 | 当前交付版本与三层本地候选哈希 |
| `receipt.json`、`receipt.md` | 本任务目录 | 持久回执和送达/回读记录 |
| 任务工作区 | `.local/task-workspaces/<task_id>/` | 新长时任务的 `inputs/`、`deliverables/`、`scratch/` 目录级工作副本 |
| 任务归档 | `99 附件/任务归档/<task_id>/` | 清单实际引用的长期资料 |
| 任务总结 | resolver 项目根 `<task_id>.md` | 按任务 ID 找回的长期入口 |

`contract.md` 仍是任务状态权威。任务总结的 `status` 是 Brain 知识状态，`task_status` 和 `review_status` 是任务副本。复制、归档或检索成功都不等于用户验收。

## 复核回告

```powershell
python -X utf8 scripts/task_closeout.py review-init T-YYMM-NNN templates/task-review-definition.json
python -X utf8 scripts/task_closeout.py review-record T-YYMM-NNN path/to/event.json
python -X utf8 scripts/task_closeout.py review-status T-YYMM-NNN
```

每次事件记录适用 `contract_revision`、closure manifest 哈希、用户原话及定位。部分通过只改变本次明确项；退回项的直接依赖变为待重验，独立有效项保留。新增要求未解决时不能把总体状态报告为通过。最新事件未覆盖当前修订或交付哈希时输出“待复核”。

## 资料、归档与找回

```powershell
python -X utf8 scripts/task_closeout.py workspace-init T-YYMM-NNN
python -X utf8 scripts/task_closeout.py workspace-intake T-YYMM-NNN 'D:/absolute/user-input.zip'
python -X utf8 scripts/task_closeout.py workspace-sync T-YYMM-NNN
python -X utf8 scripts/task_closeout.py materials-init T-YYMM-NNN
python -X utf8 scripts/task_closeout.py materials-register T-YYMM-NNN --id MAT-001 --role final_output --retention required --source 'D:/absolute/output.ext' --target '99 附件/任务归档/T-YYMM-NNN/output.ext'
python -X utf8 scripts/task_closeout.py materials-add T-YYMM-NNN path/to/entry.json
python -X utf8 scripts/task_closeout.py archive-apply T-YYMM-NNN
python -X utf8 scripts/task_closeout.py archive-apply T-YYMM-NNN --write
python -X utf8 scripts/task_closeout.py materials-verify T-YYMM-NNN --strict-archive
python -X utf8 scripts/task_closeout.py materials-refresh T-YYMM-NNN MAT-001 --confirm
python -X utf8 scripts/task_closeout.py summary-write T-YYMM-NNN --body closure/task-summary.md --receipt-target "99 附件/任务归档/T-YYMM-NNN/receipt.md"
python -X utf8 scripts/task_closeout.py find-summary T-YYMM-NNN
python -X utf8 scripts/task_closeout.py link-check T-YYMM-NNN
```

新长时任务先运行 `workspace-init`。它创建 `.local/task-workspaces/<task_id>/{inputs,deliverables,scratch}`，并在 `materials.json` 登记三个目录级条目：

- `MAT-WORKSPACE-INPUTS`：用户输入任务副本，保留策略为 required，目标为任务归档下的 `inputs/`。
- `MAT-WORKSPACE-DELIVERABLES`：最终交付任务副本，保留策略为 required，目标为任务归档下的 `deliverables/`。
- `MAT-WORKSPACE-SCRATCH`：可重建中间文件，角色和留存均为 temporary，不生成归档目标。

`workspace-intake` 把一份外部文件或目录复制到 `inputs/`，拒绝链接/目录联接和任务工作区内的来源；记录外部原路径、原内容快照（文件或逐文件目录哈希）、任务副本和摄入时间，不移动或删除外部原件。需要自定义任务副本名时传 `--name`。`workspace-sync` 显式重扫三个标准目录，更新逐文件/目录清单和目标回读；发现已归档目录与当前工作副本不同、未知顶层内容或链接时停止写入。`deliverables/` 只放交付前最终文件，草稿放 `scratch/`。

目录级条目沿用同一资料清单和归档入口。`archive-apply --write` 复制 `inputs/`、`deliverables/` 后按完整目录快照回读，不复制 `scratch/`；源在登记后变化时在归档预览阶段阻断，先执行 `workspace-sync` 重新盘点。项目源码、配置、Skill、Git 工作树、知识库正式文件和目录外独立成果仍按单文件或目录条目登记，不能被“工作区默认”自动视为可删副本。旧任务不自动迁移。

每次接收原件或生成产物时立即登记归属、角色和留存策略；临时项用 `--role temporary --retention temporary`，不填目标。完整登记表支持缺失原因和跨任务引用。源和目标分别保存内容和大小；目录保存完整文件清单。未登记或来源缺失的内容不能因为事后整理遗漏而被默认为可删。用户原件和最终输出必须保留。同名目标内容相同按幂等处理，内容不同拒绝覆盖。任务总结保持 `type: task-summary`、`status: review`，并在获得后续人工批准前不自动升级知识状态。

交付 manifest 固定的是交付时 `contract.md` 与 `review.json` 的快照。复核后当前文件可以记录终态和追加事件，但严格校验会核对已归档旧字节、不可变的契约范围和旧复核事件；不得重写旧 manifest 或旧归档副本以消除失配。

`materials-refresh` 只允许在人工确认源和目标已同步为同一新版本后更新快照；若两边不同仍按冲突停止。

## 回执

```powershell
python -X utf8 scripts/task_closeout.py receipt-build T-YYMM-NNN --summary-target "02 工作记录/任务总结/JARVIS/T-YYMM-NNN.md"
python -X utf8 scripts/task_closeout.py receipt-record T-YYMM-NNN --status delivered --method send_message_to_thread --target-thread-id THREAD-ID --evidence checks/thread-readback.md
```

宿主消息工具负责实际发送和回读；脚本只持久化版本、目标、消息 ID 和证据哈希。重复续作先查现有回执，不因重跑自动重复发送。

## 清理门禁

```powershell
python -X utf8 scripts/task_closeout.py cleanup-check T-YYMM-NNN path/to/request.json
python -X utf8 scripts/task_closeout.py cleanup-apply T-YYMM-NNN path/to/request.json --confirm
```

文件清理要求：最新复核覆盖当前交付、业务和笔记状态终结、closure manifest 有效、保留资料齐全且哈希一致、回执已送达、临时项有本次授权和允许根。任务工作区请求须同时包含 `inputs`、`deliverables`、`scratch` 三个条目；`inputs`、`deliverables` 只在归档目标存在、快照一致且标记 `cleanup_after_archive` 时删除本地任务副本，`scratch` 按 temporary 清理。必须用宿主 `wait_threads` 或 `list_threads` 即时逐 UUID 核对专属与发起会话，并将状态、宿主状态、最新轮次及核对时间写入任务目录 JSON；证据超过五分钟、状态未知、等待或专属会话仍活动时阻断。发起会话允许处于活动状态以便发起清理。已删除状态只在授权删除并独立核验缺席后记录。目录内容必须与登记快照完全一致，未知文件、链接和目录联接一律拒绝。`cleanup-apply` 会再次预检并逐项重查文件快照；外部并发写入仍不能视为原子保证。活动或状态未知时跳过，不中断当前输出。

宿主状态 JSON 是操作流程证据，不是加密认证；脚本不能自行调用宿主工具，也不能据此证明宿主会话永久删除。旧 Markdown 状态记载或侧边栏消失不能替代即时宿主核验。

脚本不归档或删除真实 thread，也不修改 Codex 数据库。宿主归档、永久删除和物理空间回收分别使用正式工具、宿主确认和独立核验。文件删除基于操作前重查，不承诺跨进程原子保护。

## 恢复

中断后先运行 `review-status`、`materials-verify`、`archive-apply` 预览、`find-summary` 和 `receipt-status` 查事实。已存在的相同内容按幂等成功处理；目标不同或来源变化时停止覆盖。不得用恢复重置预算、重放未知外部消息或删除原件来“重新开始”。
