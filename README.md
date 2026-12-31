# Axon

Sends a task straight to an AI coding agent. Mark a Soma `tasks` row with
`dispatch = Requested` (Synapse does it for a capture whose `$` context is
exactly `agent`) and, within about a second, an always-on Mac opens a new
Rex pane, starts an agent there and hands it the task. The row moves to `Started`, or to `Failed` with the reason
appended to its notes.

The hub never connects to the Mac: the job holds an outbound long poll on a hub
subscription (`durable-pull-v1`) over `tasks.dispatch`.

## Experimental Codex delivery for Rex

`axon-rex-codex` targets an existing Codex thread on an explicitly
selected local app-server Unix socket. Use a dedicated app-server and attach
the Rex Codex TUI to that same server (`codex --remote unix://<socket> resume
<uuid>`). The thread must already be loaded. Use a private state directory and
a unique request ID for each intended delivery. Supply the prompt on stdin
with `--submit`. Calling without `--submit` only checks the outcome.

```sh
axon-rex-codex --socket "$CODEX_SOCKET" --thread "$THREAD_UUID" \
  --request "$REQUEST_ID" --state-dir "$RECEIPT_DIR" --submit < prompt.txt
axon-rex-codex --socket "$CODEX_SOCKET" --thread "$THREAD_UUID" \
  --request "$REQUEST_ID" --state-dir "$RECEIPT_DIR"
```

The receipt is flushed before a queue request can leave. Codex queues the prompt
by exact native thread and starts it when its own state permits. The command
reports `queued` while the correlated message is pending and `accepted` only
when the corresponding native user message appears in an identified turn.
`held` means the command refused to send. `uncertain` requires reconciliation.
A rerun with the same request ID and state directory never resubmits input,
even with `--submit`. Keep the same state directory across restarts: clearing
receipts clears this protection. Aged-out or unobservable evidence stays
uncertain. The CLI uses an experimental app-server API verified against Codex
0.167.0 and is separate from the Soma watch command.

### Rex dispatch runtime

New Codex and Claude workers open in the configured Rex session. The
service starts a dedicated Codex app-server on a private Unix socket. Select a full Rex session ID
through `rex.session`, or an existing label that resolves to exactly one ID.

For manual fixtures use a separate test hub and state directory:

| Setting | Meaning |
| --- | --- |
| `AXON_RUNTIME=rex` | Enable the Rex backend for Codex and Claude |
| `AXON_REX_SOCKET` | Absolute local Rex socket path |
| `AXON_REX_CODEX_SOCKET` | Absolute socket path for a dedicated Codex app-server |
| `AXON_REX_SESSION` | Full Rex session ID or unique existing label |
| `AXON_REX_CREATE_SESSION` | Create the configured label on the first eligible dispatch if it is missing |

The consumer saves a launch receipt before worker creation. Codex uses its
native input queue. Claude uses its native initial prompt with a fresh exact
session ID and a private task-instructions file. Its normal interactive
permission UI stays in the Rex pane. The consumer marks Started only after
matching native acceptance. Claude stays pending if its native account is
signed out; credentials are app-owned.

Codex shell tools execute in the app-server environment. The initial task
prompt carries the exact Rex block ID for operations that require its pane.
When the `rex-tab-title` helper is on the service PATH, Dispatch asks it
to restore the conversation title and includes naming instructions only for
an unnamed tab. Manual names take precedence. Helper failures do not block delivery.

A lost Rex reply can be reconciled against a unique receipt-tagged pane.
A lost session-creation reply is reconciled against the exact unique session label
before launching a worker. Existing workers keep the original session recorded
in their receipt when the configured destination changes.
A missing or ambiguous pane, unknown native thread creation, or a replaced
socket holds the request. Keep receipts and verify exact ownership before
any manual recovery. Uncertain receipts are never automatically relaunched.

## Row contract (`tasks`)

