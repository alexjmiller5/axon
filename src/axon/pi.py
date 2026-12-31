"""Continue a task in the Pi session it already has, on the model its agent row names."""

import re

RESUME_LINE = re.compile(r"cd .+? && (?:claude --resume|codex resume|pi --session) \S+.*")
PI_LINE = re.compile(r"cd (?P<cwd>.+?) && pi --session (?P<file>\S+)")
STARTING = 180  # seconds a new tab may take to show up in the process table


def newest(agent_sessions):
    """(folder, session file) when the task's newest resume line is a plain Pi line."""
    lines = [m.group(0).strip() for m in RESUME_LINE.finditer(agent_sessions or "")]
    found = PI_LINE.fullmatch(lines[-1]) if lines else None
    return (found["cwd"], found["file"]) if found else None


def continue_session(
    agent_sessions, model, launcher, say, *, probe, launch, send, restart, receipt, now
):
    """started, delivered, none (nothing to continue) or 'held: why' (try again next pass).

    `probe(file)` lists (inbox, state, pid, model) for each Pi that has the session open, with
    state idle, busy or unknown. A session is never opened twice. An open one gets the message
    only when it runs the required model, since a running Pi cannot change models;
    `restart(pid)` may close an idle one so the next pass reopens it."""
    target = newest(agent_sessions)
    if not target or not model:
        return "none"
    cwd, file = target
    found = probe(file)
    if not found:
        if now - receipt.get(file, 0) < STARTING:
            return "held: the session was just opened"
        receipt[file] = now
        launch(cwd, [*launcher, "--session", file, "--model", model, "--", say])
        return "started"
    if len(found) > 1:
        return "held: the session is open in more than one place"
    inbox, state, pid, running = found[0]
    if state == "unknown":
        return "held: the session is open in a Pi that cannot say what it runs; restart that tab"
    if running != model:
        if state == "idle" and restart(pid):
            return "held: closed the idle session to reopen it on the required model"
        return "held: the session is open on another model"
    return "delivered" if send(inbox, file, say) else "held: the session is busy"
