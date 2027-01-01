"""axon: an outbound long-polling consumer, run by launchd.

axon watch    reconcile, then long-poll the subscription forever
axon once     one reconciliation pass over Requested tasks, no polling
axon retry-failed [--apply]  preview or requeue failed handoffs that never sent a prompt
axon prompt   print the prompt template in effect (copy it to edit)
axon route TASK|--conversation AGENT SESSION --key KEY --say TEXT
                               queue a message for a task's conversation
axon route --template TEMPLATE --key KEY --say TEXT
                               create a task from a Soma task template and request an agent
axon zone     print the time zone of the newest location fix
axon trigger {preview,status,run} NAME   inspect or evaluate a persistent rule
axon deliver AGENT SESSION --say TEXT [--cwd DIR] [--id ID] [--resume]   one send attempt
axon waiting AGENT SESSION [--kind KIND]... [--keep-open] | --clear   what it waits on
axon rex-hook AGENT start|stop   turn hook of an agent in a Rex pane
axon register-pi   save this Pi session's inbox
"""

import json
import argparse
import os
import re
import sys
import subprocess
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid5
from zoneinfo import ZoneInfo

import structlog

from . import tabs
from .config import CredentialError, Settings, _xdg, resolve_token
from .triggers import trigger_cli
from .dispatch import DEFAULT_PROMPT, Dispatcher, quota_axi
from .hub import Hub, HubError
from .rex_runtime import RexCodex
from .schedule import LocationCalendar

log = structlog.get_logger()


def watch(
    hub: Hub, settings: Settings, dispatcher: Dispatcher, *, sleep=time.sleep, iterations=None
):
    dirty, backoff, next_reconcile = True, 1.0, 0.0
    next_healthcheck = next_prune = 0.0
    next_close = time.monotonic() + 60
    while iterations is None or iterations > 0:
        iterations = None if iterations is None else iterations - 1
        if time.monotonic() >= next_close:
            next_close = time.monotonic() + 60
            try:
                tabs.close_waiting(time.time())
            except Exception as error:  # noqa: BLE001 - tried again next minute
                log.warning("could not close a waiting tab", error=type(error).__name__)
        try:
            if dirty or time.monotonic() >= next_reconcile:
                dispatcher.reconcile()
                next_reconcile = time.monotonic() + 30
                dirty = False
                if time.monotonic() >= next_healthcheck:
                    dispatcher.report_health()
                    next_healthcheck = time.monotonic() + 60
                if time.monotonic() >= next_prune:
                    dispatcher.prune_receipts()
                    next_prune = time.monotonic() + 3600
            batch = hub.poll(settings.subscription_id, settings.hold_seconds)
            if batch["events"]:
                # Events are wake-ups; the rows decide. ACK only after the pass.
                dispatcher.handle_ids(
                    e["source"]["row_id"] for e in batch["events"] if e["source"].get("row_id")
                )
                hub.ack(settings.subscription_id, batch["delivery_id"])
            # A quiet long poll is also the clock/dependency wake for held requests.
            if not batch["events"]:
                dirty = True
            backoff = 1.0
        except (HubError, CredentialError) as error:
            dirty = True
            credential = isinstance(error, CredentialError) or error.credential
            delay = min(3600, 3600 if credential else error.retry_after or backoff)
            backoff = min(60.0, backoff * 2)
            log.warning("hub", error=str(error), retry_in=delay)
            sleep(delay)
        except Exception as error:  # noqa: BLE001 - the daemon outlives one bad pass
            dirty = True
            log.error("pass failed", error=f"{type(error).__name__}: {error}")
            sleep(30)


ROW_ID = re.compile(r"[A-Za-z0-9_-]{8,64}")
TEMPLATE_NAMESPACE = UUID("6f0c1d2e-7a4b-4c58-9d3e-2b1a0f9e8d7c")
TEMPLATE_COLUMNS = ("title", "notes", "links", "tags", "project_ids", "agent_id")


