"""`axon deliver|waiting|rex-hook|register-pi`: text into a conversation and its Rex tab.

No Rex, agents or network: fake commands on PATH and a temporary state folder.
"""

import io
import json
import os
import socket
import stat
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

import pytest

from axon import tabs
from axon.cli import cli

SESSION = "11111111-2222-4333-8444-555555555555"
BLOCK = "block:01a2865d-5d6c-7cf0-9367-70d2c643da8f"


def tool(bin_dir, name, body):
    path = bin_dir / name
    path.write_text(body)
    path.chmod(path.stat().st_mode | stat.S_IEXEC)


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("PATH", f"{bin_dir}:/usr/bin:/bin")
    monkeypatch.setenv("AXON_STATE_DIR", str(tmp_path / "state"))
    for name in (
        "REX_BLOCK",
        "CODEX_HOME",
        "XDG_STATE_HOME",
        "XDG_CONFIG_HOME",
        "AXON_CLOSE_AFTER",
    ):
        monkeypatch.delenv(name, raising=False)
    return tmp_path


def lines(path):
    return path.read_text().splitlines() if path.exists() else []


# --- parking a waiting tab ----------------------------------------------------


class Rex:
    """Rex as the parking logic sees it: one tab that moves between sessions."""

    block = "block:11111111-1111-1111-1111-111111111111"
    window = "window:22222222-2222-2222-2222-222222222222"
    origin = "session:33333333-3333-3333-3333-333333333333"
    pending = "session:44444444-4444-4444-4444-444444444444"
    review = "session:66666666-6666-6666-6666-666666666666"

    def __init__(self, monkeypatch, agent="codex"):
        self.identity = (agent, "55555555-5555-5555-5555-555555555555")
        self.current = self.origin
        self.moves, self.closed = [], []
        self.pid = self.verified = 123
        self.single_pane = True
        self.pane_closed = self.fail_move = False
        self.monkeypatch = monkeypatch
        monkeypatch.setattr(tabs, "rex_json", self)
        monkeypatch.setattr(tabs, "rex_hook_pid", lambda block, agent: self.verified)

    def __call__(self, *args):
        if self.pane_closed and args[0] == "block":
            raise subprocess.CalledProcessError(
                3, "rex", stderr=f'Error: block target "{self.block}" not found: x'
            )
        match args:
            case ("block", "call", "-s", self.block, "-b", self.block, "process"):
                return {"foreground": {"pid": self.pid, "user_id": os.getuid(), "name": "codex"}}
            case ("block", "inspect", _, "-s", _, "--json"):
                return {"session_id": self.current, "block": {"window_id": self.window}}
            case ("block", "ls", "-s", _, "--json"):
                panes = [self.block] if self.single_pane else [self.block, "block:other"]
                return {"blocks": [{"block_id": pane, "window_id": self.window} for pane in panes]}
            case ("block", "close", block):
                self.closed.append(block)
                return {}
            case ("ls", "--json"):
                return {
                    "sessions": [
                        {"session_id": self.pending, "label": "Wake Pending"},
                        {"session_id": self.review, "label": "Review Pending"},
                    ]
                }
            case ("window", "move", _, "-s", source, "--to", destination):
                if self.fail_move:
                    raise OSError("Rex unavailable")
                assert self.current == source
                self.moves.append((source, destination))
                self.current = destination
                return {}
        raise AssertionError(f"Unexpected Rex call {args}")

    def waits(self, *kinds, keep_open=False):
        """Save what the conversation waits on without touching its tab."""
        self.monkeypatch.setattr(tabs, "rex_wait_lifecycle", lambda *a, **k: None)
        tabs.waiting_changed(self.identity, kinds, keep_open)
        self.monkeypatch.undo_lifecycle()

    def lifecycle(self, action):
        tabs.rex_wait_lifecycle(action, self.identity, self.block)

    def arm(self, *kinds):
        """`axon waiting` from the conversation's own pane."""
        self.monkeypatch.setenv("REX_BLOCK", self.block)
        try:
            tabs.waiting_changed(self.identity, kinds)
        finally:
            self.monkeypatch.delenv("REX_BLOCK")

    def change(self, *kinds):
        """`axon waiting` from the worker, which has no pane."""
        tabs.waiting_changed(self.identity, kinds)

    def hook(self, action, block=None, agent=None):
        event = {
            "hook_event_name": {"start": "UserPromptSubmit", "stop": "Stop"}[action],
            "session_id": self.identity[1],
        }
        self.monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(event)))
        if block:
            self.monkeypatch.setenv("REX_BLOCK", block)
        assert cli(["rex-hook", agent or self.identity[0], action]) == 0
        self.monkeypatch.delenv("REX_BLOCK", raising=False)

    def parked(self):
        return (tabs.state() / f"{self.block}.json").exists()


