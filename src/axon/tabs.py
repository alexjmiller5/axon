"""Text into an agent conversation, and the Rex tab that conversation lives in.

axon deliver AGENT SESSION --say TEXT [--cwd DIR] [--id ID] [--resume]
    One attempt to put TEXT into that exact conversation. Exit 0 delivered,
    75 busy and nothing was sent, 4 cannot be resumed on this Mac, 1 uncertain:
    never send again.
axon waiting AGENT SESSION [--kind KIND]... [--keep-open] | --clear
    What the conversation is waiting on now; its tab is parked or returned.
axon rex-hook AGENT start|stop    turn hook of an agent running in a Rex pane
axon register-pi                  save this Pi session's verified inbox socket

Standard library only: agent hooks run this on every turn.
"""

import argparse
import fcntl
import glob
import hashlib
import json
import os
import re
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

DELIVERED, UNCERTAIN, CANNOT_RESUME, BUSY = 0, 1, 4, 75
AGENTS = ("claude", "codex", "pi")
CONVERSATION_ID = r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}"
REX_BLOCK_ID = r"block:[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"
SGR = re.compile(r"\x1b\[([0-9;]*)m|\x1b\[[0-9;?]*[A-Za-z]")
REX = ["rex", "--autostart=false", "--timeout=2s"]
PI_INBOXES = "/tmp/pi-wake-*/inbox"  # where Pi's extension listens
REX_ERRORS = (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError)


def state():
    root = os.environ.get("AXON_STATE_DIR") or (
        Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state") / "axon"
    )
    return Path(root) / "rex"


def setting(name):
    """AXON_<NAME> from the environment, else `name` in ~/.config/axon/tabs.json."""
    value = os.environ.get(f"AXON_{name.upper()}")
    if value is not None:
        return value
    config = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return (read_record(config / "axon/tabs.json") or {}).get(name)


def record(kind, agent, session):
    """Where one conversation's `waiting`, `closed` or `pi` record is kept."""
    key = hashlib.sha256(f"{agent}\0{session}".encode()).hexdigest()[:32]
    return state() / f"{kind}-{key}.json"


def read_record(path):
    try:
        row = json.loads(path.read_text())
        if isinstance(row, dict):
            return row
    except (OSError, ValueError):
        pass
    return None


def write_record(path, data):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as staging:
        temporary = Path(staging.name)
        try:
            json.dump(data, staging)
            staging.flush()
            os.fsync(staging.fileno())
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


@contextmanager
def locked(name):
    directory = state()
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (directory / name).open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield directory


def turn_path(block):
    return state() / f"turn-{block}.json"


def waiting_kinds(identity):
    return set((read_record(record("waiting", *identity)) or {}).get("kinds") or ())


def pi_request(path, session, **payload):
    with socket.socket(socket.AF_UNIX) as connection:
        connection.settimeout(5)
        try:
            connection.connect(path)
        except (FileNotFoundError, ConnectionRefusedError):
            return "gone"
        except OSError:
            return None
        try:
            connection.sendall(json.dumps({"session": session, **payload}).encode())
            connection.shutdown(socket.SHUT_WR)
            with connection.makefile("rb") as reply:
                return reply.readline(256).decode().strip()
        except (OSError, UnicodeError):
            return None


def typed_input(vt):
    """Text the user has typed into Claude's input box; None when no box is on screen.

    Typed text renders in the default color; suggestions and placeholders are colored or dim."""
    lines = vt.replace("\r", "").split("\n")
    plain = [SGR.sub("", line).replace("\xa0", " ").strip() for line in lines]
    for i in range(len(lines) - 2, 0, -1):
        if not plain[i].startswith("\u276f"):
            continue
        # A named session prints its name inside the box's top rule.
        if not (plain[i - 1][:1] in ("", "\u2500") and set(plain[i + 1]) <= {"\u2500"}):
            return None
        typed, styled, after = [], False, False
        pos = 0
        for match in SGR.finditer(lines[i] + "\x1b[0m"):
            chunk = lines[i][pos : match.start()]
            for ch in chunk:
                if after and not styled and not ch.isspace():
                    typed.append(ch)
                after = after or ch == "\u276f"
            if match.group(1) is not None:
                codes = match.group(1).split(";")
                styled = codes not in ([""], ["0"])
            pos = match.end()
        return "".join(typed)
    return None


