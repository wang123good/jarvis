---
name: task-closeout-cleanup
description: Close out a reviewed JARVIS task with directory-level workspace inventory, Brain archive verification, source-thread receipt tracking, and safe task-copy cleanup. Use after a review decision or when the user asks to resume, archive, receipt, or clean a specific task ID; do not use for unrelated chat deletion.
---

# Task Closeout Cleanup

Use the existing task card as the authority. Do not create a new task, silently revise acceptance, or infer a pass from file existence.

## Required checks

1. Read `contract.md`, `review.json`, `materials.json`, `receipt.json`, the closure manifest, and the task's current checkpoint before acting.
2. Run `python -X utf8 scripts/task_closeout.py review-status <task_id>`.
3. Run `python -X utf8 scripts/task_closeout.py materials-verify <task_id> --strict-archive` before any summary or cleanup decision.
4. Run `python -X utf8 scripts/task_closeout.py receipt-status <task_id>` before claiming delivery.
5. Re-resolve the selected vault and require write readiness before vault changes. Never substitute a remembered absolute vault path.
6. For a new long-running task, inspect `.local/task-workspaces/<task_id>/` and its three managed entries before falling back to per-artifact registration.

## Review decisions

- Record only an explicit user decision using `review-record` and a `templates/task-review-event.json` instance. Preserve the user's words, source thread, message locator, contract revision, and current closure manifest hash.
- Partial approval leaves unrelated prior decisions valid. A returned item and its dependencies become pending revalidation. New requirements stay open until explicitly resolved or linked.
- Report covered items, independently valid prior decisions, all remaining items and requirements, and the overall state. A stale contract or delivery hash means `待复核`.
- Keep business acceptance, Brain knowledge status, archive, receipt, cleanup, and thread availability separate.

## Archive and receipt

- For a new long-running task, run `workspace-init <task_id>` once. It creates `inputs/`, `deliverables/`, `scratch/` and registers `MAT-WORKSPACE-INPUTS`, `MAT-WORKSPACE-DELIVERABLES`, and `MAT-WORKSPACE-SCRATCH` as directory-level entries. Do not migrate old tasks automatically.
- Copy user inputs with `workspace-intake <task_id> <absolute-source> [--name <safe-name>]`; it records the external original path, its snapshot, the task copy, and capture time without moving the original. Put only independent final files in `deliverables/`; use `scratch/` for discardable intermediates.
- After changing managed directories, run `workspace-sync <task_id>` to rebuild the complete per-file/directory inventory. An explicit sync may refresh an unarchived working directory; `archive-apply` must independently reject any source that changed after the recorded snapshot.
- For artifacts outside the managed workspace, at creation or intake run `python -X utf8 scripts/task_closeout.py materials-register <task_id> --id <entry-id> --role <role> --retention <policy> --source <absolute-path> --target <vault-relative-path>` (omit `--target` for temporary items; initialize once with `materials-init`). For missing reasons, notes, or cross-task references use `materials-add <task_id> <entry.json>`. Record task ownership, role (`user_original`, `final_output`, `evidence`, or `temporary`), retention (`required`, `external`, or `temporary`), and archive target for retained items. Registration snapshots bytes or the full directory inventory. Do not defer ownership decisions until cleanup; register new outputs and temporary directories as they appear. If a source is already missing, record its reason and stop dependent cleanup.
- Preview with `archive-apply`; write only for the task's authorized targets. Same content is idempotent, different content is a conflict. Never move or delete the source.
- `workspace-sync` inventories `inputs/` and `deliverables/` without calling per file; `archive-apply` copies both complete directories and excludes `scratch/`. Project source, configuration, Skills, Git worktrees, and vault files are working objects, not disposable task copies.
- The delivery manifest pins the original `contract.md` and `review.json` bytes. After review, keep those archive copies immutable; current task status and appended review events may change only within the validator's allowed closeout fields. Never refresh or overwrite the delivery snapshots to hide a mismatch.
- A task summary must live at the resolver project root and be found by exact `task_id`. Keep `type: task-summary`, `status: review`, and separate `task_status`/`review_status`; do not promote review material to active knowledge.
- Run `link-check` after the summary and all linked materials exist.
- Build the persistent receipt, send it only through an authorized host messaging tool to the recorded source thread, then read it back. Save a task-local readback artifact and call `receipt-record`.
- A failed, unavailable, or unknown send keeps the durable receipt and blocks cleanup that depends on delivery.

## Cleanup gate

- Create a task-specific `templates/task-cleanup-request.json` instance naming the authorization, allowed roots, selected entry IDs, and both bound thread IDs. A task-workspace request must include all three managed entries together. Do not treat an old Markdown note as current host status.
- Immediately before cleanup, use the host's `wait_threads` or `list_threads` for each bound UUID and write a task-local JSON readback with exact `thread_id`, `status`, `checked_at`, `method`, `host_status`, and `latest_turn_status`. Record `deleted_verified` only after an authorized `delete_thread` result and an independent absence check; a missing sidebar item alone is not proof. The source thread may be active to invoke cleanup, but the dedicated task thread must be completed or verified deleted. Waiting, streaming, unavailable, or unknown status blocks cleanup. This script cannot call the host tools itself, and the JSON readback is procedural evidence, not cryptographic host attestation.
- Check the cleanup roots against `materials.json`; register every task-owned item at creation and stop if an unknown file or link appears. Run `materials-verify --strict-archive`, then `cleanup-check`, followed immediately by `cleanup-apply --confirm` only when every gate passes. `cleanup-apply` runs its own preflight and rechecks each selected file snapshot before deletion. If host state or files change, stop and collect fresh evidence.
- Clean only task-owned entries with no cross-task references, unchanged snapshots, and paths inside the allowed roots. `scratch/` is temporary. `inputs/` and `deliverables/` may be pruned only when their archive targets exist, match the registered complete inventories, and are unchanged at cleanup preflight. Never delete external originals or project working files. Missing retention, changed hashes, unknown directory content, links, junctions, or uncertain thread state mean skip.
- Never delete `contract.md`, `handoff.md`, checkpoints, decisions, review/material/receipt records, closure candidates, or recovery entries.
- This skill does not archive or delete real threads and does not touch Codex databases. Host tools perform those operations separately under explicit confirmation.

## Reporting

Report task ID, contract revision, workspace inventory, retained originals/outputs, archive and link results, receipt version/delivery, cleanup eligibility, skipped reasons, and unresolved gaps. Distinguish task-copy pruning from external-original retention. State that file deletion does not prove physical disk reclamation.