@pytest.fixture
def rex(monkeypatch):
    real = tabs.rex_wait_lifecycle
    monkeypatch.undo_lifecycle = lambda: monkeypatch.setattr(tabs, "rex_wait_lifecycle", real)
    return Rex(monkeypatch)


def test_a_review_parks_the_tab_once_and_done_returns_it(rex):
    rex.arm("review")
    assert rex.current == rex.review
    for action in ("stop", "start", "stop"):
        rex.hook(action, rex.block)
    assert len(rex.moves) == 1
    rex.change()
    assert rex.moves == [(rex.origin, rex.review), (rex.review, rex.origin)]


def test_only_the_kind_review_parks_in_the_review_session(rex):
    rex.arm("verdict")
    assert rex.current == rex.pending


def test_failed_park_retries_at_stop(rex):
    rex.fail_move = True
    with pytest.raises(OSError):
        rex.arm("cmd")
    rex.fail_move = False
    rex.lifecycle("stop")
    assert rex.current == rex.pending


def test_a_failed_tab_update_warns_and_exits_1(rex, monkeypatch, capsys):
    rex.fail_move = True
    monkeypatch.setenv("REX_BLOCK", rex.block)
    assert cli(["waiting", *rex.identity, "--kind", "cmd"]) == 1
    assert capsys.readouterr().err == "axon: could not update the Rex waiting tab\n"
    assert tabs.waiting_kinds(rex.identity) == {"cmd"}  # saved all the same


def test_messages_during_review_do_not_move_tab(rex):
    rex.waits("review")
    rex.lifecycle("stop")
    for _ in range(2):
        rex.lifecycle("start")
        rex.lifecycle("stop")
    assert rex.moves == [(rex.origin, rex.review)]
    rex.waits()
    rex.lifecycle("start")
    rex.lifecycle("stop")
    assert rex.moves == [(rex.origin, rex.review), (rex.review, rex.origin)]


def test_last_cancellation_returns_tab_without_a_prompt(rex):
    rex.waits("cmd")
    rex.lifecycle("stop")
    rex.change("cmd")  # one of two wakes was cancelled
    assert rex.moves == [(rex.origin, rex.pending)]
    rex.change()
    assert rex.moves == [(rex.origin, rex.pending), (rex.pending, rex.origin)]


def test_a_closed_pane_is_forgotten_quietly(rex, capsys):
    rex.waits("cmd")
    rex.lifecycle("stop")
    rex.pane_closed = True
    assert cli(["waiting", *rex.identity, "--clear"]) == 0
    assert (rex.parked(), capsys.readouterr().err) == (False, "")


def test_a_conversation_seen_in_another_pane_leaves_its_old_tab_behind(rex):
    rex.waits("cmd")
    rex.lifecycle("stop")
    for verified, parked in [(False, True), (123, False)]:
        rex.verified = verified
        rex.hook("stop", rex.block[:-1] + "2")
        assert rex.parked() == parked
    assert rex.moves == [(rex.origin, rex.pending)]


def test_replaced_process_never_moves(rex):
    rex.waits("cmd")
    rex.lifecycle("stop")
    rex.pid = 456
    rex.change()
    assert rex.current == rex.pending


def test_stop_ignores_what_another_conversation_waits_on(rex):
    rex.waits("cmd")
    rex.identity = ("codex", "other")
    rex.lifecycle("stop")
    assert rex.moves == []


def test_shared_and_unverified_windows_stay_in_place(rex):
    rex.waits("cmd")
    rex.single_pane = False
    rex.lifecycle("stop")
    rex.single_pane = True
    rex.verified = False
    rex.lifecycle("stop")
    assert rex.moves == []


def test_manual_move_is_respected(rex):
    rex.waits("cmd")
    rex.lifecycle("stop")
    rex.current = "session:manual"
    rex.lifecycle("start")
    rex.lifecycle("stop")
    rex.change()
    assert rex.moves == [(rex.origin, rex.pending)]


def test_review_takes_priority_then_restores_remaining_wait_and_origin(rex):
    rex.arm("cmd")
    rex.arm("cmd", "review")
    rex.arm("cmd", "review")  # a second review
    rex.change("cmd", "review")  # one review cancelled
    assert rex.current == rex.review
    rex.change("cmd")
    assert rex.current == rex.pending
    rex.change()
    assert rex.moves == [
        (rex.origin, rex.pending),
        (rex.pending, rex.review),
        (rex.review, rex.pending),
        (rex.pending, rex.origin),
    ]


def test_failed_switch_keeps_original_return_session(rex):
    rex.arm("cmd")
    rex.fail_move = True
    with pytest.raises(OSError):
        rex.arm("review")
    rex.fail_move = False
    rex.lifecycle("stop")
    assert rex.current == rex.review
    rex.change()
    assert rex.current == rex.origin


def test_the_worker_routes_an_existing_review_without_a_prompt(rex):
    rex.arm("cmd")
    rex.verified = False
    rex.change("review")
    assert rex.current == rex.review
    rex.change()
    assert rex.current == rex.origin