| Column | Writer | Meaning |
|---|---|---|
| `dispatch` | anyone / job | `Requested` = open an agent session; `Started` and `Failed` are written only by this job |
| `notes` | job (append only) | on `Failed`: `Axon <time>: <reason>` |
| `title`, `lane`, `status` | read | `lane = Me` and closed tasks are refused (`Failed`) |
| `due_date`, `blocked_by_ids` | read | future tasks and tasks with open or missing blockers remain Requested |

Tasks with explicit PAUSED, DEFERRED, USER-DEFERRED, ON HOLD or Resume only when
markers at the start of a title, note or body line (including Markdown headings)
stay pending, including historical markers.
Clear the hold explicitly before requesting work; the consumer never infers a
resume from ambiguous prose. Invalid dates/dependencies and unknown statuses
also stay pending. Quiet long polls and a 30-second check during event bursts
recheck pending requests, so reaching a due
time or completing a blocker does not require resubmission.

Date-only dues use the host local calendar, or `AXON_TIME_ZONE` (IANA)
and `AXON_DAY_START_MINUTES` (0 through 1439). Floating times use that
zone; timezone-qualified instants retain their exact time. Match the producer
calendar during rollout. Holds never change task status, deadlines, lanes or notes.

Set `Requested` again to retry a `Failed` task. A task whose agent is still
running (worker name `task-<first 16 hex of the id>`) is adopted, never
launched twice.

## Automatic due tasks (opt-in)

Set `AXON_DUE_TASKS_ENABLED=true` and
`AXON_DUE_TASKS_SINCE=YYYY-MM-DD` to admit an explicit earliest due
date. The module exposes `dueTasks.enable`, `dueTasks.since` and
`dueTasks.locationStream` (default `location`). It defaults off; existing
explicit requests keep their configured task-calendar behavior.

