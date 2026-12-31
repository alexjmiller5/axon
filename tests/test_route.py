"""`axon route`: a message for a task reaches its conversation, or a new agent."""

import json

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


def routed(tmp_path, fake, monkeypatch, deliver_exit=0):
    """One daemon pass with a scripted delivery; returns what it was given."""
    seen = []

    def deliver(*args, **options):
        seen.append((args, options))
        return deliver_exit, "scripted"

    monkeypatch.setattr("axon.dispatch.tabs.deliver", deliver)
    backend = FakeBackend()
    d, _, _ = dispatcher(tmp_path, fake, backend=backend)
    d.reconcile()
    return (seen[0] if seen else None), backend


def pending(tmp_path):
    return sorted(p.name for p in (tmp_path / "state" / "routes").glob("*.json"))


def test_a_message_goes_to_the_tasks_newest_conversation(tmp_path, monkeypatch):
    old = "cd /tmp && codex resume 11111111-1111-4111-8111-111111111111"
    fake = FakeHub([{"id": TASK, "dispatch": "Started", "agent_sessions": f"{old}\n{RESUME}"}])
    assert queue(tmp_path, monkeypatch) == 0 and pending(tmp_path) == ["msg-4.json"]
    sent, backend = routed(tmp_path, fake, monkeypatch)
    assert sent == (("claude", SESSION, SAY), {"cwd": "/tmp"})
    assert pending(tmp_path) == [] and fake.patches == [] and backend.calls == []


@pytest.mark.parametrize("sessions, deliver_exit", [(None, 0), (RESUME, 4)])
def test_without_a_resumable_conversation_the_task_gets_a_new_agent(
    tmp_path, monkeypatch, sessions, deliver_exit
):
    fake = FakeHub(
        [{"id": TASK, "agent_sessions": sessions, "due_date": "2999-01-01", "notes": "first"}]
    )
    queue(tmp_path, monkeypatch)
    routed(tmp_path, fake, monkeypatch, deliver_exit)
    row = fake.rows[TASK]
    assert row["notes"].startswith("first\n") and row["notes"].endswith(SAY)
    assert row["due_date"] < "2999" and pending(tmp_path) == []
    assert fake.patches[0]["dispatch"] == "Requested"  # the same pass may then start it


def test_a_busy_conversation_or_a_paused_task_keeps_the_message(tmp_path, monkeypatch):
    fake = FakeHub(
        [
            {"id": TASK, "agent_sessions": RESUME},
            {"id": OTHER, "agent_sessions": RESUME, "notes": "PAUSED until Friday"},
        ]
    )
    queue(tmp_path, monkeypatch)
    queue(tmp_path, monkeypatch, task=OTHER, key="msg-5")
    sent, _ = routed(tmp_path, fake, monkeypatch, deliver_exit=75)
    assert sent[0][1] == SESSION and fake.patches == []
    assert pending(tmp_path) == ["msg-4.json", "msg-5.json"]


def test_an_uncertain_send_is_kept_aside_and_never_replayed(tmp_path, monkeypatch):
    fake = FakeHub([{"id": TASK, "agent_sessions": RESUME}])
    queue(tmp_path, monkeypatch)
    routed(tmp_path, fake, monkeypatch, deliver_exit=1)
    assert pending(tmp_path) == [] and fake.patches == []
    assert (tmp_path / "state" / "routes" / "msg-4.uncertain").exists()
    sent, _ = routed(tmp_path, fake, monkeypatch)
    assert sent is None


def test_a_closed_or_unknown_task_drops_the_message(tmp_path, monkeypatch):
    fake = FakeHub([{"id": TASK, "status": "Completed", "agent_sessions": RESUME}])
    queue(tmp_path, monkeypatch)
    queue(tmp_path, monkeypatch, task=OTHER, key="msg-5")
    sent, _ = routed(tmp_path, fake, monkeypatch)
    assert sent is None and fake.patches == [] and pending(tmp_path) == []


def test_the_same_key_is_queued_once_and_odd_keys_are_refused(tmp_path, monkeypatch):
    assert queue(tmp_path, monkeypatch) == 0
    assert queue(tmp_path, monkeypatch, say="a different text") == 0
    assert json.loads((tmp_path / "state/routes/msg-4.json").read_text())["say"] == SAY
    assert queue(tmp_path, monkeypatch, key="../escape") == 2
    assert pending(tmp_path) == ["msg-4.json"]


def converse(tmp_path, monkeypatch, *args):
    monkeypatch.setenv("AXON_STATE_DIR", str(tmp_path / "state"))
    return cli(["route", *args, "--key", "wake-1", "--say", SAY])


def test_a_conversation_that_is_gone_hands_its_message_to_a_new_agent(tmp_path, monkeypatch):
    (tmp_path / "state/routes").mkdir(parents=True)
    done, older = {"status": "Completed"}, {"updated_at": "2020-01-01T00:00:00Z"}
    fake = FakeHub(
        [
            {"id": "a" * 32, "agent_sessions": RESUME} | done,
            {"id": "b" * 32, "agent_sessions": RESUME} | older,
            {"id": TASK, "status": "In Progress", "agent_sessions": RESUME},
            {"id": OTHER},
        ]
    )
    assert converse(tmp_path, monkeypatch, "--conversation", "claude", SESSION) == 0
    routed(tmp_path, fake, monkeypatch, deliver_exit=4)
    assert fake.rows[TASK]["notes"].endswith(SAY) and pending(tmp_path) == []
    assert all(fake.rows[t]["notes"] is None for t in ("a" * 32, "b" * 32, OTHER))


def test_a_gone_conversation_without_an_open_task_drops_its_message(tmp_path, monkeypatch):
    (tmp_path / "state/routes").mkdir(parents=True)
    fake = FakeHub([{"id": TASK, "status": "Completed", "agent_sessions": RESUME}, {"id": OTHER}])
    converse(tmp_path, monkeypatch, "--conversation", "claude", SESSION)
    sent, _ = routed(tmp_path, fake, monkeypatch)
    assert sent is None and fake.patches == [] and pending(tmp_path) == []


def test_a_conversation_is_refused_without_a_daemon_or_a_session(tmp_path, monkeypatch):
    assert converse(tmp_path, monkeypatch, "--conversation", "claude", SESSION) == 1
    assert converse(tmp_path, monkeypatch, "--conversation", "claude", "") == 2
    assert converse(tmp_path, monkeypatch) == 2
    assert converse(tmp_path, monkeypatch, TASK, "--conversation", "claude", SESSION) == 2
    assert not (tmp_path / "state/routes").exists()
    routed(tmp_path, FakeHub(), monkeypatch)
    assert converse(tmp_path, monkeypatch, "--conversation", "claude", SESSION) == 0