def test_clearing_from_its_own_pane_returns_the_tab_by_its_recorded_process(rex):
    rex.arm("cmd")
    rex.verified = False  # e.g. a Codex shell that is not a child of the pane's process
    rex.arm()
    assert rex.current == rex.origin


def remote(monkeypatch, rex, table):
    outputs = iter([table, rex.block + "\n"])
    monkeypatch.setattr(tabs.subprocess, "check_output", lambda *a, **k: next(outputs))


def test_remote_codex_without_inherited_block(rex, monkeypatch):
    remote(monkeypatch, rex, f"123 /bin/codex --remote unix:///x.sock resume {rex.identity[1]}\n")
    rex.change("cmd")
    assert rex.current == rex.pending
    rex.change()
    assert rex.current == rex.origin


def test_remote_ambiguous_or_replaced_client_stays_put(rex, monkeypatch):
    command = f"/bin/codex --remote unix:///x.sock resume {rex.identity[1]}\n"
    for rows in [
        "124 " + command,
        "123 " + command + "124 " + command,
        "123 " + command[:-1] + "0\n",
    ]:
        remote(monkeypatch, rex, rows)
        rex.change("cmd")
        assert rex.moves == []


def test_remote_stop_retries_missed_arm(rex, monkeypatch):
    rex.waits("cmd")
    remote(monkeypatch, rex, f"123 /bin/codex --remote unix:///x.sock resume {rex.identity[1]}\n")
    rex.hook("stop")
    assert rex.current == rex.pending


def test_waiting_takes_kinds_or_clear_and_keeps_when_it_started(rex, monkeypatch):
    with pytest.raises(SystemExit):
        cli(["waiting", *rex.identity])
    with pytest.raises(SystemExit):
        cli(["waiting", *rex.identity, "--kind", "cmd", "--clear"])
    monkeypatch.setattr(tabs.time, "time", lambda: 1000)
    assert cli(["waiting", *rex.identity, "--kind", "cmd", "--keep-open"]) == 0
    monkeypatch.setattr(tabs.time, "time", lambda: 2000)
    assert cli(["waiting", *rex.identity, "--kind", "review", "--kind", "cmd"]) == 0
    assert tabs.read_record(tabs.record("waiting", *rex.identity)) == {
        "agent": "codex",
        "session": rex.identity[1],
        "kinds": ["cmd", "review"],
        "keep_open": False,
        "since": 1000,
        "sources": {"default": {"kinds": ["cmd", "review"], "keep_open": False}},
    }
    assert cli(["waiting", *rex.identity, "--clear"]) == 0
    assert tabs.waiting_kinds(rex.identity) == set()


# --- closing a tab that waited long enough -------------------------------------


@pytest.fixture
def closing(rex, monkeypatch):
    """A parked Claude tab whose conversation is idle with nothing running in it."""
    rex.identity = ("claude", rex.identity[1])
    rex.turn = {"state": "idle"}
    rex.process = {"pid": 123, "cwd": "/work", "background": False}
    monkeypatch.setattr(tabs, "rex_claude_idle", lambda block, session: rex.turn)
    monkeypatch.setattr(tabs, "claude_session", lambda session: rex.process)
    rex.waits("cmd")
    rex.lifecycle("stop")
    rex.at = tabs.read_record(tabs.state() / f"{rex.block}.json")["at"]
    return rex


def test_a_long_wait_closes_the_tab_and_records_where_to_reopen(closing):
    tabs.close_parked(closing.at + 901)
    assert (closing.closed, closing.parked()) == ([closing.block], False)
    assert tabs.read_record(tabs.record("closed", *closing.identity)) == {
        "cwd": "/work",
        "session": closing.origin,
    }


def test_a_short_wait_or_a_zero_limit_keeps_the_tab(closing, monkeypatch):
    tabs.close_parked(closing.at + 899)
    monkeypatch.setenv("AXON_CLOSE_AFTER", "0")
    tabs.close_parked(closing.at + 99999)
    assert (closing.closed, closing.parked()) == ([], True)


def test_keep_open_or_nothing_waiting_holds_the_tab(closing):
    closing.waits("cmd", keep_open=True)
    tabs.close_parked(closing.at + 901)
    closing.waits()
    tabs.close_parked(closing.at + 901)
    assert (closing.closed, closing.parked()) == ([], True)


def test_a_busy_or_typed_in_pane_is_left_alone(closing):
    closing.turn = "blocked"
    tabs.close_parked(closing.at + 901)
    assert closing.closed == []


def test_a_turn_that_just_ended_restarts_the_clock(closing):
    closing.turn = {"state": "idle", "at": closing.at + 800}
    tabs.close_parked(closing.at + 901)
    assert closing.closed == []
    tabs.close_parked(closing.at + 1700)
    assert closing.closed == [closing.block]