Automatic dispatch selects dated, live `To Do` tasks in lane `AI` whose dispatch
and agent session history are blank. It uses 05:00 in the timezone of the newest
valid live OwnTracks fix in the configured Soma stream. The event timestamp
(`tst`), not arrival order, chooses the fix. Old fixes remain usable indefinitely;
missing location or a failed stream read holds automatic work. Coordinates are
resolved locally with [tzfpy](https://github.com/ringsaturn/tzfpy), without sending
them to a geocoder. Its simplified timezone boundaries can differ near a border.
The host's IANA timezone database handles daylight saving.

A date-only task becomes eligible at 05:00 on that date. A timestamp uses the
later of that local morning and its explicit instant; floating timestamps use
the location zone. Dates are never rewritten. Outages or blockers can delay an
attempt; once eligible again, an overdue task is attempted once. Reconciliation
runs at most about 30 seconds apart while healthy, in addition to scan and agent
startup time. No-quota automatic tasks stay pending for a later pass. Prior
attempts, Failed/Started rows, task history, all existing holds and uncertain
receipts prevent automatic relaunch. Explicit `Requested` remains the retry path.

The same task is handed directly to the existing agent pipeline and moves to
`Started` after delivery. No new task or Synapse classification is created, and
agent delivery does not complete the task. Blank/delivering/delivered receipts
protect automatic deliveries across restarts too. Automatic receipts retain
origin intent and settlement state atomically with the phase; old plain receipts
remain explicit. A stable per-task advisory lock serializes watcher and CLI
mutations. Do not remove lock files while a process may be running.

`axon due-preview` prints currently eligible IDs, titles and due dates,
without patching tasks or launching agents. Missing location/access makes preview
fail with a nonzero exit instead of reporting an empty backlog. Diagnostics use
stderr, separate from the JSON result. It enables evaluation only for that
invocation and still requires an explicit `dueTasks.since` or environment cutoff.
Review its exact candidate set before enabling the daemon. A preview is a
snapshot: edits and clock changes are rechecked before actual delivery.

The consumer needs **one additional exact grant**:
`streams:read:<configured-location-stream>`. This permits only the stream's
supported read APIs. Use the app's own enrolled credential, never an operator
credential or another consumer's token. The reader drains indexed changes at
least every 30 seconds while needed and catches up immediately before automatic
delivery. It commits a checkpoint, selected timestamp/zone and future observations
together after a complete successful read. HTTP 413 retries the same page at
smaller limits down to one object. Failed reads retain the last complete state.
The snapshot is shared across candidate evaluations. The first read reconstructs
history once; restart resumes the saved checkpoint. No coordinates or credentials
are cached on disk. A rejected credential backs off for one hour for automatic
work, leaving the explicit request loop available.

Source installation, consumer grant enrollment and initial backlog activation
are separate operations. Keep the scheduler disabled until the package/module
checks, stream access and reviewed candidate floor are verified.

## Which agent

1. A task whose `agent_id` names a row of the hub's `agents` table gets exactly
   that agent (harness, model, effort). While that agent's provider has no
   usage left, or the row cannot be read, the task stays pending: no other
   agent takes it.
2. Otherwise an agent name from the `agents` table found in the title wins
   (whole words, longest first, no quota check). While the table cannot be
   read, the configured `agents` option applies (built in: `codex`).
3. Otherwise Claude with its configured model (or the alias set by
   `defaultAgent`) when [quota-axi](https://github.com/kunchenguid/quota-axi)
   shows its provider at or above `minQuotaPercent` (1), else the fallback
   (`codex`) by the same test. Claude counts as available when any configured
   Claude account is; Codex reads the first Codex account, the one the app
   server runs on.
4. Neither: the request stays `Requested` and starts on the first pass after
   usage returns.

Each launched session is recorded as a row of the hub's `agent_sessions` table:
the harness's own conversation ID as the row ID, the task, agent, model, host,
launch folder and Rex block. Once the task is Completed or Canceled the row is
marked Completed. A failed registry write never fails the launch.

## Routing a message to a task

Another service on the same Mac that has something for a task's agent (mail
arrived, a watch fired) runs:

```sh
axon route <task id> --key <unique key> --say "<text for the agent>"
```

The command only queues the message in the state directory and needs no hub
settings; the same key is queued once. On its next pass (at most about 30
seconds) the daemon makes one delivery attempt (see "Conversations and Rex
tabs") to the newest conversation recorded on the task, reopening a closed one.
When no conversation can be resumed it appends the text to the task's notes,
sets `dispatch = Requested` and pulls a future due date to today, so a new agent
starts with the message. A paused task or a busy conversation keeps the message
queued for the next pass; a closed or unknown task drops it. A send whose
outcome is unknown is never repeated: its queue file is kept beside the queue
as `<key>.uncertain`. `--say` goes into notes and prompts
verbatim: pass a pointer to the content (an ID, a command to run), never the
untrusted content itself.

## Conversations and Rex tabs

Axon owns getting text into an existing agent conversation and the Rex tab that
conversation lives in. These commands use the standard library only and keep
their state in `rex/` under the state directory (`AXON_STATE_DIR`, else
`$XDG_STATE_HOME/axon`, else `~/.local/state/axon`). The daemon, the hooks and
every caller must see the same state directory.

```sh
axon deliver claude|codex|pi SESSION --say TEXT [--cwd DIR] [--id ID] [--resume]
axon waiting claude|codex|pi SESSION [--source NAME] [--kind KIND]... [--keep-open]
axon waiting claude|codex|pi SESSION --clear
axon rex-hook claude|codex|pi start|stop
axon whoami        # the calling conversation: AGENT SESSION CWD
axon register-pi
```

`deliver` makes one synchronous attempt and prints a one-line reason on stderr
when it does not exit 0:

| Exit | Meaning | Caller |
| --- | --- | --- |
| 0 | Delivered, handed to the agent's own queue, or the closed conversation was reopened with the text as its prompt | done |
| 75 | Busy, nothing was sent: a turn is running, a dialog is open, the user is typing, the pane is gone while the conversation still runs somewhere, the Pi inbox is busy or gone, or reopening failed before launch | try again later |
| 4 | The conversation cannot be resumed on this Mac: no transcript, or nowhere to reopen it | do not retry |
| 1 | Outcome uncertain | never send again |

- **Claude** gets the text typed into its Rex pane, followed by Enter, when the
  pane's last turn ended and its input box is empty. The pane is the one whose
  turn hook most recently reported the conversation. Axon never types into a
  pane whose recorded conversation or foreground program differs. When the pane
  is gone, the conversation is reopened in a new Rex tab with the text as its
  prompt, but only on proof that no Claude process on this Mac has it open. It
  reopens in the folder and Rex session recorded when Axon closed its tab, else
  in `--cwd`, else in the home folder; when that Rex session no longer exists,
  in the session named by `AXON_REX_REOPEN_SESSION` (created if missing), else
  Rex's default. `AXON_CLAUDE_COMMAND` is the JSON argument list that starts
  Claude (default `["claude"]`).
- **Codex** gets `codex queue --thread SESSION --message TEXT`, with `--resume`
  when asked. A queue command that fails or times out after it started is
  uncertain.
- **Pi** gets the text through the inbox socket its extension registered with
  `axon register-pi` (`AXON_PI_SOCKET`); `--id` lets the inbox recognise a
  message it already accepted.

`waiting` records what a conversation is waiting on; the caller sends the full
current set on every change, or `--clear`. Each caller names itself with
`--source` (default `default`) and replaces only its own set; the tab follows
all of them together. A `deliver --id ID` that succeeds ends the wait whose
source is `ID`, so a service that reports a wait under the id of the message
that will answer it needs no second call. Register `axon rex-hook AGENT start`
on the agent's turn start (`UserPromptSubmit`) and `axon rex-hook AGENT stop` on
its turn end (`Stop`); Codex and Claude pass the hook payload on standard
input, Pi calls them from its extension with `PI_SESSION_FILE` set. From these
Axon manages the tab:

- A single-pane tab moves to the Rex session **Review Pending** while
  the kind `review` is waiting, and to **Wake Pending** for other waits
  (`AXON_REX_REVIEW_SESSION` and `AXON_REX_WAIT_SESSION` rename them). When
  nothing is left it returns to its original session without taking focus.
  Turn hooks retry missed moves. Split tabs and tabs moved by hand stay put.
- A Codex app-server session without `REX_BLOCK` is matched to the single local
  `codex --remote unix://... resume <thread>` client, verified as the pane's
  foreground process. Missing or ambiguous clients leave tabs in place.
- Once a minute the daemon closes each parked Claude tab that has waited
  `AXON_CLOSE_AFTER` seconds (default 900; `0` never closes) since it was
  parked and since its last turn ended. A tab stays open while a shell command
  started by that Claude is running, while a turn is running or the input box
  holds text, and when the wait was recorded with `--keep-open`. Codex and Pi
  tabs stay parked. The next `deliver` reopens the conversation where it was.

Each `AXON_*` setting named above can also be a key of
`$XDG_CONFIG_HOME/axon/tabs.json` (`rex_reopen_session`, `claude_command` as a
list, `rex_review_session`, `rex_wait_session`, `close_after`); the environment
wins. The home-manager module `homeModules.tabs` writes that file. On a Mac
without the daemon its `standalone` option installs `axon` and runs `axon sweep`
once a minute, the same close pass the daemon makes.

### Rex tab helpers and agent hooks

The package also ships the helpers an agent session in a Rex pane uses:

| Command | Does |
| --- | --- |
| `rex-tab-title [--block ID] task 'Two Words' --resume-id ID` | names an exact Rex tab and keeps manual names |
| `rex-close register\|close --agent claude\|codex\|pi` | proves the conversation owns its Rex block before closing it |
| `axon-rex-session-start claude\|codex` | `SessionStart` hook: registers the block's owner and asks the agent to title an unnamed tab |
| `axon-rex-title-stop [prompt]` | Claude `Stop` hook (blocks the first stop of an unnamed tab) and, with `prompt`, `UserPromptSubmit` hook (reminds the agent to name it) |

Hook registrations for a Rex pane:

| Event | Claude | Codex |
| --- | --- | --- |
| `SessionStart` | `axon-rex-session-start claude` | `axon-rex-session-start codex` |
| `UserPromptSubmit` | `axon rex-hook claude start`, `axon-rex-title-stop prompt` | `axon rex-hook codex start` |
| `Stop` | `axon rex-hook claude stop`, `axon-rex-title-stop` | `axon rex-hook codex stop` |

Pi loads `share/axon/pi/axon.ts` from the package as an extension. It opens the
session's inbox, registers it with `axon register-pi`, calls the turn hooks and
`rex-close register`, and asks for a tab title. Another extension reports an
open approval dialog with `pi.events.emit("axon:approval", 1)` and `-1` when it
closes; the inbox answers busy meanwhile.

`homeModules.tabs` installs all of this with `programs.axon-tabs.helpers = true`:
one wrapper per command, so it sits beside the daemon's `axon` and
`agent-account` on any Mac, plus the zsh integration that titles a Rex tab after
the running command. The read-only option `programs.axon-tabs.piExtension` is
the extension's store path for whatever links Pi's extensions.

### A task that requires a Pi agent

When a Requested task's `agent_id` names an agent whose harness is Pi, Axon
continues the task's own Pi session (the newest resume line in `agent_sessions`
must be `cd DIR && pi --session FILE`) on that agent's model. It never starts
another agent in its place and never opens a session twice.

| The session is | Axon |
|---|---|
| closed | opens it in a new Rex tab: `AXON_PI_COMMAND` (`piCommand`, a JSON argument list, default `["pi"]`) plus `--session FILE --model MODEL -- PROMPT` |
| open on that model | sends the prompt through its inbox |
| open on another model | holds the task and tries again each pass |

Axon learns whether a session is open by asking the inbox of every Pi running
in a Rex tab; each answers with its state, process and model. A Pi outside Rex
has no inbox and is not seen. A Pi whose extension cannot answer (started before
the extension knew the question) holds the task until that tab is restarted.

A running Pi cannot change models. To let Axon close such a tab while it is idle
and reopen it, create the empty file `<state>/pi-restart/<task id>`. Axon then
closes the one Rex tab whose foreground process is that Pi and reopens the
session on the next pass once it is gone. Busy, unknown or ambiguous: it holds. One prompt is sent
per task and day (`<state>/pi-sent/`).

## Accounts

`agent-account` runs Claude or Codex on a signed-in account with usage left.
Accounts are listed in preference order in
`$XDG_CONFIG_HOME/agent-accounts/config.json` (or `$AGENT_ACCOUNTS_CONFIG`):

```json
{"min_percent": 5, "accounts": [
  {"name": "claude-1", "provider": "claude"},
  {"name": "claude-2", "provider": "claude", "home": "~/.claude-2"}]}
```

A `home` is that account's `CLAUDE_CONFIG_DIR` or `CODEX_HOME`; leave it out
for the agent's default login. Without the file there is one default account per
provider.

```bash
agent-account status                        # percent left on every account
agent-account run claude [args...]          # first account with usage left
agent-account run claude --account claude-2 --resume <id>   # a pinned account
```

`run` sets `AGENT_ACCOUNT` to the chosen name and replaces itself with the
agent. When no account has usage left it still starts, on the first account. A
`CLAUDE_CONFIG_DIR` or `CODEX_HOME` set by hand (without `AGENT_ACCOUNT`) is
left alone. Readings are cached for 60 seconds.

The home-manager module `homeModules.agent-accounts` writes the config, installs
`agent-account`, and links the shared parts of `~/.claude` (or `~/.codex`) into
each extra home: conversations, settings and instructions are shared, so any
account can resume any session; logins stay separate. With `routeClaude` it also
installs a `claude` command that runs every Claude start through
`agent-account` (set `claudeCommand` to the real executable). Sign in to each extra account once
with its home set (`CLAUDE_CONFIG_DIR=~/.claude-2 claude`, then `/login`).
Dispatch starts every Claude worker through `agent-account run claude`.

The agent starts bare in the tab, Axon waits for it to be idle, then
sends the prompt.

## The prompt

The default prompt keeps the assigned lane while waiting for a user command,
purchase, sending, decision, test, approval or review. Lane records who will do
most of the work. The agent documents pending user actions in notes and leaves
the task open; changing an assigned lane requires explicit user instruction,
including correction of an initial misclassification.

`~/.config/axon/prompt.md` (the `promptFile` option) is user state:
absent means the built-in default, which tells the agent to load the `soma`
skill, read the task in full, start it per the soma-map session-task workflow
(status In Progress plus its resume line), do the work, propose first for
design or outward-facing work, and never close its own tab. `{task_id}` and
`{title}` are filled in. To customize:

```bash
axon prompt > ~/.config/axon/prompt.md   # then edit
```

## Install

The flake exports the package and `darwinModules.default`:

```nix
services.axon = {
  enable = true;
  user = "<login user>";
  hubUrl = "https://<hub>";
  subscriptionId = "<subscription id>";
  credentialCommand = [ "/usr/bin/security" "find-generic-password" "-s" "axon" "-a" "hub" "-w" ];
  # timeZone / dayStartMinutes must match the producer calendar.
  # agents / defaultAgent / fallbackAgent / minQuotaPercent / promptFile / cwd: see nix/darwin.nix
};
```

It runs `axon watch` as a kept-alive launchd user agent in the login
session (so it can read the Keychain and reach the user's Rex server); the log
is `~/.local/state/axon/axon.log`. `rex`, `quota-axi` and the agents
must be on the daemon's `path` (default: the user's and the system's Nix
profiles). Claude quota needs quota-axi's one-time Keychain grant
(`quota-axi --allow-keychain-prompt` from a desktop terminal).

## Persistent triggers

Axon can create a requested task when a condition changes or an
event occurs. The existing dispatch consumer opens the agent and records
acceptance.

On macOS, declare rules in the app's nix-darwin module:

```nix
services.axon.triggers = {
  disk-cleanup = {
    intervalSeconds = 60;
    taskTemplate = "<soma-task-id>";
    closeAfterSeconds = 120; # Default null leaves the finished tab open.
    source = {
      type = "disk";
      path = "/System/Volumes/Data";
      below_bytes = 5000000000;
      step_bytes = 1000000000;
      rearm_bytes = 6000000000;
    };
  };
  weekly-review = {
    enable = false; # Configure and preview before enabling.
    taskTemplate = "<soma-task-id>";
    source = {
      type = "schedule";
      time = "09:00";
      timezone = "America/New_York";
      weekdays = [ 0 ]; # Monday is 0.
      catchup_seconds = 900;
    };
  };
};
```

`axon trigger preview NAME` reports the current source reading
without writing state or contacting Soma. `trigger status NAME` shows
the last retained reading and task ID. `trigger run NAME` evaluates the
rule and may create a task. Outside Nix, set
`AXON_TRIGGER_FILE` to the path of a JSON object keyed by rule
name. Each value has `source`, `task_template` and optionally
`close_after_seconds`. Invoke `trigger run` with
your scheduler. Only run one installed rule per name on a host.

- A disk or command condition opens one incident. The same rule can fire
  again once the prior task is complete, canceled, removed, or its launch
  failed, and the check is clear. A reading between disk thresholds keeps
  the active incident.
- With optional `step_bytes`, a disk rule fires at or below each new
  positive level (5, 4, 3, 2 and 1 GB above). A single reading crossing
  several levels creates one task. Every drop while a task is open belongs to
  that task. Once it is done, the next task needs a drop to a level below where
  it left the disk. A task whose launch failed does not absorb later drops.
  Reaching the rearm value resets the levels. State survives process restarts.
  Rex prefers Codex when quota permits and the title names no agent. Each
  alert has its own task and delivery receipt. The rule remembers its last
  32 incident IDs across recovery. It sends one prompt to the newest open
  Codex or Claude worker whose agent has quota left, including tabs moved
  to another Rex session. A Claude tab gets it typed once its running turn has
  ended and its input box is empty; until then each pass tries again. If no
  worker is open, normal dispatch starts one replacement. To include an existing cleanup conversation,
  use `axon trigger remember RULE --task TASK_UUID` with its
  verified dispatch task ID. This changes only the rule's candidate list.
- With `closeAfterSeconds` (`close_after_seconds` in JSON), the daemon closes
  the rule's Rex tab that long after its newest task is completed or canceled.
  It waits for the agent's turn to end and for the same quiet time since that
  turn. A Claude tab with a typed draft or a running shell command stays open.
- A schedule fires once per local occurrence. It considers the most
  recent occurrence within its catch-up window. It skips nonexistent
  spring clock times and uses the first occurrence when the clock falls back.
- A `command` source takes `argv` and optionally `timeout_seconds` (default
  15). Reuse an installed, read-only check. The runner executes its argument
  vector directly. With `format = "exit-status"`, 0 means matched, 1 means
  clear, and other exit codes mean unavailable. With the default JSON
  format, print an object with `state` set to `matched`, `clear`, `hold`,
  `unavailable`, or `event`. An event also needs a stable string `id`.
  For workflow events, use the run and attempt IDs together. An unavailable
  reading never rearms a condition. Configure credentials through the check's
  own supported auth path.
- Task templates are live Soma task rows. Use a completed or canceled source
  row to keep the template out of ordinary dispatch. The runner copies its
  title, notes, body, links, tags, projects, and dependencies when present.
  New tasks use the dispatcher's configured logical date and start as High,
  AI, To Do, and Requested. Edit task instructions in Soma.
- The rule saves a pending creation intent before sending it. Retries use
  the same occurrence and target ID through Soma's policy-bound
  `/v1/rows/create` route. Soma records the source template and never edits an
  existing task during creation. Choose a new rule name when changing its hub
  or source type.
- Use the bundled `src/axon/task_creation_policy.json` as the
  `agent-dispatch-tasks-v1` entry in Soma's service-owned
  `ROW_CREATION_POLICIES`. Add the exact `rows:create:agent-dispatch-tasks-v1:<revision>`
  grant alongside the normal dispatch scopes and enroll the consumer with
  that profile. Verify `/v1/session` advertises the current policy under
  `capabilities.rowCreation`. Never grant table-wide write access for triggers.
  A rejected creation is logged and the pending intent is retained for retry.

## Service setup (once per hub)

1. Catalog `tasks.dispatch` (select `Requested` / `Started` / `Failed`).
2. As the hub operator create the subscription:
   `POST /v1/subscriptions {"label": "Axon", "sources": [{"table": "tasks", "columns": ["dispatch"]}], "start": "now"}`.
3. Add an enrollment profile with exactly these grants and redeploy the hub:
   `subscriptions:consume:<id>`, `tables:read:tasks` (the hub requires a
   whole-table read to consume a subscription),
   `tables:read:tasks:{id,updated_at,hub_at,dispatch,notes}`,
   `tables:patch:tasks:{dispatch,notes}`.
4. Enroll headlessly and approve the printed link:
   `soma login --profile <profile> --name "Axon <machine>" --start <state>`,
   then `soma login --claim <state> --wait` prints the token once.
5. Store it in the Mac's login Keychain from the desktop session (ssh sessions
   cannot write the Keychain), passing it to `security -i` on stdin:
   `add-generic-password -A -U -s axon -a hub -w <token>`. Then
   `launchctl kickstart -k gui/$(id -u)/com.alexmiller.axon`.

