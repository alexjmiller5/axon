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


TEMPLATE = "c" * 32
FAKE_SOMA = """
import json, sys
from pathlib import Path
store = Path(sys.argv[1])
state = json.loads(store.read_text())
command = sys.argv[2]
state["calls"].append(command)
if command == "sync":
    store.write_text(json.dumps(state))
    sys.exit(state.get("sync_exit", 0))
if command == "insert":
    state["tasks"].extend(json.load(sys.stdin))
    print("[]")
elif "FROM task_templates" in sys.argv[3]:
    print(json.dumps([t for t in state["templates"] if "'" + t["id"] + "'" in sys.argv[3]]))
else:
    print(json.dumps([{"id": t["id"]} for t in state["tasks"] if "'" + t["id"] + "'" in sys.argv[3]]))
store.write_text(json.dumps(state))
"""


def template_route(tmp_path, monkeypatch, *args, templates=None, sync_exit=0):
    """`axon route --template` against a scripted Soma command; returns exit code and its state."""
    store, script = tmp_path / "soma.json", tmp_path / "soma.py"
    script.write_text(FAKE_SOMA)
    if not store.exists():
        row = {"id": TEMPLATE, "title": "Clean up", "notes": "Steps.", "links": None}
        row |= {"tags": '["Chore"]', "project_ids": None, "agent_id": "d" * 32}
        rows = [row] if templates is None else templates
        store.write_text(
            json.dumps({"calls": [], "tasks": [], "templates": rows, "sync_exit": sync_exit})
        )
    monkeypatch.setenv("AXON_SOMA_COMMAND", json.dumps([sys.executable, str(script), str(store)]))
    monkeypatch.setenv("AXON_TIME_ZONE", "UTC")
    code = cli(["route", *args, "--key", "rule-1", "--say", SAY])
    return code, json.loads(store.read_text())


def test_a_template_becomes_one_requested_task_per_key(tmp_path, monkeypatch, capsys):
    code, state = template_route(tmp_path, monkeypatch, "--template", TEMPLATE)
    (task,) = state["tasks"]
    assert code == 0 and capsys.readouterr().out == f"created {task['id']}\n"
    assert (
        task["title"] == "Clean up" and task["tags"] == ["Chore"] and task["agent_id"] == "d" * 32
    )
    assert task["notes"].startswith("Steps.\n") and task["notes"].endswith(
        f"{SAY} (task template {TEMPLATE})"
    )
    wanted = {"status": "To Do", "lane": "AI", "priority": "High", "dispatch": "Requested"}
    assert wanted.items() <= task.items() and task["due_date"] in task["notes"]
    assert "links" not in task and "project_ids" not in task and state["calls"][-1] == "sync"
    code, state = template_route(tmp_path, monkeypatch, "--template", TEMPLATE)
    assert code == 0 and len(state["tasks"]) == 1
    assert capsys.readouterr().out == f"already created {task['id']}\n"


def test_a_failed_sync_does_not_fail_the_creation(tmp_path, monkeypatch):
    code, state = template_route(tmp_path, monkeypatch, "--template", TEMPLATE, sync_exit=1)
    assert code == 0 and len(state["tasks"]) == 1


@pytest.mark.parametrize("templates", [[], [{"id": TEMPLATE, "title": ""}]])
def test_a_missing_or_untitled_template_creates_nothing(tmp_path, monkeypatch, templates):
    code, state = template_route(tmp_path, monkeypatch, "--template", TEMPLATE, templates=templates)
    assert code == 1 and state["tasks"] == [] and "insert" not in state["calls"]


def test_a_template_needs_a_plain_id_and_no_other_target(tmp_path, monkeypatch):
    for args in (["--template", "x' OR 1"], [TASK, "--template", TEMPLATE]):
        code, state = template_route(tmp_path, monkeypatch, *args)
        assert code == 2 and state["calls"] == []


def test_zone_prints_the_newest_fix_zone_or_fails(tmp_path, monkeypatch, capsys):
    from zoneinfo import ZoneInfo

    from test_dispatch import settings

    found = [ZoneInfo("Europe/Paris")]
    monkeypatch.setattr("axon.main.Settings", lambda: settings(tmp_path))
    monkeypatch.setattr("axon.main.LocationCalendar.zone", lambda self, now, fresh: found[0])
    assert cli(["zone"]) == 0 and capsys.readouterr().out == "Europe/Paris\n"
    found[0] = None
    assert cli(["zone"]) == 1 and capsys.readouterr().out == ""
