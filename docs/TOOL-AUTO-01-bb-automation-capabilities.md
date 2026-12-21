# TOOL-AUTO-01 — BB automation capabilities

Verified on 2026-12-21 against locally installed `bb` 0.49.0, its `bb guide`, command `--help`, and read-only provider catalog. No thread was created or prompted during this investigation.

## Supported interfaces

| Need | Documented interface | Finding |
| --- | --- | --- |
| Create a thread | `bb thread spawn --project <id> --prompt-file <path> --provider <id> --model <id> --reasoning-level <level> --json` | Supported. Returns the new thread ID. An existing `--environment <id>` can be selected; otherwise BB resolves an environment. |
| Discover models and reasoning | `bb provider list --json`; `bb provider models <provider> --environment <id> --json` | Supported. Select a reasoning value from that model's `supportedReasoningEfforts`; catalog and availability can change. |
| Send a prompt | `bb thread tell <id> --message-file <path> --model <id> --reasoning-level <level> --mode auto --json` | Supported. `auto` starts an idle turn and steers a live one; use only after confirming idle for strict sequencing. `--mode queue` can defer a follow-up. |
| Resume an existing thread | `bb thread tell` on a known idle thread; `bb thread update --model ... --reasoning-level ...` for sticky future choices | Supported for continuing its conversation. A failed turn has a separate `bb thread retry` operation. A new provider cannot be selected in place; spawn a handoff thread if provider changes. |
| Detect completion | `bb thread wait <id> --status idle --timeout <duration> --json`, followed by `bb thread show <id> --json` | Supported. Wait exits 2 on timeout and 4 for an unrecoverable error while waiting for idle. Idle means the turn ended, not that the task met its acceptance criteria. Inspect status and pending interactions/queue before proceeding. |
| Read results | `bb thread output <id> --json`; `bb thread log <id> --json --after-seq <seq>` | Supported. Output gives last assistant text; log gives event history and can be paged. Neither is a structured success verdict. |

Every core CLI command supports `--json`: success is a JSON value on stdout with exit code 0; errors exit nonzero and place `{ "ok": false, "error": ... }` on stdout. Parse stdout without merging stderr. Persist thread IDs; do not identify work by title.

## Other documented integration surfaces

- The public [BB orchestration guide](https://getbb.app/guides/orchestrate-coding-agents) uses `thread spawn`, `thread wait`, and `thread output`. BB also [advertises CLI scripting](https://getbb.app/claude-code-parallel-agents).
- A BB plugin can use the documented `@get-bb/plugin-sdk` server SDK: `bb.sdk.threads.spawn`, `send`, `wait`, `get`, `output`, `timeline`, and `events.list`; `bb.sdk.providers.models` supplies catalog data. This is an in-process plugin interface, not a general standalone SDK login API. Consult the installed SDK declarations before implementation; see the [Plugin Guide](https://getbb.app/plugin-guide).
- BB has an [experimental MCP plugin](https://getbb.app/marketplace/bb--mcp) that exposes BB commands to OAuth-authorized MCP clients over BB Connect. It is optional and off by default. It adds complexity and is unnecessary for a local sequential runner.
- BB automations and workflows offer scheduled or BB-native orchestration, but a local process using the core CLI is the smallest supported interface for a fixed sequential prompt list.

## Unsupported or unverified

- No separately documented, stable public HTTP REST API for external scripts was established. The CLI's loopback server address is an implementation detail for this purpose; do not call private endpoints directly or scrape app traffic.
- No guarantee that `idle` means the requested work succeeded, nor that `output` includes all artifacts. Apply an explicit result check, and inspect workspace files or Git diff when the task creates files.
- No guaranteed exactly-once prompt submission or transaction spanning a send and a local runner checkpoint was found. A crash after sending may leave an uncertain state; reconcile by thread ID and log before any resend.
- Provider sign-in, model availability, approvals, user questions, host availability, and queue waits can block a turn. Do not automate consent or bypass authentication. Pause and surface the BB thread/interaction for a human.

## Proposed sequential runner architecture

1. Read a declarative job list with prompt file, project ID, provider/model/reasoning choice, target environment, and result acceptance rule. Validate the model against the live catalog before dispatch.
2. Keep a durable local checkpoint per job: state, thread ID, send outcome, latest log sequence, and result path. Use a single runner instance and one in-flight job. Do not store credentials.
3. Spawn a thread for the first prompt, or continue an explicitly recorded idle thread. Record the returned ID before waiting. For subsequent prompts on one thread, use `tell --mode auto` only after `show` confirms idle and no pending interaction; otherwise pause. Check `delivery` because a queued send is not a failed send.
4. Wait with a bounded timeout. On timeout, re-read `show`, interactions, queue, and log; keep the job pending. On error, stop the sequence and report the thread ID and failure. On idle, read `output` and any required artifacts, run the acceptance check, then checkpoint completion before dispatching the next job.
5. On restart, reconcile each saved thread with `show` and `log` before taking action. Never blindly resend an uncertain prompt. Report the last successful job and any blocking interaction to the user.

**Fallbacks:** If CLI access is unavailable, run manually through the BB app; if the runner must live inside BB, use a plugin and its public SDK; if remote client access is required, evaluate the opt-in MCP plugin and its OAuth flow. None requires direct access to provider credentials.

## Evidence inspected

Local: `bb --version`, `bb guide threads`, `thread-inspection`, `thread-messaging`, `providers`, and `json`; `bb thread spawn|tell|wait|show|log|output|update --help`; `bb provider models codex --json`; bundled `bb-plugin-authoring/references/backend-sdk.md`. Public: linked BB guide, CLI description, Plugin Guide, and MCP plugin page above.