def soma(*args: str, stdin: str | None = None) -> str:
    command = json.loads(os.environ.get("AXON_SOMA_COMMAND") or '["soma"]')
    result = subprocess.run(
        [*command, *args], input=stdin, capture_output=True, text=True, timeout=120, check=False
    )
    if result.returncode:
        raise RuntimeError(f"soma {args[0]} exit {result.returncode}")
    return result.stdout


def create_from_template(template: str, key: str, say: str) -> str:
    """Copy a Soma task template into a new requested task, once per template and key."""
    task = uuid5(TEMPLATE_NAMESPACE, f"{template}:{key}").hex
    if json.loads(soma("sql", f"SELECT id FROM tasks WHERE id = '{task}'")):
        return f"already created {task}"
    rows = json.loads(
        soma(
            "sql",
            f"SELECT {', '.join(TEMPLATE_COLUMNS)} FROM task_templates "
            f"WHERE id = '{template}' AND deleted_at IS NULL",
        )
    )
    if not rows or not rows[0].get("title"):
        raise RuntimeError("the task template is missing, deleted or untitled")
    zone = os.environ.get("AXON_TIME_ZONE")
    local = datetime.now(UTC).astimezone(ZoneInfo(zone) if zone else None)
    start = timedelta(minutes=int(os.environ.get("AXON_DAY_START_MINUTES") or 0))
    today = (local - start).date().isoformat()
    row = {k: v for k, v in rows[0].items() if v not in (None, "")}
    for column in ("tags", "project_ids"):
        if isinstance(row.get(column), str):
            row[column] = json.loads(row[column])
    note = f"{today}: {say} (task template {template})"
    row.update(
        id=task,
        notes=f"{row['notes']}\n{note}" if row.get("notes") else note,
        status="To Do",
        lane="AI",
        priority="High",
        dispatch="Requested",
        due_date=today,
    )
    soma("insert", "tasks", stdin=json.dumps([row]))
    try:
        soma("sync")  # the daemon reads the hub; background sync covers a failure here
    except (RuntimeError, OSError, subprocess.SubprocessError):
        pass
    return f"created {task}"


def route_cli(argv: list[str]) -> int:
    """Queue a message for a task; the running daemon delivers it. Needs no hub settings."""
    parser = argparse.ArgumentParser(prog="axon route", exit_on_error=False)
    parser.add_argument("task", nargs="?")
    parser.add_argument(
        "--conversation",
        nargs=2,
        metavar=("AGENT", "SESSION"),
        help="in place of the task: the open task that lists this conversation",
    )
    parser.add_argument("--template", help="in place of the task: a Soma task template to copy")
    parser.add_argument("--key", required=True, help="a message with the same key is queued once")
    parser.add_argument("--say", required=True, help="text for the agent; never untrusted content")
    try:
        opts = parser.parse_args(argv)
    except argparse.ArgumentError as error:
        print(f"axon route: {error}", file=sys.stderr)
        return 2
    targets = [opts.task, opts.conversation and all(opts.conversation), opts.template]
    if sum(map(bool, targets)) != 1:
        print(
            "axon route: pass a task, --conversation AGENT SESSION or --template TEMPLATE",
            file=sys.stderr,
        )
        return 2
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,119}", opts.key):
        print("axon route: --key takes letters, digits, dot, dash and underscore", file=sys.stderr)
        return 2
    if opts.template:
        if not ROW_ID.fullmatch(opts.template):
            print("axon route: --template takes a task template ID", file=sys.stderr)
            return 2
        try:
            print(create_from_template(opts.template, opts.key, opts.say))
        except (RuntimeError, OSError, ValueError, subprocess.SubprocessError) as error:
            print(f"axon route: {error}", file=sys.stderr)
            return 1
        return 0
    state = os.environ.get("AXON_STATE_DIR")
    routes = (Path(state) if state else _xdg("XDG_STATE_HOME", ".local/state")) / "routes"
    if opts.conversation and not routes.is_dir():
        print("axon route: no Axon daemon runs on this Mac", file=sys.stderr)
        return 1
    routes.mkdir(parents=True, exist_ok=True)
    request = {"task": opts.task, "say": opts.say}
    if opts.conversation:
        request = {"conversation": opts.conversation, "say": opts.say}
    draft = routes / f".{opts.key}.{os.getpid()}.tmp"
    draft.write_text(json.dumps(request))
    try:
        os.link(draft, routes / f"{opts.key}.json")  # atomic, and never replaces a queued one
        print(f"queued {opts.key}")
    except FileExistsError:
        print(f"already queued {opts.key}")
    finally:
        draft.unlink()
    return 0