def rex_json(*args):
    result = subprocess.run([*REX, *args], capture_output=True, text=True, timeout=3, check=True)
    return json.loads(result.stdout) if result.stdout.startswith("{") else {}


def claude_pane(session):
    """The pane whose turn record most recently names this conversation, e.g. after it
    was resumed in another one."""
    found = (0, None)
    for path in state().glob("turn-block:*.json"):
        turn = read_record(path) or {}
        if turn.get("session") == session and turn.get("at", 0) >= found[0]:
            found = (turn.get("at", 0), path.stem[len("turn-") :])
    return found[1]


def rex_claude_idle(block, session):
    """The pane's turn record while it shows this conversation between turns with an empty
    input box; otherwise why not."""
    turn = read_record(turn_path(block)) or {}
    if turn.get("session") != session:
        return "pane-changed" if turn else "pane-gone"
    if turn.get("state") != "idle":
        return "blocked"
    try:
        foreground = (
            rex_json("block", "call", "-s", block, "-b", block, "process").get("foreground") or {}
        )
        if foreground.get("user_id") != os.getuid() or foreground.get("name") not in (
            "claude",
            "node",
        ):
            return "pane-gone"
        screen = subprocess.run(
            [*REX, "capture", "-s", block, "-b", block, "--format=vt"],
            capture_output=True,
            text=True,
            errors="replace",
            timeout=5,
            check=True,
        ).stdout
    except (OSError, ValueError, subprocess.SubprocessError):
        return "pane-gone"
    if typed_input(screen) != "":
        return "blocked"  # a dialog is open or the user is mid-message: wait for the next turn end
    return turn


def rex_claude_send(block, session, text):
    turn = rex_claude_idle(block, session)
    if isinstance(turn, str):
        return turn
    with locked("store.lock"):
        write_record(turn_path(block), turn | {"state": "busy", "at": time.time()})
    for argv in (
        ["send", "-s", block, "-b", block, text],
        ["send-key", "-s", block, "-b", block, "enter"],
    ):
        try:
            subprocess.run([*REX, *argv], capture_output=True, timeout=10, check=True)
        except (OSError, subprocess.SubprocessError):
            return "undeliverable"  # An uncertain send must never be replayed.
    return "delivered"


def claude_homes():
    return [path for path in Path.home().glob(".claude*") if path.is_dir()]


def claude_running(session):
    """True while any Claude process on this Mac has the conversation open; None when unknown."""
    try:
        for path in (p for home in claude_homes() for p in (home / "sessions").glob("*.json")):
            row = read_record(path)
            if row and row.get("sessionId") == session:
                command = subprocess.run(
                    ["/bin/ps", "-o", "comm=", "-p", str(int(row["pid"]))],
                    capture_output=True,
                    text=True,
                    timeout=5,
                ).stdout
                if Path(command.strip()).name in ("claude", "node"):
                    return True
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        return None
    return False


def claude_session(session):
    """The live Claude process holding this conversation: its pid, launch folder and whether one of
    its shell commands is still running. None when it is closed or cannot be read."""
    try:
        for path in (p for home in claude_homes() for p in (home / "sessions").glob("*.json")):
            row = read_record(path)
            if row and row.get("sessionId") == session and Path(row.get("cwd") or "").is_dir():
                pid = str(int(row["pid"]))
                table = subprocess.run(
                    ["/bin/ps", "-axo", "pid=,ppid=,command="],
                    capture_output=True,
                    text=True,
                    timeout=5,
                    check=True,
                ).stdout.splitlines()
                rows = [line.split(None, 2) for line in table if len(line.split(None, 2)) == 3]
                if not any(
                    row_pid == pid and Path(command.split()[0]).name in ("claude", "node")
                    for row_pid, _, command in rows
                ):
                    continue
                # Claude runs each shell command through its saved shell snapshot.
                background = any(
                    parent == pid and "shell-snapshots/" in command for _, parent, command in rows
                )
                return {"pid": int(pid), "cwd": row["cwd"], "background": background}
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        pass
    return None


