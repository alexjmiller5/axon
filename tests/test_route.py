"""`axon route`: a message for a task reaches its conversation, or a new agent."""

import json
import sys

import pytest

from axon.main import cli
from fakes import FakeBackend, FakeHub
from test_dispatch import OTHER, TASK, dispatcher

SESSION = "8890e963-396d-495d-826d-1607daf17824"
RESUME = f"cd /tmp && claude --resume {SESSION}"
SAY = "Message #4 arrived for this task. Run `dendrite inbox` to read it."


def queue(tmp_path, monkeypatch, task=TASK, key="msg-4", say=SAY):
    monkeypatch.setenv("AXON_STATE_DIR", str(tmp_path / "state"))
    return cli(["route", task, "--key", key, "--say", say])


def routed(tmp_path, fake, deliver_exit=0):
    """One daemon pass with a scripted deliver command; returns what it was given."""
    seen = tmp_path / "delivered.json"
    script = (
        "import json,sys;"
        f"json.dump(sys.argv[1:], open({str(seen)!r}, 'w')); sys.exit({deliver_exit})"
    )
    backend = FakeBackend()
    d, _, _ = dispatcher(
        tmp_path, fake, backend=backend, deliver_command=[sys.executable, "-c", script]
    )
    d.reconcile()
    return (json.loads(seen.read_text()) if seen.exists() else None), backend


def pending(tmp_path):
    return sorted(p.name for p in (tmp_path / "state" / "routes").glob("*.json"))


def test_a_message_goes_to_the_tasks_newest_conversation(tmp_path, monkeypatch):
    old = "cd /tmp && codex resume 11111111-1111-4111-8111-111111111111"
    fake = FakeHub([{"id": TASK, "dispatch": "Started", "agent_sessions": f"{old}\n{RESUME}"}])
    assert queue(tmp_path, monkeypatch) == 0 and pending(tmp_path) == ["msg-4.json"]
    argv, backend = routed(tmp_path, fake)
    assert argv == ["claude", SESSION, "--cwd", "/tmp", "--key", "msg-4", "--say", SAY]
    assert pending(tmp_path) == [] and fake.patches == [] and backend.calls == []


@pytest.mark.parametrize("sessions, deliver_exit", [(None, 0), (RESUME, 4)])
def test_without_a_resumable_conversation_the_task_gets_a_new_agent(
    tmp_path, monkeypatch, sessions, deliver_exit
):
    fake = FakeHub(
        [{"id": TASK, "agent_sessions": sessions, "due_date": "2999-01-01", "notes": "first"}]
    )
    queue(tmp_path, monkeypatch)
    routed(tmp_path, fake, deliver_exit)
    row = fake.rows[TASK]
    assert row["notes"].startswith("first\n") and row["notes"].endswith(SAY)
    assert row["due_date"] < "2999" and pending(tmp_path) == []
    assert fake.patches[0]["dispatch"] == "Requested"  # the same pass may then start it


def test_a_failed_delivery_or_a_paused_task_keeps_the_message(tmp_path, monkeypatch):
    fake = FakeHub(
        [
            {"id": TASK, "agent_sessions": RESUME},
            {"id": OTHER, "agent_sessions": RESUME, "notes": "PAUSED until Friday"},
        ]
    )
    queue(tmp_path, monkeypatch)
    queue(tmp_path, monkeypatch, task=OTHER, key="msg-5")
    argv, _ = routed(tmp_path, fake, deliver_exit=1)
    assert argv[1] == SESSION and fake.patches == []
    assert pending(tmp_path) == ["msg-4.json", "msg-5.json"]


def test_a_closed_or_unknown_task_drops_the_message(tmp_path, monkeypatch):
    fake = FakeHub([{"id": TASK, "status": "Completed", "agent_sessions": RESUME}])
    queue(tmp_path, monkeypatch)
    queue(tmp_path, monkeypatch, task=OTHER, key="msg-5")
    argv, _ = routed(tmp_path, fake)
    assert argv is None and fake.patches == [] and pending(tmp_path) == []


def test_the_same_key_is_queued_once_and_odd_keys_are_refused(tmp_path, monkeypatch):
    assert queue(tmp_path, monkeypatch) == 0
    assert queue(tmp_path, monkeypatch, say="a different text") == 0
    assert json.loads((tmp_path / "state/routes/msg-4.json").read_text())["say"] == SAY
    assert queue(tmp_path, monkeypatch, key="../escape") == 2
    assert pending(tmp_path) == ["msg-4.json"]