A replacement Mac enrolls a new credential; revoke the old one at
`<hub>/login/devices`.

## Develop

`just test`, `just check`, `just fmt`; `just dev` runs the watcher and
`just run` one reconciliation pass with your `AXON_*` environment.
Tests drive the job against an in-process fake hub and a scripted fake backend.

Run `REFLEX_REPO=<checkout> just test` to include the real Reflex occurrence-to-dispatch contract regression. It is skipped without the separate producer checkout.

Delivery phases live under the configured state directory. An agent started
without a task prompt is retained as blank when a startup-time edit holds work;
a later eligible request reuses it, including after a daemon restart. The task
and dependencies are checked after the idle wait, with a final row revision
check before delivery. Acknowledged prompts are never replayed. If a prompt's
acknowledgement is lost, delivery remains uncertain and Requested: inspect the
existing Rex pane and reconcile the Soma dispatch outcome using actual
evidence. Never clear the receipt or retry the prompt blindly. This avoids
replaying work whose delivery cannot be proven either way.

Only null/empty string (and list/JSON-array forms for dependencies) normalize as
empty scheduling fields. False, numeric zero, objects and other malformed values
remain held rather than being treated as absent.

Receipt writes synchronize the file, atomically rename it, then synchronize its
parent directory before permitting work delivery. The receipt namespace entry
is synchronized in the configured state directory too. macOS additionally uses
`F_FULLFSYNC` for these barriers; unsupported operations and I/O failures
propagate rather than silently weakening the protocol. No agent is created if
the initial blank receipt cannot pass its barriers. A failure after installing
an uncertain-delivery receipt leaves it pending, never automatically resent.

