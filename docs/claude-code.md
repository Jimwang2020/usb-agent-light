# Claude Code integration

Official references: [Hooks](https://code.claude.com/docs/en/hooks), [matcher patterns](https://code.claude.com/docs/en/hooks#matcher-patterns), and [common input fields](https://code.claude.com/docs/en/hooks#common-input-fields). Checked against the documentation on 2026-12-30.

## Install, inspect, remove

```bash
./bin/usb-agent-light-install-hooks --dry-run
./bin/usb-agent-light-install-hooks
./bin/usb-agent-light-install-hooks --remove
```

The installer reads and updates `~/.claude/settings.json` by default. Use `--settings PATH` to target another JSON file. It adds only this project's command handlers, preserves unrelated settings and hooks, and makes a timestamped backup before writing.

Use a current Claude Code release. Full `Interrupt` handling requires **Claude Code 2.1.335 or newer**. Some newer notification types are unavailable in older releases; unsupported or unknown events are ignored.

## Event mapping

| Hook event or notification | Lamp change |
|---|---|
| `PermissionRequest` | Red, labeled with `tool_name` |
| `Notification`: `permission_prompt` | Red, preserving an existing tool label |
| `Notification`: `idle_prompt`, `agent_needs_input` | Yellow |
| `Notification`: `auth_storage_failure` | Red |
| `Notification`: `elicitation_dialog`, `elicitation_url_dialog` | Yellow |
| `Notification`: `elicitation_complete`, `elicitation_response` | Clear the matching elicitation alert |
| `PreToolUse` with matcher `AskUserQuestion` | Yellow |
| `PostToolUse`, `PostToolUseFailure` | Clear the alert matching `tool_name` |
| `PermissionDenied` | Clear the alert matching `tool_name` |
| `Stop` | Green |
| `StopFailure` | Red, labeled with the error category |
| `UserPromptSubmit`, `SessionEnd`, `Interrupt` | Clear this session |

Other notifications, including `agent_completed`, are ignored in this release. The background-session completion policy may be defined in a future version.

## Known limits

- `PermissionRequest` has no `tool_use_id`. Matching is by **tool name**, so simultaneous requests for the same tool cannot be distinguished. A different tool's completion does not clear the alert.
- `PostToolUse` normally runs after success. `PostToolUseFailure` is installed too, so failed tool execution follows the same best-effort cleanup.
- `PermissionDenied` covers the auto-mode classifier denial event; it is not a universal notification for every manual rejection, deny rule, or `PreToolUse` block. A later `Interrupt` or `Stop` may be the event that changes the lamp.
- Sandbox network requests may use `Notification/permission_prompt` instead of `PermissionRequest`.
- Session aggregation prevents one session from clearing another session's alert, but it does not create a separate physical lamp per session.

## Failure behavior

The hook reads at most 2 MB of JSON from stdin. Invalid, oversized, or unknown input is ignored. Every exception is contained and the hook exits `0` without writing to stdout or stderr.

The log records only the event/error summary, never prompt or tool-input content. If USB hardware fails, the error is stored in local state and the hook still returns immediately after its bounded serial attempt.
