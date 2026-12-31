from axon import pi

FILE = "/tmp/sessions/2026-12-30_abc.jsonl"
LINES = f"cd ~ && claude --resume 11111111-2222-3333-4444-555555555555\ncd /home/me && pi --session {FILE}\n"
LAUNCHER = ["wrap", "exec", "pi", "--provider", "nano"]


def run(found=(), receipt=None, sessions=LINES, model="deep/seek", may_restart=False):
    calls = []
    outcome = pi.continue_session(
        sessions,
        model,
        LAUNCHER,
        "task is due",
        probe=lambda file: list(found),
        launch=lambda cwd, argv: calls.append(("launch", cwd, argv)),
        send=lambda inbox, file, text: calls.append(("send", inbox, file, text)) or True,
        restart=lambda pid: calls.append(("restart", pid)) or may_restart,
        receipt=receipt if receipt is not None else {},
        now=1000.0,
    )
    return outcome, calls


def test_newest_line_must_be_pi():
    assert pi.newest(LINES) == ("/home/me", FILE)
    older = f"cd /home/me && pi --session {FILE}\ncd ~ && codex resume 11111111-2222-3333-4444-555555555555"
    assert pi.newest(older) is None
    assert pi.newest("") is None and pi.newest(None) is None
    # Extra arguments are not a plain session line.
    assert pi.newest(f"cd ~ && pi --session {FILE} --model x") is None


def test_a_closed_session_is_started_with_the_model_and_the_message_once():
    receipt = {}
    outcome, calls = run(receipt=receipt)
    argv = [*LAUNCHER, "--session", FILE, "--model", "deep/seek", "--", "task is due"]
    assert (outcome, calls) == ("started", [("launch", "/home/me", argv)])
    # Until the new tab answers, a second pass must not open it again.
    assert run(receipt=receipt) == ("held: the session was just opened", [])
    receipt[FILE] = 1000.0 - pi.STARTING
    assert run(receipt=receipt)[0] == "started"


def test_an_open_session_on_the_model_gets_the_message():
    outcome, calls = run([("/in", "idle", "7", "deep/seek")])
    assert (outcome, calls) == ("delivered", [("send", "/in", FILE, "task is due")])
    outcome = pi.continue_session(
        LINES, "deep/seek", LAUNCHER, "x", probe=lambda f: [("/in", "busy", "7", "deep/seek")],
        launch=None, send=lambda *a: False, restart=None, receipt={}, now=0,
    )  # fmt: skip
    assert outcome == "held: the session is busy"


def test_an_open_session_on_another_model_is_held_or_closed_when_idle_and_allowed():
    other = [("/in", "idle", "7", "kimi")]
    assert run(other) == ("held: the session is open on another model", [("restart", "7")])
    outcome, calls = run(other, may_restart=True)
    assert outcome == "held: closed the idle session to reopen it on the required model"
    assert calls == [("restart", "7")]
    # busy is never closed, even when closing is allowed
    assert run([("/in", "busy", "7", "kimi")], may_restart=True) == (
        "held: the session is open on another model", [],
    )  # fmt: skip


def test_an_unknown_or_doubly_open_session_is_held_untouched():
    assert run([("/in", "unknown", None, None)], may_restart=True)[1] == []
    assert run([("/a", "idle", "7", "deep/seek"), ("/b", "idle", "8", "deep/seek")])[1] == []
    assert run([("/in", "unknown", None, None)])[0].startswith("held:")


def test_nothing_to_continue():
    assert run(sessions="cd ~ && claude --resume x")[0] == "none"
    assert run(model=None)[0] == "none"