def claude_transcript(session):
    return any(
        True for home in claude_homes() for _ in (home / "projects").glob(f"*/{session}.jsonl")
    )


def rex_pending_session(name):
    matches = [
        row["session_id"] for row in rex_json("ls", "--json")["sessions"] if row["label"] == name
    ]
    if matches:
        return matches[0] if len(matches) == 1 else None
    return rex_json("api", "call", "session.create", json.dumps({"label": name}))["session_id"]


def open_tab(cwd, argv, origin=None):
    """Run a command in a new Rex tab: where Axon closed it, else the configured session."""
    name = setting("rex_reopen_session")
    if origin and any(row["session_id"] == origin for row in rex_json("ls", "--json")["sessions"]):
        where = ["-s", origin]
    else:
        where = ["-s", rex_pending_session(name)] if name else []
    rex_json(
        "run", *where, "-c", cwd, "--focus=false", "--keep-open", "--shell=none", "--json",
        "--", shutil.which(argv[0]) or argv[0], *argv[1:],
    )  # fmt: skip


def reopen_claude(session, text, cwd, origin):
    """Resume a closed conversation in a new Rex tab with the message as its next prompt."""
    launcher = setting("claude_command") or ["claude"]
    if isinstance(launcher, str):
        launcher = json.loads(launcher)
    open_tab(cwd, [*launcher, "--resume", session, "--", text], origin)


def pi_open(session):
    """(inbox, state, pid, model) for each Rex Pi that has this session open.

    State is idle, busy, or unknown for a Pi that cannot say (an older extension, or no answer).
    shortcut: only Pi in a Rex tab has an inbox; a Pi started elsewhere is not seen."""
    found = []
    for inbox in glob.glob(PI_INBOXES):
        reply = pi_request(inbox, session, idle=True)
        state, _, rest = (reply or "").partition(" ")
        pid, _, model = rest.partition(" ")
        if state in ("idle", "busy") and pid.isdigit() and model:
            found.append((inbox, state, pid, model))
        elif reply not in ("gone", "session-mismatch"):
            found.append((inbox, "unknown", None, None))
    return found


def close_pi_tab(pid):
    """Close the one Rex tab whose foreground process is this Pi. False when that is not provable."""
    try:
        blocks = subprocess.check_output(
            [*REX, "block", "ls", "-A", "-q", "--short=false"], text=True, timeout=3
        ).splitlines()
        mine = []
        for block in blocks:
            fg = rex_json("block", "call", "-s", block, "-b", block, "process").get("foreground")
            if (fg or {}).get("user_id") == os.getuid() and str(fg.get("pid")) == pid:
                mine.append(block)
        if len(mine) != 1:
            return False
        rex_json("block", "close", mine[0])
    except REX_ERRORS:
        return False
    return True


def deliver(agent, session, text, *, cwd=None, message_id=None, resume=False):
    """One synchronous attempt to put `text` into that exact conversation: (exit code, reason).
    A delivery whose id is the source of a wait (`waiting --source ID`) ends that wait."""
    code, reason = attempt(agent, session, text, cwd=cwd, message_id=message_id, resume=resume)
    waiting = read_record(record("waiting", agent, session)) or {}
    if code == DELIVERED and message_id in (waiting.get("sources") or {}):
        try:
            waiting_changed((agent, session), [], source=message_id)
        except REX_ERRORS:
            pass  # the message is in; the tab is put right at the conversation's next turn
    return code, reason