def test_a_running_shell_command_holds_the_tab(closing):
    for process in ({"pid": 123, "cwd": "/work", "background": True}, None):
        closing.process = process
        tabs.close_parked(closing.at + 901)
        assert closing.closed == []


def test_only_claude_tabs_close(closing):
    path = tabs.state() / f"{closing.block}.json"
    tabs.write_record(path, tabs.read_record(path) | {"owner": ["codex", closing.identity[1]]})
    closing.identity = ("codex", closing.identity[1])
    closing.waits("cmd")
    tabs.close_parked(closing.at + 901)
    assert closing.closed == []


def test_a_tab_parked_without_a_time_starts_its_clock_now(closing):
    path = tabs.state() / f"{closing.block}.json"
    parked = tabs.read_record(path)
    del parked["at"]
    tabs.write_record(path, parked)
    tabs.close_parked(5000)
    assert (closing.closed, tabs.read_record(path)["at"]) == ([], 5000)


def test_the_daemon_closes_waiting_tabs_once_a_minute(tmp_path, monkeypatch):
    from axon import main
    from fakes import FakeHub
    from test_dispatch import dispatcher, run_watch

    ticks = iter(range(0, 100000, 20))
    monkeypatch.setattr(main.time, "monotonic", lambda: next(ticks))
    calls = []

    def close(now):
        calls.append(now)
        raise OSError("Rex unavailable")  # tried again next minute; the pass goes on

    monkeypatch.setattr(main.tabs, "close_parked", close)
    fake = FakeHub()
    d, _, _ = dispatcher(tmp_path, fake)
    run_watch(d, fake, iterations=8)
    assert 1 <= len(calls) < 8


# --- deliver: Claude -----------------------------------------------------------


def screen(typed="", suggestion="", box=True, name=""):
    rule = "\x1b[0m\x1b[38;2;136;136;136m" + "\u2500" * 20 + "\x1b[0m"
    top = rule + (f" {name} \x1b[38;2;136;136;136m\u2500\x1b[0m" if name else "")
    line = (
        "\x1b[0m\x1b[38;2;168;168;168m\u276f\xa0\x1b[0m"
        + typed
        + (f"\x1b[2m{suggestion}\x1b[0m" if suggestion else "")
    )
    if not box:
        return "\n".join(["Do you want to proceed?", "1. Yes"])
    return "\n".join(["output", top, line, rule, "status"])


class Claude:
    """A fake `rex` on PATH, Claude's transcript and process files under HOME."""

    def __init__(self, home, monkeypatch):
        self.home, self.bin, self.monkeypatch = home, home / "bin", monkeypatch
        projects = home / ".claude" / "projects" / "-tmp"
        projects.mkdir(parents=True)
        (projects / f"{SESSION}.jsonl").touch()
        self.sessions = home / ".claude" / "sessions"
        self.sessions.mkdir()
        tool(self.bin, "router", "#!/bin/sh\n")
        monkeypatch.setenv("AXON_REX_REOPEN_SESSION", "Work")
        monkeypatch.setenv("AXON_CLAUDE_COMMAND", '["router", "run", "claude"]')
        self.rex()

    def rex(self, run='echo \'{"block_ids": ["b"]}\'', name=None, vt=None):
        """`name` is the pane's foreground program; None means the pane is gone."""
        (self.bin / "screen.vt").write_text(screen() if vt is None else vt)
        process = (
            f"""echo '{{"foreground": {{"pid": 7, "name": "{name}", "user_id": {os.getuid()}}}}}'"""
            if name
            else "exit 3"
        )
        tool(
            self.bin,
            "rex",
            f"""#!/bin/sh
d="$(dirname "$0")"
case "$*" in
  *" process") {process} ;;
  *capture*) cat "$d/screen.vt" ;;
  *" ls --json") echo '{{"sessions": [{{"label": "Work", "session_id": "session:1"}}]}}' ;;
  *" run "*) printf '%s\\n' "$@" >> "$d/run.log"; {run} ;;
  *) echo "$*" >> "$d/rex.log" ;;
esac
""",
        )

    def turn(self, state="idle", session=SESSION, block=BLOCK, at=1):
        tabs.write_record(tabs.turn_path(block), {"session": session, "state": state, "at": at})

    def running(self, value):
        self.monkeypatch.setattr(tabs, "claude_running", lambda session: value)

    def send(self, session=SESSION, **options):
        options.setdefault("cwd", str(self.home))
        return tabs.deliver("claude", session, "new mail", **options)

    def runs(self):
        return lines(self.bin / "run.log")

    def typed(self):
        return lines(self.bin / "rex.log")


@pytest.fixture
def claude(home, monkeypatch):
    return Claude(home, monkeypatch)


def test_closed_conversation_reopens_with_the_message(claude, home):
    assert claude.send() == (0, None)
    args = claude.runs()
    assert args[args.index("-s") + 1] == "session:1"
    assert args[args.index("-c") + 1] == str(home)
    tail = args[args.index("--shell=none") :]
    router = str(home / "bin" / "router")
    assert tail[1:] == [
        "--json",
        "--",
        router,
        "run",
        "claude",
        "--resume",
        SESSION,
        "--",
        "new mail",
    ]


