# Axon - agent instructions

A launchd job on an always-on Mac that turns Soma tasks marked
`dispatch = Requested` into agent sessions in new Rex panes. Built from the
mini-job template: one long-lived user agent (`axon watch`) holding an
outbound long poll on a Soma hub subscription. README.md has the row contract,
agent choice, install and service setup.

## Layout

- `src/axon/config.py` - `Settings` (`AXON_*` env, built in
  `cli()`, never at import), the agent alias table, the credential seam
  (`TOKEN` literal or `TOKEN_COMMAND` JSON argv).
- `src/axon/hub.py` - durable-pull-v1 poll/ack, projected pulls,
  revision-checked patches. Never a hot loop: 401/403 and a missing credential
  wait an hour, 429/5xx honor Retry-After or back off 1 to 60 s.
- `src/axon/errors.py` - the backend error type, keyed by a stable code.
- `src/axon/rex_codex.py` - opt-in Codex queue CLI for a Rex TUI attached
  to a dedicated app-server, correlated native acceptance and fail-closed retry
  receipts. Independent of production Soma routing and terminal input.
- `src/axon/rex_runtime.py` - Codex and Claude worker provisioning in
  Rex with native input and acceptance. Retains launch receipts and
  reconciles a lost Rex reply by a unique receipt-tagged block. Remote Codex
  checks rex-tab-title with the recorded block and thread before prompting. Claude uses
  a native initial prompt and retains the TUI's approval interactions. With a
  prompt file present, both agents receive a short opening message (task title on
  its own line, row id, the file's path) instead of the template body.
- `src/axon/dispatch.py` - one task: guards, adopt-by-agent-name,
  agent choice (the task's required `agent_id`, a title alias from the hub's
  `agents` table, then quota-axi), the `agent_sessions` registry row, selected backend start bare ->
  wait idle -> prompt (a stalled prompt gets Enter, never a resend), then the
  `Started` / `Failed` patch. No usage on any account leaves the request queued.
- Routed messages: `axon route` (in `main.py`) queues one file per key under
  `<state>/routes`; `Dispatcher.route_pending` delivers each on the next pass to
  the task's newest resume line through `tabs.deliver`, or requests a new
  agent. The queue file is removed only once the message needs nothing more; a
  busy conversation is retried, an uncertain send is renamed `<key>.uncertain`
  and never replayed.
- `src/axon/tabs.py` - text into an existing conversation and its Rex tab:
  `deliver` (one attempt; exit 0 delivered, 75 busy and nothing sent, 4 cannot
  be resumed here, 1 uncertain), `waiting` (what a conversation waits on, which
  parks or returns its tab), `rex-hook` (turn records and parking) and
  `register-pi`. `close_parked` closes waiting Claude tabs from the watch loop
  and records where `deliver` reopens them. Standard library only: hooks run it
  on every turn, so it never imports the rest of the package. State is
  `<state>/rex`. Axon never reads another tool's state or calls back into its
  callers.
- `scripts/` and `pi/axon.ts` - what an agent session in a Rex pane runs:
  `rex-tab-title`, `rex-close`, the hooks `axon-rex-session-start` and
  `axon-rex-title-stop`, the zsh tab titler and the Pi extension (inbox,
  turn hooks, tab naming; approval dialogs arrive on `axon:approval`). Plain
  standard-library scripts packaged by `nix/helpers.nix` and joined into the
  default package; their tests are `tests/test_rex_*.py`, `tests/rex-*.sh`
  (run by `tests/test_rex_hooks.py`) and `pi/axon.test.ts`. The inbox directory
  `/tmp/pi-wake-*` is `PI_INBOXES` in `tabs.py`: change both together.
- `nix/tabs.nix` - `programs.axon-tabs`: the tab settings file, `standalone`
  (the `axon` command and the close pass without the daemon), `helpers` (one
  wrapper per helper command plus the zsh integration) and the read-only
  `piExtension` path.
- `src/axon/cli.py` - the `axon` entry point; hands the tab commands to
  `tabs.py` and imports `main.py` only for the others.
- `src/axon/accounts.py` - `agent-account`: the account list, per-account
  quota-axi reads and `run`, which starts Claude or Codex on the first account
  with usage left. `nix/home.nix` installs it and links shared account-home
  entries.
- `src/axon/schedule.py` - incremental indexed stream reads, newest-event
  selection and offline IANA zone lookup. A serialized atomic cache binds its
  checkpoint, selection and future observations to hub/stream. Share snapshots
  for 30 seconds; catch up before delivery. Incomplete reads never advance state.
  Generation changes, damaged cache and a selected fix made future by clock
  rollback rebuild from the archive. At most 10,000 distinct future timestamps
  and 8 MB of cache are retained; exceeding capacity holds automatic work.
- `src/axon/triggers.py` - recurring rule sources, local restart-safe
  incident state and create-only task requests. Each rule uses normal dispatch
  eligibility and launch receipts through the Soma consumer. Disk rules with
  `step_bytes` run one cleanup at a time: drops during it are its own, and its
  completion sets the level the next alert must cross.
  `close_after_seconds` is copied into the rule's state; the watch loop
  (`Dispatcher.close_finished`) closes the finished tab.
  Reuse the newest live Codex or Claude worker from the same disk rule across recovery and Rex moves. Verify its exact block before sending.
  Claude follow-ups go through `tabs.deliver` and count as accepted once the transcript shows them.
  Worker receipts named in trigger state outlive their closed tasks, so the next alert can find the tab.
  Only local trigger state links the previous task to the current one.
- `src/axon/main.py` - the watch loop and CLI, including trigger commands.
- `nix/darwin.nix` - `services.axon` (generic options only).

## Rules

- **Rows are the truth; events are wake-ups.** Every decision re-reads the row;
  startup and any failed pass reconcile all `Requested` rows; a batch is ACKed
  only after its pass succeeded. Writes are revision-checked patches from a
  fresh read; a row no longer `Requested` keeps the other writer's value.
- Pending requests respect due dates, open dependencies and explicit pause/defer
  markers in the title, notes or body. Missing/malformed dependencies or dates fail closed without
  changing the task. Historical pause markers require explicit clearance. Quiet
  long polls and a bounded 30-second reconciliation recheck held requests. `time_zone` and `day_start_minutes` select the
  task calendar; absent timezone uses the host local zone.
- `handoffs.py` atomically retains blank/delivering/delivered phases in the
  configured state directory. Automatic receipts retain origin intent and
  settlement in the same atomic write; legacy plain phases are explicit.
  A stable per-task flock serializes watch/once delivery; never unlink lock files
  while a process can hold them. After startup, recheck eligibility and the row
  revision immediately before prompting. Held blank agents are reused across
  restarts; acknowledged prompts never repeat. Receipt writes flush the file,
  rename, then flush the parent directory; namespace entries are flushed too.
  Darwin uses F_FULLFSYNC without an unsupported-operation downgrade. Sync
  failures propagate and prevent new delivery. Restart tests are not power-loss
  proof. An uncertain prompt stays pending
  for operator reconciliation through Rex and Soma, never an automatic resend.
- Automatic due dispatch is opt-in (`due_tasks_enabled`) and requires an explicit
  earliest date (`due_tasks_since`). Only blank-dispatch, dated AI To Do tasks
  without session history qualify. Use 05:00 in the newest valid live fix
  timezone regardless of fix age, preserving explicit instants and stored dates.
  Failed reads/missing location hold automatic work; credential failures back off
  an hour. Explicit requests retain their existing calendar. `due-preview` never
  patches tasks or launches agents. All existing holds and receipts apply.
- **Never launch twice.** The worker name is derived from the task id; an
  existing worker receipt is adopted. `Failed` is terminal until someone sets `Requested`.
  `retry-failed --apply` does that in bulk only for eligible failed explicit
  dispatches with a blank receipt and no existing session.
- **Outcomes live on the row** (`dispatch`, a `notes` line), not only the log.
  Configured failure notifications run after a successful Failed patch and
  contain the task ID only. Notification errors leave the task state intact.
  The optional healthcheck reports only the count of open Failed dispatches
  and of requests held over 30 minutes for quota (with the hold reason).
  Configure a separate check with a credential scoped to just that check.
- The app names no secret store and no machine path; the consumer's config
  supplies hub URL, subscription id, credential command, Rex session.
- The default prompt preserves assigned task lanes while waiting for user action;
  lane means who will do most of the work. Only an explicit user instruction
  changes an assigned lane, including correction of an initial misclassification.
- The default prompt is product text; a user's prompt is state in
  `promptFile`, never a repo change.

## Service contract (Soma)

Consumer of the Soma hub through its supported API with its own enrolled
profile credential (`axon-v1`): `subscriptions:consume:<id>`,
`tables:read:tasks` (the hub requires a whole-table read for a subscription
consumer), column reads `id,updated_at,hub_at,dispatch,notes` and patches of
`dispatch,notes,due_date` only (`due_date` for routed messages), `tables:read:agents` (required agents and title aliases)
`tables:write:agent_sessions` (one registry row per launched session) and,
on `agent_sessions`, column reads `id,updated_at,hub_at,status,display,task_ids`
with patches of `status,display,task_ids` (the row is marked Completed when
its task closes). Automatic due dispatch additionally requires the consumer's
exact `streams:read:<location-stream>` grant. No files or other tables.
`agent-dispatch-tasks-v1` and `agent-dispatch-rule` are the Soma creation
policy's identifiers, bound to its revision. Opt-in trigger rules additionally need task
creation through the app's exact revision-bound Soma policy. The token lives
in the Mac's login Keychain; rotating or revoking it touches only this job.
Rex, quota-axi and the agents are the user's own installs on the same Mac.

## Development

uv + pytest + Ruff, venv and bytecode outside the iCloud checkout (justfile).
`just test` (fake hub via `httpx.MockTransport`, scripted fake backend in `tests/fakes.py`, then `bun test pi`),
`just check` (Ruff + `nix flake check`), `nix build`. TDD; mutation-test new
branches. Deploy = push, then bump the flake input in the consumer's nix-config
and rebuild that Mac; verify `launchctl list com.alexmiller.axon` and
the log (`just logs`).
