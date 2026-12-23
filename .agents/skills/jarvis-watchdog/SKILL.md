---
name: jarvis-watchdog
description: Configure, inspect, or stop JARVIS greetings and approved reminders in a specific Codex chat.
---

See [the watchdog design](../../../docs/watchdog.md) for the current delivery policy and what has been verified.

## Codex Chat Delivery

Use the Codex app's automation tool to manage a heartbeat attached to the exact target chat. Before enabling, confirm the authorized chat, schedule, stop condition, and acceptance of a model turn per run. Use a short saved prompt that names the permitted output and when to stay quiet. For a greeting, the message is `Andy，有什么需要我做的吗？`.

Resolve the existing automation by ID and verify its target before updating. One automation per chat and purpose. Confirm the app accepted the schedule and inspect the actual chat after a run. A create receipt verifies registration only. If delivery is uncertain, check the existing run before retrying.

Keep scheduled greetings off until explicitly enabled. For a one-time trial, use a bounded schedule and remove that automation when the run ends. To change cadence, update the existing automation. To disable the greeting, pause or remove the matching app automation and verify its state. Apply the host's heartbeat response format when a scheduled turn runs.

For strict idle-only behavior, require a verified live activity source for the bound desktop. When that source is missing or coverage is unknown, keep idle-only delivery disabled. An expressly authorized time-based greeting may use the native scheduler independently. Report the distinction during status checks.