def test_a_running_conversation_is_never_opened_twice(claude, monkeypatch):
    (claude.sessions / "1.json").write_text(json.dumps({"sessionId": SESSION, "pid": os.getpid()}))
    real = subprocess.run

    def run(argv, **options):
        if argv[0] == "/bin/ps":
            return subprocess.CompletedProcess(argv, 0, "/opt/claude\n")
        return real(argv, **options)

    monkeypatch.setattr(tabs.subprocess, "run", run)
    assert claude.send() == (75, "pane-gone")
    assert claude.runs() == []


def test_unknown_liveness_waits(claude):
    claude.running(None)
    assert claude.send()[0] == 75 and claude.runs() == []


def test_a_dead_process_record_does_not_block_reopening(claude):
    try:
        subprocess.run(["/bin/ps", "-p", "1"], capture_output=True, timeout=5)
    except OSError:
        pytest.skip("this sandbox cannot run ps")
    (claude.sessions / "1.json").write_text(json.dumps({"sessionId": SESSION, "pid": 999999}))
    assert tabs.claude_running(SESSION) is False


def test_a_tab_axon_closed_reopens_where_it_was(claude, home):
    there = home / "launch"
    there.mkdir()
    closed = tabs.record("closed", "claude", SESSION)
    tabs.write_record(closed, {"cwd": str(there), "session": "session:1"})
    claude.monkeypatch.delenv("AXON_REX_REOPEN_SESSION")
    assert claude.send(cwd="/nowhere") == (0, None)
    args = claude.runs()
    assert (args[args.index("-s") + 1], args[args.index("-c") + 1]) == ("session:1", str(there))
    assert not closed.exists()


def test_a_reopen_whose_rex_session_is_gone_uses_the_configured_one(claude, home):
    tabs.write_record(
        tabs.record("closed", "claude", SESSION), {"cwd": str(home), "session": "session:gone"}
    )
    assert claude.send() == (0, None)
    args = claude.runs()
    assert args[args.index("-s") + 1] == "session:1"


def test_failed_reopen_is_retried(claude):
    claude.rex(run="exit 1")
    code, reason = claude.send()
    assert code == 75 and "Could not reopen" in reason
    claude.rex()
    assert claude.send() == (0, None)


def test_a_conversation_that_cannot_be_resumed_exits_4(claude, home, capsys):
    other = SESSION.replace("1", "9")
    for argv in (
        ["claude", other, "--cwd", str(home)],  # no transcript
        ["claude", SESSION, "--cwd", str(home / "missing")],  # nowhere to reopen
        ["claude", "not-an-id"],
        ["codex", other],
    ):
        assert cli(["deliver", *argv, "--say", "new mail"]) == 4
        assert "cannot be resumed on this Mac" in capsys.readouterr().err
    assert claude.runs() == []


def test_an_idle_pane_with_an_empty_box_gets_the_message_typed(claude):
    for vt in (screen(suggestion="try this"), screen(name="Session Name")):
        claude.turn()
        claude.rex(name="claude", vt=vt)
        assert claude.send() == (0, None)
        assert tabs.read_record(tabs.turn_path(BLOCK))["state"] == "busy"
    assert claude.typed()[:2] == [
        f"--autostart=false --timeout=2s send -s {BLOCK} -b {BLOCK} new mail",
        f"--autostart=false --timeout=2s send-key -s {BLOCK} -b {BLOCK} enter",
    ]
    assert claude.runs() == []


def test_the_pane_is_the_one_that_last_reported_the_conversation(claude):
    moved = BLOCK[:-1] + "0"
    claude.turn(at=1)
    claude.turn(block=moved, at=2)
    claude.turn(session="another", block=BLOCK[:-1] + "1", at=3)
    claude.rex(name="claude")
    assert claude.send() == (0, None)
    assert f"send -s {moved} -b {moved} new mail" in claude.typed()[0]


@pytest.mark.parametrize("case", ["busy", "typing", "dialog"])
def test_a_busy_typing_or_dialog_pane_holds_the_message(claude, case):
    claude.running(True)
    claude.turn(state="busy" if case == "busy" else "idle")
    vt = {"typing": screen(typed="half a mess"), "dialog": screen(box=False)}.get(case)
    claude.rex(name="claude", vt=vt)
    assert claude.send() == (75, "Agent is busy or blocked")
    assert claude.typed() == [] and claude.runs() == []


@pytest.mark.parametrize("case", ["other session", "no record", "other program"])
def test_never_types_into_another_session_or_program(claude, case):
    claude.running(True)
    if case != "no record":
        claude.turn(session="other" if case == "other session" else SESSION)
    claude.rex(name="zsh" if case == "other program" else "claude")
    assert claude.send() == (75, "pane-gone")
    assert claude.typed() == [] and claude.runs() == []


