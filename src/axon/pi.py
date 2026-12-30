"""Continue a task in the Pi session it already has, on the model its agent row names."""

import re
import shlex

RESUME_LINE = re.compile(r"cd .+? && (?:claude --resume|codex resume|pi --session) \S+.*")
PI_LINE = re.compile(r"cd (?P<cwd>.+?) && pi --session (?P<file>\S+)")
STARTING = 180  # seconds a new tab may take to show up in the process table


def newest(agent_sessions):
    """(folder, session file) when the task's newest resume line is a plain Pi line."""
    lines = [m.group(0).strip() for m in RESUME_LINE.finditer(agent_sessions or "")]
    found = PI_LINE.fullmatch(lines[-1]) if lines else None
    return (found["cwd"], found["file"]) if found else None


def open_processes(file, table):
    """(pid, --model or None) of each running process that has this session open."""
    found = []
    for line in table.splitlines():
        try:
            pid, *argv = shlex.split(line)
        except ValueError:
            continue
        if any(a == "--session" and b == file for a, b in zip(argv, argv[1:])):
            found.append((pid, next((b for a, b in zip(argv, argv[1:]) if a == "--model"), None)))
    return found


def continue_session(
    agent_sessions, model, launcher, say, *, launch, send, restart, table, receipt, now
):
    """started, delivered, none (nothing to continue) or 'held: why' (try again next pass).

    A session is never opened twice. An open one gets the message only when it runs the
    required model, since a running Pi cannot change models; `restart(file, pids)` may close
    an idle one so the next pass reopens it."""
    target = newest(agent_sessions)
    if not target or not model:
        return "none"
    cwd, file = target
    running = open_processes(file, table)
    if not running:
        if now - receipt.get(file, 0) < STARTING:
            return "held: the session was just opened"
        receipt[file] = now
        launch(cwd, [*launcher, "--session", file, "--model", model, "--", say])
        return "started"
    if any(m != model for _, m in running):
        if restart(file, [pid for pid, _ in running]):
            return "held: closed the idle session to reopen it on the required model"
        return "held: the session is open on another model"
    code = send(file, say)
    return "delivered" if code == 0 else "held: the session is busy"