def attempt(agent, session, text, *, cwd=None, message_id=None, resume=False):
    if agent == "pi":
        inbox = read_record(record("pi", agent, session))
        if not inbox:
            return BUSY, "Waiting for this Pi session to register an inbox"
        reply = pi_request(
            inbox["socket"], session, id=message_id or secrets.token_hex(4), text=text
        )
        if reply in ("gone", "busy", "session-mismatch"):
            return BUSY, f"Pi inbox {reply}"
        if reply == "accepted":
            return DELIVERED, None
        return UNCERTAIN, "Pi inbox reply did not confirm acceptance"
    cannot = f"{agent} conversation {session} cannot be resumed on this Mac"
    if not re.fullmatch(CONVERSATION_ID, session):
        return CANNOT_RESUME, cannot
    if agent == "codex":
        home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
        if not any(True for _ in home.glob(f"*sessions/**/*{session}.jsonl*")):
            return CANNOT_RESUME, cannot
        argv = ["codex", "queue", "--thread", session, "--message", text]
        if resume:
            argv.append("--resume")
        try:
            result = subprocess.run(argv, capture_output=True, text=True, timeout=25)
        except OSError as error:
            return BUSY, f"Could not start Codex queue ({error.strerror})"
        except subprocess.TimeoutExpired:
            return UNCERTAIN, "Codex queue timed out after launch"
        if result.returncode:
            return UNCERTAIN, f"Codex queue exited {result.returncode} after launch"
        return DELIVERED, "Codex resume warning" if resume and result.stderr.strip() else None
    block = claude_pane(session)
    result = rex_claude_send(block, session, text) if block else "pane-gone"
    if result == "blocked" and claude_running(session) is False:
        result = "pane-gone"  # A tab closed mid-turn leaves its turn record busy forever.
    if result in ("pane-gone", "pane-changed"):
        # Two processes on one conversation would fork it: reopen only on proof that it is closed.
        if claude_running(session) is not False:
            return BUSY, result
        closed = record("closed", agent, session)
        where = read_record(closed) or {}  # written when Axon closed its waiting tab
        folder = Path(where.get("cwd") or cwd or Path.home()).expanduser()
        if not claude_transcript(session) or not folder.is_dir():
            return CANNOT_RESUME, cannot
        try:
            reopen_claude(session, text, str(folder), where.get("session"))
        except REX_ERRORS as error:
            # Safe to retry: the next attempt first checks whether this one opened it.
            return BUSY, f"Could not reopen the conversation ({type(error).__name__})"
        closed.unlink(missing_ok=True)
        return DELIVERED, None
    if result == "delivered":
        return DELIVERED, None
    if result == "blocked":
        return BUSY, "Agent is busy or blocked"
    return UNCERTAIN, f"Delivery outcome: {result}"


def rex_hook_pid(block, agent):
    foreground = (
        rex_json("block", "call", "-s", block, "-b", block, "process").get("foreground") or {}
    )
    names = {"codex": {"codex"}, "claude": {"claude", "node"}, "pi": {"pi", "node", "bun"}}
    if foreground.get("user_id") != os.getuid() or foreground.get("name") not in names[agent]:
        return False
    table = subprocess.check_output(["/bin/ps", "-axo", "pid=,ppid="], text=True, timeout=2)
    parents = dict(tuple(map(int, row.split())) for row in table.splitlines())
    pid = os.getppid()
    while pid > 1:
        if pid == foreground.get("pid"):
            return pid
        pid = parents.get(pid, 0)
    return False


def nested_claude():
    table = subprocess.check_output(["/bin/ps", "-axo", "pid=,ppid=,comm="], text=True, timeout=2)
    rows = {
        int(pid): (int(parent), Path(name).name)
        for pid, parent, name in (
            line.split(None, 2) for line in table.splitlines() if len(line.split(None, 2)) == 3
        )
    }
    pid, found = os.getppid(), 0
    while pid in rows and pid > 1:
        found += rows[pid][1] == "claude"
        pid = rows[pid][0]
    return found > 1