def test_a_failed_keystroke_is_uncertain_and_never_reopens(claude):
    claude.turn()
    claude.rex(name="claude")
    body = (
        (claude.bin / "rex")
        .read_text()
        .replace('*) echo "$*"', '*send*) exit 1 ;;\n  *) echo "$*"')
    )
    tool(claude.bin, "rex", body)
    assert claude.send() == (1, "Delivery outcome: undeliverable")
    assert claude.runs() == []


def test_a_conversation_closed_mid_turn_reopens(claude):
    claude.turn(state="busy")
    for running in (True, None):
        claude.running(running)
        assert claude.send()[0] == 75 and claude.runs() == []
    claude.running(False)
    assert claude.send() == (0, None)
    assert SESSION in claude.runs()


# --- deliver: Codex and Pi -----------------------------------------------------


@pytest.fixture
def codex(home):
    day = home / ".codex/sessions/2026/12/23"
    day.mkdir(parents=True)
    (day / f"rollout-x-{SESSION}.jsonl").touch()
    tool(home / "bin", "codex", '#!/bin/sh\necho "$*" >> "$(dirname "$0")/codex.log"\n')
    return home / "bin"


def test_codex_is_queued_on_the_exact_thread(codex):
    assert tabs.deliver("codex", SESSION, "wake this thread") == (0, None)
    assert tabs.deliver("codex", SESSION, "again", resume=True) == (0, None)
    assert lines(codex / "codex.log") == [
        f"queue --thread {SESSION} --message wake this thread",
        f"queue --thread {SESSION} --message again --resume",
    ]


def test_a_codex_resume_warning_is_reported_with_success(codex, capsys):
    tool(codex, "codex", "#!/bin/sh\necho 'warning: resume failed' >&2\n")
    assert cli(["deliver", "codex", SESSION, "--say", "x", "--resume"]) == 0
    assert capsys.readouterr().err == "Codex resume warning\n"
    assert tabs.deliver("codex", SESSION, "x") == (0, None)


def test_a_failed_codex_queue_is_uncertain_and_a_missing_one_is_busy(codex, monkeypatch):
    tool(codex, "codex", "#!/bin/sh\nexit 1\n")
    assert tabs.deliver("codex", SESSION, "wake") == (1, "Codex queue exited 1 after launch")
    (codex / "codex").unlink()
    code, reason = tabs.deliver("codex", SESSION, "wake")
    assert code == 75 and reason.startswith("Could not start Codex queue")


PI = "/sessions/exact.jsonl"


def pi_inbox(replies, check):
    with (
        tempfile.TemporaryDirectory(prefix="ax-", dir="/tmp") as directory,
        socket.socket(socket.AF_UNIX) as server,
    ):
        path = str(Path(directory) / "socket")
        server.bind(path)
        server.listen()
        server.settimeout(2)
        requests = []

        def respond():
            for reply in replies:
                with server.accept()[0] as client:
                    with client.makefile("rb") as stream:
                        requests.append(json.load(stream))
                    client.sendall(reply)

        responder = threading.Thread(target=respond, daemon=True)
        responder.start()
        results = check(path)
        responder.join(3)
        assert not responder.is_alive()
        return requests, results


def test_pi_registers_a_verified_inbox_and_gets_messages_by_id(monkeypatch):
    monkeypatch.setenv("AGENT_SHELL", "pi")
    monkeypatch.setenv("PI_SESSION_FILE", PI)
    assert tabs.deliver("pi", PI, "x")[0] == 75  # no inbox yet

    def check(path):
        monkeypatch.setenv("AXON_PI_SOCKET", path)
        assert cli(["register-pi"]) == 0
        send = ["deliver", "pi", PI, "--say", "check the review", "--id", "ab12cd34"]
        return [cli(send) for _ in range(4)]

    replies = [b"ready\n", b"busy\n", b"session-mismatch\n", b"accepted\n", b""]
    requests, codes = pi_inbox(replies, check)
    message = {"session": PI, "id": "ab12cd34", "text": "check the review"}
    assert requests == [{"session": PI}] + [message] * 4
    assert codes == [75, 75, 0, 1]
    assert tabs.deliver("pi", PI, "x") == (75, "Pi inbox gone")
    assert tabs.deliver("pi", "/sessions/other.jsonl", "x")[0] == 75


def test_an_unverified_pi_inbox_is_not_registered(monkeypatch):
    monkeypatch.setenv("AGENT_SHELL", "pi")
    monkeypatch.setenv("PI_SESSION_FILE", PI)
    monkeypatch.setenv("AXON_PI_SOCKET", "/tmp/axon-no-such-inbox")
    with pytest.raises(SystemExit):
        cli(["register-pi"])
    assert tabs.read_record(tabs.record("pi", "pi", PI)) is None


# --- turn hooks and the entry point --------------------------------------------