Ordering/failure-injection and process-restart tests verify software behavior,
not physical power-loss survival. Storage hardware/filesystem guarantees still
apply; Apple describes forced flushes as best effort. See Apple's
[fsync manual](https://developer.apple.com/library/archive/documentation/System/Conceptual/ManPages_iPhoneOS/man2/fsync.2.html)
and [storage guidance](https://developer.apple.com/documentation/xcode/reducing-disk-writes).

## Retry failed dispatches

Run `axon retry-failed` on the dispatch host to preview the failed
explicit dispatches that can safely be handed back to the queue. Run
`axon retry-failed --apply` to set those rows back to Requested; the
watch service performs the next attempt on the same task IDs.

The command requires a blank handoff receipt and a still-eligible row without
an existing session. An uncertain or delivered receipt, a missing receipt,
an automatic due-task failure, a hold, or a concurrent edit keeps the row out
of that run. The dispatcher still records Started only after the agent accepts
the prompt. A failed row remains in Soma with its failure details.

## Failure notifications

Configure `AXON_FAILURE_NOTIFICATION_COMMAND` as a JSON argv array
(Nix: `services.axon.failureNotificationCommand`) to alert after a
task transitions to Failed. The command reads a short message with the Soma
task ID from stdin. Capture text, task titles and error details stay in Soma.
A command that reports an error or exceeds 45 seconds is logged. The Failed
task remains available for review and retry.

Configure `AXON_REPLICA_SYNC_COMMAND` as a JSON argv array (Nix:
`services.axon.replicaSyncCommand`, for example `["soma" "sync"]`)
when agents read tasks from a local replica. It runs right before each prompt,
so a row created on the hub moments earlier is already local when the agent
looks it up. A failure or a run over 60 seconds is logged and delivery goes on.

For grouped incident emails and missed-heartbeat alerts, configure
`AXON_HEALTHCHECK_URL_COMMAND` (Nix:
`services.axon.healthcheckUrlCommand`). The command returns a
dedicated Healthchecks-compatible HTTPS ping URL. The watch loop reports
health about once a minute after it reconciles the queue. Open failed
dispatches and retries awaiting agent acknowledgement send a failure ping
with a count, as does a request held over 30 minutes because no agent
account has usage left. A healthy pass sends a success
ping. Alert delivery and grouping are managed by the monitor. Configure its
timeout to allow for the time a surge of requests can spend starting agents.

### Location checkpoints

Automatic due dispatch requires the hub's indexed stream reader. The owner advances
one metadata-only bootstrap page with `soma stream index <stream>` until `complete`
is true; `--reconcile` repeats inventory without invalidating checkpoints. The
existing records endpoint and exact stream read grant are used. An unready index
holds automatic work immediately. Dispatch retains a private `location.json` in
its configured state directory, containing a checkpoint, selected timestamp/zone
and pending future observations, with no coordinates or credentials. All pages
must complete before the cache is replaced; daemon and previews serialize access.
A server checkpoint reset or damaged cache rebuilds safely. A future phone timestamp
is retained and becomes eligible when the evaluation clock reaches it. Equal event
times use entry ID and array offset as deterministic ties. More than 10,000 distinct
future timestamps or 8 MB of state holds work with a capacity error instead of
silently dropping observations. A backward clock change only requires replay if
it makes the selected location future. Preview never activates automatic dispatch.