def remote_codex_tab(identity):
    # App-server tools and hooks are not children of the attached Rex client.
    agent, thread = identity
    if agent != "codex" or not re.fullmatch(r"[0-9a-f-]{36}", thread):
        return None
    table = subprocess.check_output(
        ["/bin/ps", "-ww", "-U", str(os.getuid()), "-o", "pid=,args="],
        text=True,
        errors="replace",
        timeout=2,
    )
    pattern = rf"^\s*(\d+) (?:\S*/)?codex --remote unix://\S+ resume {re.escape(thread)}$"
    matches = re.findall(pattern, table, re.MULTILINE)
    if len(matches) != 1:
        return None
    pid = int(matches[0])
    blocks = subprocess.check_output(
        [*REX, "block", "ls", "-A", "-q", "--short=false"], text=True, timeout=3
    )
    for block in blocks.splitlines():
        try:
            fg = (
                rex_json("block", "call", "-s", block, "-b", block, "process").get("foreground")
                or {}
            )
        except (ValueError, subprocess.SubprocessError):
            continue
        if fg.get("pid") == pid and fg.get("name") == "codex" and fg.get("user_id") == os.getuid():
            return block, pid
    return None


def rex_wait_lifecycle(action, identity, block, *, remote_pid=None):
    """Only a verified agent can park a tab. The daemon can return that same process."""
    with locked("moves.lock") as directory:
        path = directory / f"{block}.json"
        parked = read_record(path)
        if parked and parked["owner"] != list(identity):
            return
        if not parked and action in ("start", "close"):
            return
        waiting = waiting_kinds(identity)
        review = "review" in waiting
        if waiting and parked and parked.get("review", False) == review:
            if not parked.get("pid") and action != "close":
                pid = rex_hook_pid(block, identity[0])
                if pid:
                    write_record(path, parked | {"pid": pid})
            return
        if not waiting and not parked:
            return

        if action == "close" or remote_pid:
            pid = remote_pid or parked.get("pid")
            foreground = (
                rex_json("block", "call", "-s", block, "-b", block, "process").get("foreground")
                or {}
            )
            if not pid or foreground.get("pid") != pid:
                return
        else:
            pid = rex_hook_pid(block, identity[0])
            if not pid:
                return
        details = rex_json("block", "inspect", block, "-s", block, "--json")
        current, window = details["session_id"], details["block"].get("window_id")
        if not window or (parked and parked["window"] != window):
            return
        if parked and current != parked["pending"]:
            path.unlink()
            return
        panes = rex_json("block", "ls", "-s", current, "--json")["blocks"]
        if [pane["block_id"] for pane in panes if pane.get("window_id") == window] != [block]:
            return
        if waiting:
            name = (
                setting("rex_review_session") or "Review Pending"
                if review
                else setting("rex_wait_session") or "Wake Pending"
            )
            destination = rex_pending_session(name)
            if not destination or destination == current:
                return
            write_record(
                path,
                {
                    "owner": list(identity),
                    "window": window,
                    "origin": parked["origin"] if parked else current,
                    "pending": destination,
                    "pid": pid,
                    "review": review,
                    "at": parked.get("at", time.time()) if parked else time.time(),
                },
            )
        else:
            destination = parked["origin"]
        try:
            rex_json("window", "move", window, "-s", current, "--to", destination)
        except (OSError, subprocess.SubprocessError):
            # A timeout can follow a successful move. Check before allowing a retry.
            if (
                waiting
                and rex_json("block", "inspect", block, "-s", block, "--json")["session_id"]
                == current
            ):
                if parked:
                    write_record(path, parked)
                else:
                    path.unlink()
            raise
        if not waiting:
            path.unlink()


