from axon import pi

FILE = "/tmp/sessions/2026-12-30_abc.jsonl"
LINES = f"cd ~ && claude --resume 11111111-2222-3333-4444-555555555555\ncd /home/me && pi --session {FILE}\n"
LAUNCHER = ["wrap", "exec", "pi", "--provider", "nano"]


def run(table="", receipt=None, sessions=LINES, model="deep/seek", may_restart=False):
    calls = []
    outcome = pi.continue_session(
        sessions,
        model,
        LAUNCHER,
        "task is due",
        launch=lambda cwd, argv: calls.append(("launch", cwd, argv)),
        send=lambda file, text: calls.append(("send", file, text)) or 0,
        restart=lambda file, pids: calls.append(("restart", file, pids)) or may_restart,
        table=table,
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


def test_closed_session_opens_once_with_the_required_model():
    receipt = {}
    outcome, calls = run(receipt=receipt)
    assert outcome == "started"
    assert calls == [
        (
            "launch",
            "/home/me",
            [*LAUNCHER, "--session", FILE, "--model", "deep/seek", "--", "task is due"],
        )
    ]
    # The tab is still starting: a second pass must not open the session again.
    outcome, calls = run(receipt=receipt)
    assert (outcome, calls) == ("held: the session was just opened", [])


def test_open_on_the_required_model_gets_the_message():
    table = f" 10 wrap exec pi --provider nano --session {FILE} --model deep/seek\n 11 node pi --session {FILE} --model deep/seek"
    outcome, calls = run(table)
    assert (outcome, calls) == ("delivered", [("send", FILE, "task is due")])


def test_open_on_another_or_unknown_model_holds():
    for command in (
        f"pi --session {FILE}",
        f"pi --session {FILE} --model kimi",
        f"pi --model kimi --session {FILE}",
    ):
        outcome, calls = run(f" 10 {command}")
        assert outcome == "held: the session is open on another model"
        assert calls == [("restart", FILE, ["10"])]


def test_an_idle_session_on_another_model_may_be_closed_and_is_reopened_next_pass():
    outcome, calls = run(f" 10 pi --session {FILE}\n 11 node pi --session {FILE}", may_restart=True)
    assert outcome == "held: closed the idle session to reopen it on the required model"
    assert calls == [("restart", FILE, ["10", "11"])]
    assert run("")[0] == "started"


def test_another_session_with_a_longer_name_is_not_this_one():
    outcome, calls = run(f" 10 pi --session {FILE}.bak --model deep/seek")
    assert outcome == "started"


def test_busy_inbox_holds_and_no_pi_line_reports_none():
    outcome = pi.continue_session(
        LINES,
        "deep/seek",
        LAUNCHER,
        "x",
        launch=None,
        send=lambda f, t: 75,
        restart=None,
        table=f" 1 pi --session {FILE} --model deep/seek",
        receipt={},
        now=0.0,
    )
    assert outcome == "held: the session is busy"
    assert run(sessions="cd ~ && claude --resume 11111111-2222-3333-4444-555555555555")[0] == "none"


def test_a_model_is_required():
    assert run(model=None)[0] == "none"