def hook(monkeypatch, agent, action, event):
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(event)))
    return cli(["rex-hook", agent, action])


def test_claude_turns_are_recorded_for_the_pane(monkeypatch):
    monkeypatch.setenv("REX_BLOCK", BLOCK)
    monkeypatch.setattr(tabs, "nested_claude", lambda: False)
    monkeypatch.setattr(tabs, "rex_wait_lifecycle", lambda *a, **k: None)
    for action, event, state in (("stop", "Stop", "idle"), ("start", "UserPromptSubmit", "busy")):
        assert (
            hook(monkeypatch, "claude", action, {"hook_event_name": event, "session_id": "s"}) == 0
        )
        turn = tabs.read_record(tabs.turn_path(BLOCK))
        assert (turn["session"], turn["state"]) == ("s", state)
    tabs.turn_path(BLOCK).unlink()
    # a subagent's stop, or another event, is not the conversation's turn
    hook(
        monkeypatch,
        "claude",
        "stop",
        {"hook_event_name": "Stop", "session_id": "s", "agent_id": "a"},
    )
    hook(monkeypatch, "claude", "stop", {"hook_event_name": "UserPromptSubmit", "session_id": "s"})
    assert not tabs.turn_path(BLOCK).exists()


def test_a_nested_claude_does_not_take_over_the_pane(monkeypatch):
    me = os.getppid()
    for table, nested in (
        (f"{me} 50 /bin/sh\n50 1 /opt/claude\n", False),
        (f"{me} 50 claude\n50 40 /bin/zsh\n40 1 /opt/claude\n", True),
    ):
        monkeypatch.setattr(tabs.subprocess, "check_output", lambda *a, table=table, **k: table)
        assert tabs.nested_claude() is nested
    monkeypatch.setenv("REX_BLOCK", BLOCK)
    monkeypatch.setattr(tabs, "nested_claude", lambda: True)
    hook(monkeypatch, "claude", "stop", {"hook_event_name": "Stop", "session_id": "nested"})
    assert not tabs.turn_path(BLOCK).exists()


def test_a_hook_that_cannot_reach_rex_warns_and_never_fails(monkeypatch, capsys):
    monkeypatch.setenv("REX_BLOCK", BLOCK)  # no `rex` on PATH
    monkeypatch.setattr(tabs, "nested_claude", lambda: False)
    tabs.write_record(tabs.record("waiting", "codex", "s"), {"kinds": ["cmd"]})
    assert hook(monkeypatch, "codex", "stop", {"hook_event_name": "Stop", "session_id": "s"}) == 0
    assert capsys.readouterr().err == "axon: could not update the Rex waiting tab\n"


def test_tab_commands_start_without_the_daemon_modules(home):
    script = (
        "import sys; from axon.cli import cli; "
        "code = cli(['deliver', 'pi', '/sessions/none.jsonl', '--say', 'x']); "
        "heavy = [m for m in ('axon.main', 'pydantic', 'structlog', 'httpx') if m in sys.modules]; "
        "sys.exit(99 if heavy else code)"
    )
    env = os.environ | {"PYTHONPATH": str(Path(tabs.__file__).parents[1])}
    result = subprocess.run([sys.executable, "-c", script], env=env, capture_output=True, text=True)
    assert (result.returncode, result.stderr.strip()) == (
        75,
        "Waiting for this Pi session to register an inbox",
    )


# --- settings file, closing an idle Pi tab, the sweep ----------------------------


def test_settings_come_from_the_environment_then_the_config_file(home, monkeypatch):
    assert tabs.setting("close_after") is None
    (home / ".config/axon").mkdir(parents=True)
    (home / ".config/axon/tabs.json").write_text('{"close_after": 0, "claude_command": ["a", "b"]}')
    assert (tabs.setting("close_after"), tabs.setting("claude_command")) == (0, ["a", "b"])
    monkeypatch.setenv("AXON_CLOSE_AFTER", "5")
    assert tabs.setting("close_after") == "5"


def test_pi_open_asks_every_inbox_which_has_the_session(monkeypatch, tmp_path):
    replies = {
        "a": "session-mismatch", "b": "gone", "c": "idle 42 deep/seek", "d": "busy 43 kimi",
        "e": "ready", "f": None,
    }  # fmt: skip
    (tmp_path / "in").mkdir()
    monkeypatch.setattr(tabs, "PI_INBOXES", str(tmp_path / "in/*"))
    for name in replies:
        (tmp_path / "in" / name).touch()
    asked = []
    monkeypatch.setattr(
        tabs,
        "pi_request",
        lambda path, session, **k: asked.append((session, k)) or replies[Path(path).name],
    )
    assert sorted(tabs.pi_open(PI), key=lambda f: f[0]) == [
        (str(tmp_path / "in/c"), "idle", "42", "deep/seek"),
        (str(tmp_path / "in/d"), "busy", "43", "kimi"),
        (str(tmp_path / "in/e"), "unknown", None, None),  # an older extension only says ready
        (str(tmp_path / "in/f"), "unknown", None, None),  # no answer: it may have the session
    ]
    assert set(map(str, asked)) == {str((PI, {"idle": True}))}