def close_parked(now):
    """Close each Claude tab that has waited long enough; `deliver` reopens the conversation.

    shortcut: Claude only, Codex and Pi tabs stay parked; add them once their reopen is proven."""
    limit = setting("close_after")
    limit = 900 if limit in (None, "") else float(limit)
    if limit <= 0:
        return
    with locked("moves.lock") as directory:
        for path in directory.glob("block:*.json"):
            parked = read_record(path) or {}
            owner = tuple(parked.get("owner") or ())
            if len(owner) != 2 or owner[0] != "claude":
                continue
            if "at" not in parked:
                write_record(path, parked | {"at": now})
                continue
            if now - parked["at"] < limit:
                continue
            waiting = read_record(record("waiting", *owner)) or {}
            if not waiting.get("kinds") or waiting.get("keep_open"):
                continue
            session = claude_session(owner[1])
            turn = rex_claude_idle(path.stem, owner[1])
            if (
                not session
                or session["background"]
                or isinstance(turn, str)
                or now - turn.get("at", 0) < limit
            ):
                continue  # also: a reply the user just got stays on screen for the full wait
            write_record(
                record("closed", *owner), {"cwd": session["cwd"], "session": parked["origin"]}
            )
            rex_json("block", "close", path.stem)
            path.unlink(missing_ok=True)


def waiting_changed(identity, kinds, keep_open=False, source="default"):
    """Save what one source says the conversation waits on now, then park or return its tab.
    An empty `kinds` clears that source; the tab follows what all sources together wait on.
    REX_BLOCK names the caller's own pane, when it has one."""
    path = record("waiting", *identity)
    old = read_record(path) or {}
    sources = old.get("sources") or (
        {"default": {"kinds": old["kinds"], "keep_open": bool(old.get("keep_open"))}}
        if old.get("kinds")
        else {}
    )
    if kinds:
        sources[source] = {"kinds": sorted(set(kinds)), "keep_open": keep_open}
    else:
        sources.pop(source, None)
    kinds = sorted({kind for entry in sources.values() for kind in entry["kinds"]})
    if kinds:
        write_record(
            path,
            {
                "agent": identity[0],
                "session": identity[1],
                "kinds": kinds,
                "keep_open": any(entry["keep_open"] for entry in sources.values()),
                "since": old.get("since") or time.time(),
                "sources": sources,
            },
        )
    else:
        path.unlink(missing_ok=True)
    block = os.environ.get("REX_BLOCK", "")
    if kinds and re.fullmatch(REX_BLOCK_ID, block):
        return rex_wait_lifecycle("arm", identity, block)
    parked = [
        path
        for path in state().glob("block:*.json")
        if (read_record(path) or {}).get("owner") == list(identity)
    ]
    for path in parked:
        try:
            rex_wait_lifecycle("close", identity, path.stem)
        except subprocess.CalledProcessError as error:
            if f'block target "{path.stem}" not found' not in (error.stderr or ""):
                raise
            # The pane closed, e.g. the conversation resumed in another one.
            path.unlink(missing_ok=True)
    if kinds and not parked:
        remote = remote_codex_tab(identity)
        if remote:
            rex_wait_lifecycle("arm", identity, remote[0], remote_pid=remote[1])


def rex_claude_turn(action, session, block):
    """Record whether this Rex Claude is between turns."""
    with locked("store.lock"):
        write_record(
            turn_path(block),
            {
                "session": session,
                "at": time.time(),
                "state": "idle" if action == "stop" else "busy",
            },
        )


def rex_hook(agent, action):
    try:
        if agent == "pi":
            session = os.environ.get("PI_SESSION_FILE")
        else:
            event = json.load(sys.stdin)
            expected_event = {"start": "UserPromptSubmit", "stop": "Stop"}[action]
            if event.get("hook_event_name") != expected_event or event.get("agent_id"):
                return
            session = event["session_id"]
        if isinstance(session, str) and session:
            identity = (agent, session)
            block = os.environ.get("REX_BLOCK", "")
            if agent == "claude" and nested_claude():
                return  # `claude -p` run by the pane's own agent inherits REX_BLOCK.
            if agent == "claude" and re.fullmatch(REX_BLOCK_ID, block):
                rex_claude_turn(action, session, block)
            if re.fullmatch(REX_BLOCK_ID, block):
                # A conversation verified in this pane has left any other tab it parked.
                left = [
                    path
                    for path in state().glob("block:*.json")
                    if path.stem != block
                    and (read_record(path) or {}).get("owner") == list(identity)
                ]
                if left and rex_hook_pid(block, agent):
                    for path in left:
                        path.unlink(missing_ok=True)
                rex_wait_lifecycle(action, identity, block)
            elif agent == "codex" and action == "stop" and waiting_kinds(identity):
                remote = remote_codex_tab(identity)
                if remote:
                    rex_wait_lifecycle("arm", identity, remote[0], remote_pid=remote[1])
    except (AttributeError, *REX_ERRORS):
        print("axon: could not update the Rex waiting tab", file=sys.stderr)