def cli(argv: list[str] | None = None) -> int:
    previous = structlog.get_config()
    try:
        return _cli(argv)
    finally:
        structlog.configure(**previous)


def _cli(argv: list[str] | None = None) -> int:
    args = argv if argv is not None else sys.argv[1:]
    command = args[0] if args else "--help"
    if command == "trigger":
        return trigger_cli(args[1:])
    if command == "route":
        return route_cli(args[1:])
    if command not in ("watch", "once", "prompt", "zone", "retry-failed"):
        print(__doc__.strip(), file=sys.stderr)
        return 0 if command in ("-h", "--help") else 2
    if command == "retry-failed" and args[1:] not in ([], ["--apply"]):
        print("Usage: axon retry-failed [--apply]", file=sys.stderr)
        return 0 if args[1:] in (["-h"], ["--help"]) else 2
    structlog.configure(
        logger_factory=structlog.PrintLoggerFactory(file=sys.stderr),
        processors=[
            structlog.processors.TimeStamper(fmt="iso", utc=True),
            structlog.processors.add_log_level,
            structlog.processors.JSONRenderer(),
        ],
    )
    settings = Settings()
    if command == "prompt":
        path = settings.prompt_file
        print(path.read_text() if path.exists() else DEFAULT_PROMPT, end="")
        return 0
    settings.state_dir.mkdir(parents=True, exist_ok=True)
    hub = Hub(settings.hub_url, lambda: resolve_token(settings))
    backend = None  # previews and requeues never launch an agent
    if command in ("watch", "once"):
        if not all((settings.rex_socket, settings.rex_codex_socket, settings.rex_session)):
            print(
                "Rex requires REX_SOCKET, REX_CODEX_SOCKET and REX_SESSION settings",
                file=sys.stderr,
            )
            return 2
        backend = RexCodex(
            settings.state_dir,
            settings.rex_codex_socket,
            settings.rex_socket,
            settings.rex_session,
            claude_enabled=settings.runtime == "rex",
            create_session=settings.rex_create_session,
            prompt_file=settings.prompt_file,
        )
    dispatcher = Dispatcher(hub, settings, backend, quota_axi(settings))
    if command == "zone":
        calendar = LocationCalendar(
            hub, settings.location_stream, settings.state_dir / "location.json"
        )
        try:
            zone = calendar.zone(datetime.now(UTC), fresh=True)
        except (HubError, CredentialError) as error:
            zone = None
            print(f"zone unavailable: {error}", file=sys.stderr)
        if zone is None:
            return 1
        print(zone.key)
    elif command == "retry-failed":
        apply = args[1:] == ["--apply"]
        try:
            tasks = dispatcher.retry_failed(apply=apply)
        except (HubError, CredentialError) as error:
            print(f"retry failed: {error}", file=sys.stderr)
            return 1
        print(json.dumps({"mode": "requeued" if apply else "preview", "tasks": tasks}))
    elif command == "once":
        dispatcher.reconcile()
    else:
        log.info("watching", hub=settings.hub_url, subscription=settings.subscription_id)
        watch(hub, settings, dispatcher)
    return 0


if __name__ == "__main__":
    sys.exit(cli())