def test_only_the_one_tab_that_is_provably_that_pi_is_closed(monkeypatch):
    me = os.getuid()

    def close(foregrounds, fail=False):
        closed = []

        def rex_json(*args):
            if args[:2] == ("block", "close"):
                closed.append(args[2])
                return {}
            if fail:
                raise subprocess.SubprocessError
            return {"foreground": foregrounds[args[3]]}

        monkeypatch.setattr(tabs, "rex_json", rex_json)
        monkeypatch.setattr(
            tabs.subprocess, "check_output", lambda *a, **k: "".join(f"{b}\n" for b in foregrounds)
        )
        return tabs.close_pi_tab("42"), closed

    assert close({"b1": {"pid": 42, "user_id": me}, "b2": {"pid": 7, "user_id": me}}) == (
        True,
        ["b1"],
    )
    assert close({"b1": {"pid": 42, "user_id": me}, "b2": {"pid": 42, "user_id": me}}) == (
        False,
        [],
    )
    assert close({"b1": {"pid": 42, "user_id": me + 1}}) == (False, [])
    assert close({"b1": {"pid": 7, "user_id": me}, "b2": None}) == (False, [])
    assert close({"b1": {"pid": 42, "user_id": me}}, fail=True) == (False, [])


def test_sweep_runs_the_close_pass_once(monkeypatch):
    seen = []
    monkeypatch.setattr(tabs, "close_parked", seen.append)
    assert cli(["sweep"]) == 0 and len(seen) == 1


def test_whoami_prints_the_calling_conversation_as_deliver_takes_it(monkeypatch, capsys, tmp_path):
    monkeypatch.chdir(tmp_path)
    for name in (
        "AGENT_SHELL",
        "AGENT_OP_SESSION",
        "CODEX_THREAD_ID",
        "PI_SESSION_FILE",
        "CLAUDE_PID",
    ):
        monkeypatch.delenv(name, raising=False)
    assert cli(["whoami"]) == 1
    monkeypatch.setenv("AGENT_SHELL", "claude")
    monkeypatch.setenv("AGENT_OP_SESSION", f"claude-{SESSION}")
    monkeypatch.setenv("CODEX_THREAD_ID", "not-this")
    assert cli(["whoami"]) == 0
    assert capsys.readouterr().out == f"claude {SESSION} {os.getcwd()}\n"
    monkeypatch.setenv("AGENT_SHELL", "codex")
    assert cli(["whoami"]) == 0 and capsys.readouterr().out.startswith("codex not-this /")


def test_whoami_names_where_claude_started_not_where_its_shell_moved(monkeypatch, capsys, tmp_path):
    started = tmp_path / "started"
    started.mkdir()
    claude = subprocess.Popen(["sleep", "30"], cwd=started)
    try:
        monkeypatch.chdir(tmp_path)
        monkeypatch.setenv("AGENT_SHELL", "claude")
        monkeypatch.setenv("AGENT_OP_SESSION", f"claude-{SESSION}")
        monkeypatch.setenv("CLAUDE_PID", str(claude.pid))
        assert cli(["whoami"]) == 0
        assert capsys.readouterr().out == f"claude {SESSION} {os.path.realpath(started)}\n"
    finally:
        claude.kill()
        claude.wait()


def test_each_source_reports_its_own_wait_and_a_delivery_ends_the_one_it_answers(monkeypatch):
    who = ("claude", SESSION)
    monkeypatch.setattr(tabs, "remote_codex_tab", lambda identity: None)
    assert cli(["waiting", *who, "--kind", "wake", "--keep-open"]) == 0
    assert cli(["waiting", *who, "--source", "hook-cortex-r1", "--kind", "review"]) == 0
    saved = tabs.read_record(tabs.record("waiting", *who))
    assert (saved["kinds"], saved["keep_open"]) == (["review", "wake"], True)
    assert cli(["waiting", *who, "--clear"]) == 0  # the default source only
    saved = tabs.read_record(tabs.record("waiting", *who))
    assert (saved["kinds"], saved["keep_open"]) == (["review"], False)
    monkeypatch.setattr(tabs, "attempt", lambda *a, **k: (75, "busy"))
    assert tabs.deliver(*who, "x", message_id="hook-cortex-r1")[0] == 75
    assert tabs.waiting_kinds(who) == {"review"}  # not delivered: still waiting
    monkeypatch.setattr(tabs, "attempt", lambda *a, **k: (0, None))
    assert tabs.deliver(*who, "x", message_id="another")[0] == 0
    assert tabs.waiting_kinds(who) == {"review"}
    assert tabs.deliver(*who, "x", message_id="hook-cortex-r1")[0] == 0
    assert tabs.waiting_kinds(who) == set()