def register_pi():
    session = os.environ.get("PI_SESSION_FILE") if os.environ.get("AGENT_SHELL") == "pi" else None
    path = os.environ.get("AXON_PI_SOCKET")
    if not session or not path or pi_request(path, session) != "ready":
        raise SystemExit("Could not verify this Pi session's inbox")
    write_record(record("pi", "pi", session), {"session": session, "socket": path})


def launch_dir():
    """Where the conversation started: Claude resumes only from there, and its shells move around."""
    pid = os.environ.get("CLAUDE_PID", "") if os.environ.get("AGENT_SHELL") == "claude" else ""
    if pid.isdigit():
        found = subprocess.run(
            ["/usr/sbin/lsof", "-a", "-p", pid, "-d", "cwd", "-Fn"],
            check=False,
            capture_output=True,
            text=True,
        ).stdout
        for line in found.splitlines():
            if line.startswith("n/"):
                return line[1:]
    return os.getcwd()


def main(argv):
    name, *args = argv
    parser = argparse.ArgumentParser(prog=f"axon {name}")
    if name == "whoami":
        # The calling conversation as `deliver` takes it, for a service to store as a reply-to.
        parser.parse_args(args)
        env, shell = os.environ, os.environ.get("AGENT_SHELL")
        session = {
            "claude": env.get("AGENT_OP_SESSION", "").removeprefix("claude-"),
            "codex": env.get("CODEX_THREAD_ID"),
            "pi": env.get("PI_SESSION_FILE"),
        }.get(shell)
        if not session:
            print("axon: not inside an agent conversation", file=sys.stderr)
            return 1
        print(shell, session, launch_dir())
        return 0
    if name == "sweep":
        parser.parse_args(args)
        close_parked(time.time())
        return 0
    if name == "register-pi":
        parser.parse_args(args)
        register_pi()
        return 0
    parser.add_argument("agent", choices=AGENTS)
    if name == "rex-hook":
        parser.add_argument("action", choices=("start", "stop"))
        opts = parser.parse_args(args)
        rex_hook(opts.agent, opts.action)
        return 0
    parser.add_argument("session")
    if name == "waiting":
        parser.add_argument("--kind", action="append", default=[])
        parser.add_argument("--source", default="default", help="who reports this wait")
        parser.add_argument("--keep-open", action="store_true")
        parser.add_argument("--clear", action="store_true")
        opts = parser.parse_args(args)
        if opts.clear == bool(opts.kind):
            parser.error("pass --kind for each thing waited on, or --clear")
        try:
            waiting_changed((opts.agent, opts.session), opts.kind, opts.keep_open, opts.source)
        except REX_ERRORS:
            print("axon: could not update the Rex waiting tab", file=sys.stderr)
            return 1
        return 0
    parser.add_argument("--say", required=True)
    parser.add_argument("--cwd", help="where a closed Claude conversation reopens")
    parser.add_argument("--id", help="lets a Pi inbox recognise a message it already has")
    parser.add_argument("--resume", action="store_true", help="ask Codex to resume the thread")
    opts = parser.parse_args(args)
    code, reason = deliver(
        opts.agent, opts.session, opts.say, cwd=opts.cwd, message_id=opts.id, resume=opts.resume
    )
    if reason:
        print(reason, file=sys.stderr)
    return code
