"""Local Claude Code office for the selected workspace."""
import argparse
from datetime import datetime
from functools import lru_cache
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shlex
import shutil
import signal
import subprocess
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Lock
from urllib.parse import parse_qs, unquote, urlsplit

import office_config
import attachments
import delegation
import dispatch
import codex_office
import execution
import permissions
import terminal_bridge

HERE = Path(__file__).resolve().parent
ROOT = office_config.PROJECT
CODEX = codex_office.CodexOffice() if office_config.ENGINE == 'codex' else None
ATTACHMENTS = office_config.DATA / "attachments"
CLAUDE = Path(os.environ.get("CLAUDE_CONFIG_DIR", Path.home() / ".claude")).expanduser()
TODO = office_config.TODO
# Preview mode: reads everything, sends nothing (used to show the new office next to the old one).
READONLY = os.environ.get("OFFICE_READONLY") == "1"
DISMISSED = office_config.DATA / "dismissed.json"
SILENT_AFTER = 20 * 60
TODO_LOCK = Lock()
TODO_NOTICE = "Ya respondí todas tus preguntas del TO-DO. Revisá las respuestas en el archivo TO-DO de esta oficina."
SESSION_STATE = office_config.DATA / "session-state"
ID = re.compile(r"[a-zA-Z0-9_-]{1,128}\Z")
DECISION = re.compile(
    r"^\s*(?:#{1,6}\s*)?(?:\*{1,2})?(?:decisión directa|consulta agrupada|decisiones (?:pendientes|para (?:el |la )?dueñ[oa])|"
    r"consulta(?:s)? (?:al dueñ[oa]|para (?:vos|el dueñ[oa])))\b", re.I
)
SECRET = re.compile(r"(?i)(?:sk-(?:ant-)?[\w-]{16,}|gh[pousr]_[\w]{20,}|bearer\s+[\w./+=-]{12,}|"
                    r"(?:password|contraseña|api[_ -]?key|token)\s*[:=]\s*[\x22']?\S+)")
PASTED_CONTENT = re.compile(r'(?ms)^<pasted_content(?P<attrs> id="[a-zA-Z0-9_-]+")>\r?\n'
                            r'(.*?)\r?\n</pasted_content(?P=attrs)>[ \t]*(?=\r?$)')
PEER_MESSAGE = ("Another Claude session sent", "Message from @")
INTERNAL_USER_TAG = re.compile(
    r"<(?:system-reminder|task-notification|teammate-message|command-(?:name|message|args)|"
    r"local-command-(?:caveat|stdout|stderr)|user-prompt-submit-hook)(?=[\s>])"
)


def clean(value, size=240):
    if not isinstance(value, str):
        return ""
    return SECRET.sub("[oculto]", value.replace("\x00", "")).strip()[:size]


def inside(path):
    try:
        return Path(path).is_absolute() and Path(path).resolve().is_relative_to(ROOT)
    except (TypeError, ValueError, OSError):
        return False


def read_json(path):
    try:
        value = json.loads(path.read_bytes())
        return value if isinstance(value, dict) else {}
    except (ValueError, OSError):
        return {}


def modified(path):
    try:
        return path.stat().st_mtime
    except OSError:
        return 0


def recent_rows(path, limit=768_000):
    try:
        with path.open("rb") as file:
            size = file.seek(0, 2)
            file.seek(max(0, size - limit))
            if size > limit:
                file.readline()
            rows = []
            for line in file:
                if b'"type":"api-request-blob"' in line:
                    continue
                try:
                    row = json.loads(line)
                    if isinstance(row, dict):
                        rows.append(row)
                except (ValueError, UnicodeError):
                    continue
            return rows
    except OSError:
        return []


def alive(pid):
    if not isinstance(pid, int) or pid < 1:
        return False
    try:
        os.kill(pid, 0)
        return True
    except PermissionError:
        return True
    except ProcessLookupError:
        return False


def transcript(cwd, session_id):
    projects = CLAUDE / "projects"
    project = re.sub(r"[^\w-]", "-", cwd)
    preferred = projects / project / f"{session_id}.jsonl"
    if preferred.is_file():
        return preferred
    return next(projects.glob(f"*/{session_id}.jsonl"), preferred)


def plain(content):
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    return "\n".join(part.get("text", "") for part in content if part.get("type") == "text")


def human_prompt(row, text):
    text = text.strip()
    if not text or row.get("isMeta") or row.get("promptSource") == "system":
        return ""
    # Older transcripts lack turnOrigin. Suppress known internal messages in that format.
    if row.get("turnOrigin") != "human" and (text.startswith(PEER_MESSAGE) or INTERNAL_USER_TAG.match(text)):
        return ""
    return PASTED_CONTENT.sub(lambda match: match[2], text)


def queued_prompt(row):
    """Owner text typed while Claude was busy: stored as a queued_command attachment, never as a user row."""
    attachment = row.get("attachment") or {}
    if row.get("type") != "attachment" or attachment.get("type") != "queued_command":
        return ""
    if (attachment.get("origin") or {}).get("kind") != "human":
        return ""
    return plain(attachment.get("prompt")).strip()


def normalized(text):
    return " ".join(PASTED_CONTENT.sub(lambda match: match[2], text or "").split())


def find_receipt(path, start, message):
    """Looks in the transcript, after byte `start`, for proof that Claude got `message`."""
    want = normalized(message)[:80]
    try:
        with path.open("rb") as file:
            file.seek(start)
            data = file.read()
    except (OSError, AttributeError):
        return ""
    state = ""
    for line in data.splitlines():
        try:
            row = json.loads(line)
        except (ValueError, UnicodeError):
            continue
        kind = row.get("type")
        if kind == "queue-operation" and row.get("operation") == "enqueue":
            text = row.get("content")
        elif kind == "user":
            text = plain((row.get("message") or {}).get("content"))
        elif kind == "attachment":
            text = queued_prompt(row)
        else:
            continue
        if isinstance(text, str) and want and want in normalized(text):
            if kind != "queue-operation":
                return "received"
            state = "queued"
    return state


def size_of(path):
    try:
        return path.stat().st_size
    except (OSError, AttributeError):
        return 0


def live_panes():
    """Every tmux pane alive on this Mac, across sockets; None when tmux cannot be asked."""
    binary = shutil.which("tmux")
    if not binary:
        return None
    root = Path(os.environ.get("TMUX_TMPDIR", "/tmp")) / f"tmux-{os.getuid()}"
    panes = set()
    for socket in root.glob("*"):
        try:
            result = subprocess.run([binary, "-S", str(socket), "list-panes", "-a", "-F", "#{pane_id}"],
                                    capture_output=True, text=True, timeout=2)
        except (OSError, subprocess.SubprocessError):
            return None
        panes.update(result.stdout.split())
    return panes


def dismissed():
    value = read_json(DISMISSED).get("keys")
    return set(value) if isinstance(value, list) else set()


def reverse_log_lines(file, end):
    suffix = b""
    oversized = False
    max_line = 4_000_000
    while end:
        start = max(0, end - 128_000)
        file.seek(start)
        pieces = file.read(end - start).split(b"\n")
        end = start
        if len(pieces) == 1:
            if not oversized and len(pieces[0]) + len(suffix) <= max_line:
                suffix = pieces[0] + suffix
            else:
                oversized, suffix = True, b""
            continue
        offset = start + sum(map(len, pieces[:-1])) + len(pieces) - 1
        if not oversized and len(pieces[-1]) + len(suffix) <= max_line:
            yield offset, pieces[-1] + suffix
        for piece in reversed(pieces[1:-1]):
            offset -= len(piece) + 1
            yield offset, piece
        oversized, suffix = False, pieces[0]
    if not oversized and suffix:
        yield 0, suffix


def model_runtime(model, effort, source):
    if (not isinstance(model, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/@-]{0,119}", model)
            or model.lower() in {"inherit", "default", "unknown", "synthetic"} or SECRET.search(model)):
        model = ""
    if isinstance(effort, dict):
        effort = effort.get("level")
    effort = effort.lower() if isinstance(effort, str) else ""
    if effort not in ("low", "medium", "high", "xhigh", "max") and not (effort == "auto" and source == "configured"):
        effort = ""
    return {"model": model, "effort": effort, "source": source} if model or effort else None


@lru_cache(maxsize=512)
def recorded_runtime(path, size, revision, since=0, until=None, confirmed=False, marker=""):
    needles = [json.dumps(marker, ensure_ascii=flag)[1:-1].encode() for flag in (False, True)] if marker else ()
    observed = None
    try:
        with path.open("rb") as file:
            for _, raw in reverse_log_lines(file, min(size, file.seek(0, 2))):
                possible_receipt = bool(needles and b'"user"' in raw[:256] and any(needle in raw for needle in needles))
                if not possible_receipt and not any(name in raw[:256] for name in (b'"assistant"', b'"api-request"')):
                    continue
                try:
                    row = json.loads(raw)
                    if since or until is not None:
                        at = timestamp(row.get("timestamp"))
                        if not at or (until is not None and at >= until):
                            continue
                        if at < since:
                            return None
                    kind = row.get("type")
                    if kind == "user" and possible_receipt:
                        return observed
                    if kind == "assistant" and not row.get("isMeta"):
                        message = row.get("message") or {}
                        effort = row.get("perTurnEffort") or row.get("effort")
                        runtime = model_runtime(message.get("model"), effort, "observed")
                    elif kind == "api-request" and not confirmed:
                        origin = (row.get("querySource") or "").split(":", 1)[0]
                        if origin not in {"repl_main_thread", "sdk", "agent"}:
                            continue
                        params = row.get("params") or {}
                        output = params.get("output_config") or {}
                        runtime = model_runtime(params.get("model"), output.get("effort"), "observed")
                    else:
                        continue
                except (ValueError, AttributeError, TypeError):
                    continue
                if runtime and runtime["model"]:
                    if not marker:
                        return runtime
                    observed = observed or runtime
    except OSError:
        pass
    return None


def runtime_for(path, metadata=None, *, since=0, until=None, confirmed=False, marker=""):
    if path is not None:
        try:
            stat = path.stat()
        except OSError:
            stat = None
        if stat is not None:
            runtime = recorded_runtime(path, stat.st_size, (stat.st_ino, stat.st_mtime_ns), since, until, confirmed, marker)
            if runtime:
                return runtime
    metadata = metadata or {}
    return model_runtime(metadata.get("model"), metadata.get("effort") or metadata.get("effortLevel"), "configured")


def chat_page(path, before=None, page_size=40):
    messages = []
    try:
        with path.open("rb") as file:
            size = file.seek(0, 2)
            end = size if before is None else min(size, max(0, before))
            for offset, raw in reverse_log_lines(file, end):
                if (b'"message"' not in raw and b'"queued_command"' not in raw) or b'"api-request-blob"' in raw[:160]:
                    continue
                try:
                    row = json.loads(raw)
                    kind = row.get("type")
                    queued = queued_prompt(row) if kind == "attachment" else ""
                    if queued:
                        kind = "user"
                    elif kind not in ("user", "assistant") or row.get("isMeta"):
                        continue
                    text = queued or plain((row.get("message") or {}).get("content")).strip()
                except (ValueError, AttributeError, TypeError):
                    continue
                files = []
                if kind == "user":
                    text, files = attachments.split_message(ATTACHMENTS, text if queued else human_prompt(row, text))
                if not text and not files:
                    continue
                if len(messages) == page_size:
                    return messages[::-1], messages[-1]["id"]
                message = {"id": offset, "role": kind, "text": clean(text, 12000 if kind == "user" else 16000)}
                if files:
                    message["attachments"] = [clean(name) for name in files]
                if queued:
                    message["midTurn"] = True
                messages.append(message)
    except OSError:
        pass
    return messages[::-1], None


def file_label(value):
    return Path(value).name if isinstance(value, str) and value else ""


def summarize_tool(name, data):
    if name.startswith("mcp__"):
        return f"Usando {name.split('__')[-1].replace('_', ' ')}"
    label = {
        "Read": "Leyendo", "Edit": "Editando", "Write": "Editando", "Grep": "Buscando en el código",
        "Glob": "Buscando archivos", "Agent": "Delegando", "Bash": "Ejecutando un comando",
        "SendMessage": "Coordinando", "TaskUpdate": "Actualizando tareas",
    }.get(name, f"Usando {name}")
    detail = file_label(data.get("file_path")) or clean(data.get("description") or data.get("summary"), 90)
    return f"{label} · {detail}" if detail else label


def timestamp(value):
    if isinstance(value, (int, float)):
        return value / 1000 if value > 100_000_000_000 else value
    if isinstance(value, str):
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
        except ValueError:
            pass
    return 0


def inspect_trace(path, include_chat=False, chat_before=None):
    title = task = activity = agent_type = reply = ""
    recent = []
    wait = None
    pending = {}
    finished = False
    ended_at = 0
    work_started_at = 0
    background_work = False
    execution_trace = execution.Execution()
    queue = []
    for row in recent_rows(path):
        kind = row.get("type")
        if kind == "queue-operation":
            operation, content = row.get("operation"), row.get("content")
            if operation == "enqueue" and isinstance(content, str):
                queue.append(content)
            elif operation == "dequeue" and queue:
                queue.pop(0)
            elif operation == "remove" and content in queue:
                queue.remove(content)
            elif operation in ("clear", "popAll"):
                queue.clear()
            continue
        if kind == "attachment":
            attachment = row.get("attachment") or {}
            execution_trace.notification(attachment.get("prompt"), timestamp(row.get("timestamp")))
            queued = queued_prompt(row)
            if queued:
                if finished or not work_started_at:
                    work_started_at = timestamp(row.get("timestamp"))
                wait, finished, ended_at, activity = None, False, 0, ""
                task = clean(attachments.split_message(ATTACHMENTS, queued)[0]) or task
        if kind in ("ai-title", "custom-title"):
            title = clean(row.get("customTitle") or row.get("aiTitle") or row.get("title")) or title
        if kind == "agent-name":
            agent_type = clean(row.get("agentName")) or agent_type
        if kind not in ("assistant", "user"):
            continue
        message = row.get("message") or {}
        content = message.get("content", [])
        blocks = content if isinstance(content, list) else []
        text = plain(content)
        if kind == "user":
            at = timestamp(row.get("timestamp"))
            execution_trace.notification(text, at)
            results = [item for item in blocks if item.get("type") == "tool_result"]
            for item in results:
                result = (row.get("toolUseResult") if len(results) == 1 else None) or item.get("content")
                execution_trace.result(item.get("tool_use_id"), result, item.get("is_error"), at)
                if pending.pop(item.get("tool_use_id"), None) and not pending:
                    work_started_at = at
            session_message = row.get("turnOrigin") != "human" and text.lstrip().startswith(PEER_MESSAGE)
            background_notice = row.get("turnOrigin") == "task_notification"
            if session_message or background_notice:
                if finished or not work_started_at:
                    work_started_at = timestamp(row.get("timestamp"))
                activity = "Coordinando con otra sesión" if session_message else "Revisando un aviso en segundo plano"
                finished = False
                ended_at = 0
            human = human_prompt(row, text)
            if human:
                execution_trace.report = ""
                if finished or wait or pending or not work_started_at:
                    work_started_at = timestamp(row.get("timestamp"))
                wait = None
                pending.clear()
                finished = False
                ended_at = 0
                activity = ""
                prompt, files = attachments.split_message(ATTACHMENTS, human)
                task = clean(prompt or ("Adjuntos · " + ", ".join(files)))
            continue
        reason = message.get("stop_reason")
        if (not work_started_at or (finished and reason != "end_turn")) and blocks and not row.get("isMeta"):
            work_started_at = timestamp(row.get("timestamp"))
        if reason == "end_turn":
            finished = True
            ended_at = timestamp(row.get("timestamp"))
        elif reason == "tool_use":
            finished = False
            ended_at = 0
        for item in blocks:
            if item.get("type") != "tool_use":
                continue
            tool = item.get("name", "")
            data = item.get("input") or {}
            if tool == "Monitor" or (tool == "Bash" and data.get("run_in_background")):
                background_work = True
            activity = summarize_tool(tool, data)
            entry = clean(activity, 180)
            execution_trace.started(item.get("id"), entry, tool, data, timestamp(row.get("timestamp")))
            if entry and (not recent or recent[-1] != entry):
                recent = [*recent[-4:], entry]
            if tool == "AskUserQuestion":
                questions = []
                for question in data.get("questions", []):
                    options = [option.get("label") for option in question.get("options", [])]
                    questions.append(clean(question.get("question"), 400) +
                                     ("\n" + " · ".join(clean(o, 80) for o in options if o) if options else ""))
                if questions:
                    pending[item.get("id")] = ("Pregunta de Claude", "\n\n".join(questions))
        lines = text.splitlines()
        if clean(text):
            reply = clean(text, 2200)
            reports = [line for line in lines if execution.WAIT_REPORT.search(line)]
            execution_trace.report = clean(" ".join(reports[-2:]), 420) if reports else ""
        index = next((i for i, line in enumerate(lines) if DECISION.search(line)), None)
        if index is not None:
            decision = clean("\n".join(lines[index:]), 1900)
            wait = ("Consulta directa" if "directa" in lines[index].lower() else "Decisión", decision)
        elif finished and "?" in text[-600:]:
            last = next((line.strip() for line in reversed(lines) if line.strip()), "")
            if last.endswith("?") and re.search(r"\b(quer[eé]s|prefer[ií]s|confirm[aá]s|el[eé]g[ií]s|"
                                                r"cu[aá]l|pod[eé]s confirmar|avanzo|sigo)\b", last, re.I):
                wait = ("Para confirmar", clean(last, 450))
    progress = execution_trace.snapshot()
    chat, cursor = chat_page(path, chat_before) if include_chat else ([], None)
    return {
        "title": title, "task": task, "activity": activity,
        "question": next(reversed(pending.values()), None) if pending else wait,
        "finished": finished, "ended_at": ended_at,
        "background_work": any(job["state"] == "running" for job in progress["jobs"]) or (background_work and not progress["jobs"]),
        "execution": progress,
        "work_started_at": work_started_at,
        "agent_type": agent_type, "reply": reply, "recent": recent, "chat": chat, "chatBefore": cursor,
        "queued": [clean(item, 2000) for item in queue if not item.lstrip().startswith("<")],
    }


def cli_sessions():
    if not shutil.which("claude"):
        return []
    try:
        proc = subprocess.run(["claude", "agents", "--json"], capture_output=True, timeout=3, check=True)
        value = json.loads(proc.stdout)
        return value if isinstance(value, list) else []
    except (ValueError, OSError, subprocess.SubprocessError):
        return []


def session_status(state, trace):
    if trace["question"] or state in ("blocked", "waiting", "needs_input", "needsInput", "needs-input", "permission", "waiting_for_permission"):
        return "waiting"
    if state in ("busy", "working", "running"):
        return "working"
    if state in ("failed", "error"):
        return "failed"
    if state in ("done", "completed", "stopped"):
        return "done"
    return "idle"


def done_since_busy(row, trace):
    status_at = row.get("statusUpdatedAt") or row.get("updatedAt")
    """The reply is over, even if the CLI keeps the session "busy" for teammates or background jobs."""
    return (row.get("kind") == "interactive" and trace["finished"]
            and isinstance(status_at, (int, float)) and status_at > 0
            and trace["ended_at"] * 1000 >= status_at)


def action_for(path, *, pane="", job=None, terminal=None, follow=True):
    if dispatch.PANE.fullmatch(pane or ""):
        return shlex.join(["tmux", "-L", dispatch.SOCKET, "select-window", "-t", pane,
                           ";", "select-pane", "-t", pane, ";", "attach", "-t", pane])
    if job and ID.fullmatch(job):
        return f"claude attach {job}"
    if terminal:
        return shlex.join(["osascript", str(terminal_bridge.SCRIPT), "show", terminal[1]])
    if path and path.is_file():
        tail = ["tail", "-n", "100", *(["-F"] if follow else []), str(path)]
        reader = ["python3", "-u", str(HERE / "server.py"), "--read-transcript"]
        return f"{shlex.join(tail)} | {shlex.join(reader)}"
    return ""


def team_work(team_name):
    tasks = {}
    for path in (CLAUDE / "tasks" / team_name).glob("*.json"):
        task = read_json(path)
        if task.get("id"):
            tasks[str(task["id"])] = task
    owners = {}
    for task in tasks.values():
        if task.get("status") in ("completed", "deleted"):
            continue
        dependencies = []
        for blocked in task.get("blockedBy") or []:
            dependency = tasks.get(str(blocked))
            if dependency and dependency.get("status") not in ("completed", "deleted"):
                title = clean(dependency.get("subject"), 100) or f"Tarea {blocked}"
                owner = clean(dependency.get("owner"), 70)
                dependencies.append(f"{title} ({owner})" if owner else title)
        if not dependencies and task.get("status") != "in_progress":
            continue
        owner = clean(task.get("owner"), 80).split("@", 1)[0] or "team-lead"
        owners.setdefault(owner, []).append({"label": clean(task.get("subject"), 160), "dependencies": dependencies[:4]})
    return owners


def read_office(chat_target=None, chat_before=None):
    if CODEX:
        return codex_office.cards(CODEX, chat_target, chat_before, clean)
    try:
        managed_sessions = dispatch.office_sessions()
    except dispatch.DispatchError:
        managed_sessions = {}
    terminal_pids = terminal_bridge.live_processes()
    ttys = terminal_bridge.terminal_ttys() if terminal_pids else set()
    sessions = {}
    keys_by_job = {}
    for file in (CLAUDE / "sessions").glob("*.json"):
        row = read_json(file)
        sid = row.get("sessionId", "")
        if ID.fullmatch(sid) and inside(row.get("cwd")) and alive(row.get("pid")):
            sessions[sid] = dict(row, sid=sid)
    for row in cli_sessions():
        if not inside(row.get("cwd")):
            continue
        sid = row.get("sessionId") or row.get("session_id") or row.get("id") or ""
        if not ID.fullmatch(sid):
            continue
        job = row.get("id")
        if row.get("kind") == "background" and isinstance(job, str) and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,127}", job):
            keys_by_job[job] = sid
        sessions[sid] = dict(sessions.get(sid, {}), **row, sid=sid)
    # Jobs may have a known ID before writing a session transcript.
    for job in keys_by_job:
        sid = keys_by_job[job]
        sessions[sid]["job"] = job
    teams = {}
    for file in (CLAUDE / "teams").glob("*/config.json"):
        data = read_json(file)
        lead = data.get("leadSessionId") or file.parent.name.removeprefix("session-")
        sid = next((s for s in sessions if s == lead or s.startswith(lead)), None) if lead else None
        if sid:
            teams[sid] = (data.get("members") or [], file.parent.name)
    agents = []
    paths = {}
    panes_alive = live_panes()
    hidden = dismissed()
    for row in sorted(sessions.values(), key=lambda r: r.get("startedAt") or 0, reverse=True):
        sid, cwd = row["sid"], row["cwd"]
        path = transcript(cwd, sid)
        paths[sid] = path
        trace = inspect_trace(path, sid == chat_target, chat_before)
        alias = clean(row.get("name") or row.get("title"), 120)
        managed = managed_sessions.get(sid, {})
        office_leader = bool(managed)
        leader = office_leader
        status = session_status(row.get("state") or row.get("status"), trace)
        if row.get("waitingFor") and status not in ("failed", "done"):
            status = "waiting"
        waiting_for = row.get("waitingFor")
        if status == "waiting" and not trace["question"]:
            if isinstance(waiting_for, dict):
                waiting_for = waiting_for.get("prompt") or waiting_for.get("question") or waiting_for.get("text")
            trace["question"] = ("Solicitud de Claude Code", clean(waiting_for, 600)
                                 or "Abrí la sesión para ver qué decisión o permiso está esperando.")
        activity = clean(row.get("summary"), 180) or trace["activity"] if status == "working" else ""
        pid = row.get("pid")
        tty = terminal_pids.get(pid, "")
        terminal = (pid, tty) if tty and tty in ttys else None
        lead_pane = managed.get("leader", "")
        members, team_name = teams.get(sid, ([], ""))
        team_tasks = team_work(team_name) if team_name else {}
        card = {
            "id": sid, "name": trace["title"] or alias or "Sesión de Claude Code", "alias": alias,
            "role": "lead" if leader else "team-lead" if sid in teams else "session", "parent": "", "status": status,
            "runtime": runtime_for(path, row),
            "activity": activity or trace["task"],
            "workingSince": (trace["work_started_at"] or timestamp(row.get("statusUpdatedAt")) or timestamp(row.get("startedAt"))) if status == "working" else 0,
            "recent": trace["recent"], "latestReply": trace["reply"],
            "execution": trace["execution"],
            "teamTasks": team_tasks.get("team-lead", []),
            "chat": trace["chat"] if sid == chat_target else None,
            "chatBefore": trace["chatBefore"],
            "where": str(Path(cwd).resolve().relative_to(ROOT)) if Path(cwd).resolve() != ROOT else ROOT.name,
            "question": trace["question"], "command": action_for(path, pane=lead_pane, job=row.get("job"), terminal=terminal),
            "updated": modified(path),
            "location": "Sesión en segundo plano" if row.get("job") else "Sesión de terminal",
            "pane": lead_pane,
            "terminal": terminal,
            "nativeWaiting": row.get("status") == "waiting" or row.get("state") == "blocked",
            "officeLeader": office_leader,
            "cwd": cwd, "job": row.get("job"),
            "queued": trace["queued"], "path": path,
            "silentFor": silent_for(status, path, trace),
        }
        agents.append(card)
        first_child = len(agents)
        member_names = set()
        directory = path.with_suffix("") / "subagents"
        for member in members:
            name = clean(member.get("name"), 100)
            if not name or name == "team-lead":
                continue
            member_names.add(name)
            pane = member.get("tmuxPaneId")
            session_id = member.get("sessionId")
            member_path = transcript(cwd, session_id) if session_id and ID.fullmatch(session_id) else None
            if not member_path or not member_path.exists():
                if isinstance(pane, str) and re.fullmatch(r"%\d+", pane):
                    member_path = teammate_trace(path.parent, sid, name)
                else:
                    member_path = matching_subagent(directory, member)
            member_id = f"{sid}:{name}"
            paths[member_id] = member_path
            sub = inspect_trace(member_path, member_id == chat_target, chat_before) if member_path else inspect_trace(directory / "missing")
            sub_status = session_status("working" if member.get("isActive") else "idle", sub)
            # A teammate whose tmux pane is gone stays "active" in the team file forever.
            stale = bool(member.get("isActive") and member.get("backendType") == "tmux" and panes_alive is not None
                         and isinstance(pane, str) and pane not in panes_alive)
            dismiss_key = f"{member_id}:{member.get('joinedAt')}"
            if stale and dismiss_key in hidden:
                continue
            if stale:
                sub_status = "stale"
            metadata = read_json(member_path.with_suffix(".meta.json")) if member_path else {}
            member_pane = pane if pane in managed.get("panes", set()) else ""
            agents.append({
                "id": member_id, "name": name, "alias": name, "role": "member", "parent": sid,
                "status": sub_status,
                "runtime": runtime_for(member_path, {**member, **metadata}),
                "workingSince": (sub["work_started_at"] or timestamp(member.get("joinedAt"))) if sub_status == "working" else 0,
                "activity": sub["activity"] or clean(member.get("prompt")), "where": "Agent Team",
                "recent": sub["recent"], "latestReply": sub["reply"],
                "execution": sub["execution"],
                "teamTasks": team_tasks.get(name, []),
                "chat": sub["chat"] if member_id == chat_target else None,
                "chatBefore": sub["chatBefore"],
                "question": sub["question"], "command": action_for(member_path, pane=member_pane),
                "updated": modified(member_path) if member_path else 0,
                "location": "Panel del integrante",
                "pane": member_pane if not stale else "",
                "queued": sub["queued"], "path": member_path,
                "silentFor": silent_for(sub_status, member_path, sub),
                "dismissKey": dismiss_key if stale else "",
                "terminal": (*terminal, name) if terminal and member.get("backendType") == "in-process" else None,
            })
        for subpath in directory.glob("agent-*.jsonl"):
            when = modified(subpath)
            meta = read_json(subpath.with_suffix(".meta.json"))
            if meta.get("name") in member_names or meta.get("finished") or time.time() - when > 180:
                continue
            sub_id = f"{sid}:{subpath.stem}"
            sub = inspect_trace(subpath, sub_id == chat_target, chat_before)
            if sub["finished"] and not sub["question"]:
                continue
            paths[sub_id] = subpath
            name = clean(meta.get("description") or meta.get("name"), 100) or "Subagente"
            agents.append({
                "id": sub_id, "name": name, "alias": clean(meta.get("name"), 100),
                "role": "helper", "parent": sid, "status": session_status("working", sub),
                "runtime": runtime_for(subpath, meta),
                "workingSince": sub["work_started_at"] if not sub["question"] else 0,
                "activity": sub["activity"] or clean(meta.get("description")), "where": "Subagente",
                "recent": sub["recent"], "latestReply": sub["reply"],
                "execution": sub["execution"],
                "chat": sub["chat"] if sub_id == chat_target else None,
                "chatBefore": sub["chatBefore"],
                "question": sub["question"], "command": action_for(subpath), "updated": when, "location": "Panel del agente",
            })
        if status == "working" and done_since_busy(row, trace):
            others = (" · el equipo sigue trabajando" if any(c["status"] == "working" for c in agents[first_child:])
                      else " · queda una tarea en segundo plano" if trace["background_work"] else "")
            card.update(status="idle", activity="Turno terminado" + others, workingSince=0, silentFor=0)
    agent_by_id = {a["id"]: a for a in agents}
    for agent in agents:
        parent = agent_by_id.get(agent["parent"])
        if parent:
            agent["parentName"] = parent["name"]
            agent["team"] = "coordinated" if parent["role"] == "lead" else "independent"
    for agent in agents:
        question = agent["question"]
        if (agent.get("pane") or agent.get("terminal")) and question and question[0] in (
                "Decisión", "Consulta directa", "Para confirmar"):
            agent["replyKey"] = hashlib.sha256(json.dumps(question).encode()).hexdigest()
    leaders = [a for a in agents if a["role"] == "lead" and (a.get("terminal") or a.get("pane"))]
    primary = (next((a for a in leaders if managed_sessions.get(a["id"], {}).get("primary")), None)
               or next(iter(leaders), None))
    agents.extend(closed_sessions(sessions, chat_target, chat_before))
    if chat_target in agent_by_id or any(agent["id"] == chat_target for agent in agents):
        add_delegations(agents, leaders, paths, sessions, chat_target)
    return {"agents": agents, "updated": time.time(), "officeStarted": bool(managed_sessions),
            "primaryLeader": primary["id"] if primary else None,
            "canStartOffice": bool(shutil.which("tmux") and shutil.which("claude"))}


def silent_for(status, path, trace):
    """Seconds without any transcript write while the card says it is working (0 when not suspicious)."""
    if status != "working" or not path or trace["background_work"]:
        return 0
    quiet = time.time() - modified(path)
    return int(quiet) if quiet > SILENT_AFTER else 0


def add_delegations(agents, leaders, paths, sessions, chat_target):
    selected = next(agent for agent in agents if agent["id"] == chat_target)
    selected["delegations"] = []
    jobs = {row["job"]: sid for sid, row in sessions.items() if row.get("job")}
    closed = {agent["id"]: agent["cwd"] for agent in agents if agent.get("status") == "closed"}
    for leader in leaders:
        sid = leader["id"]
        recent = delegation.records(sid)
        if not recent:
            continue
        cwd = sessions[sid]["cwd"]
        lead_path = paths[sid]
        subdir = lead_path.with_suffix("") / "subagents"
        subagents = {}
        for log in subdir.glob("agent-*.jsonl"):
            tool_id = read_json(log.with_suffix(".meta.json")).get("toolUseId")
            if tool_id:
                subagents[tool_id] = log
        cutoffs = {}
        next_launch = {}
        for row in recent:
            key, route, at = row["id"], row["route"], row["at"]
            name = row["target"]
            recipient = name.removeprefix("session:")
            worker_id = f"{sid}:{recipient}"
            if route == "independent":
                worker_id = row.get("sessionId") or jobs.get(row.get("jobId")) or key
                path = paths.get(worker_id) or transcript(closed.get(worker_id, cwd), worker_id)
            elif route == "agent" and key in subagents:
                path = subagents[key]
                worker_id = f"{sid}:{path.stem}"
            else:
                if recipient in paths:
                    worker_id = recipient
                path = paths.get(worker_id)
                if not path or route == "agent":
                    launch_after = at if route == "agent" else 0
                    path = teammate_trace(lead_path.parent, sid, recipient, launch_after, next_launch.get(recipient)) or path
                if route == "agent" and row["status"] != "fallida":
                    next_launch[recipient] = at
            until = cutoffs.get(path)
            if path and row["status"] != "fallida":
                cutoffs[path] = at
            if chat_target not in (sid, worker_id) and (not path or paths.get(chat_target) != path):
                continue
            observed = None
            marker = row.get("marker", "")
            if row["status"] == "enviada" and (route in ("agent", "independent") or marker):
                observed = runtime_for(path, since=at, until=until, confirmed=True, marker=marker)
            selected["delegations"].append({
                "id": key, "task": clean(row["task"], 160), "target": clean(name, 120),
                "model": row["model"], "effort": row["effort"], "reason": clean(row["reason"], 500),
                "status": row["status"], "observed": observed,
            })


def closed_sessions(live, chat_target, chat_before=None):
    for entry in (SESSION_STATE / "closed").glob("*.json"):
        sid = entry.stem
        record = read_json(entry)
        cwd = record.get("cwd")
        if sid in live or not dispatch.UUID.fullmatch(sid) or not inside(cwd):
            continue
        path = transcript(cwd, sid)
        trace = inspect_trace(path, True, chat_before) if sid == chat_target else None
        yield {
            "id": sid, "name": clean(record.get("name"), 120) or "Sesión de Claude Code", "role": "session",
            "status": "closed", "parent": "", "activity": "Historial disponible" if path.is_file() else "", "question": None,
            "runtime": runtime_for(path, record), "command": action_for(path, follow=False),
            "chat": trace["chat"] if trace is not None else None,
            "chatBefore": trace["chatBefore"] if trace is not None else None, "updated": modified(entry), "cwd": cwd,
        }


def dismiss(target):
    with dispatch.LOCK:
        agent = next((item for item in read_office()["agents"] if item["id"] == target), None)
        if not agent or not agent.get("dismissKey"):
            raise dispatch.DispatchError("Esa sesión no está colgada o ya no figura.")
        keys = sorted(dismissed() | {agent["dismissKey"]})[-500:]
        DISMISSED.parent.mkdir(parents=True, exist_ok=True)
        temp = DISMISSED.with_suffix(".tmp")
        temp.write_text(json.dumps({"keys": keys}), encoding="utf-8")
        temp.replace(DISMISSED)


def manage_session(target, action):
    if CODEX:
        if not any(agent["id"] == target and agent["canClose"] for agent in read_office()["agents"]):
            raise dispatch.DispatchError("Esta sesión no se puede cerrar desde la oficina.")
        return CODEX.close(target, action)
    if action == "dismiss":
        return dismiss(target)
    if not isinstance(target, str) or not dispatch.UUID.fullmatch(target) or action not in ("close", "force", "delete"):
        raise dispatch.DispatchError("Elegí una sesión y una acción válidas.")
    with dispatch.LOCK:
        agents = read_office()["agents"]
        agent = next((item for item in agents if item["id"] == target), None)
        if not agent:
            raise dispatch.DispatchError("Esa sesión ya no figura en la oficina.")
        entry = SESSION_STATE / "closed" / f"{target}.json"
        if action == "delete":
            if agent["status"] != "closed":
                raise dispatch.DispatchError("Cerrá la sesión antes de eliminarla.")
            path = transcript(agent["cwd"], target)
            if path.is_file():
                if path.is_symlink() or not path.resolve().is_relative_to((CLAUDE / "projects").resolve()):
                    raise dispatch.DispatchError("No pude verificar el archivo de esa conversación.")
                trash = SESSION_STATE / "recovery" / f"{target}-{time.time_ns()}"
                trash.mkdir(mode=0o700, parents=True)
                # Keep the source path for recovery and move only the selected conversation.
                (trash / "origin.txt").write_text(str(path), encoding="utf-8")
                shutil.move(str(path), str(trash / path.name))
            entry.unlink()
            return
        pane, terminal, job = agent.get("pane"), agent.get("terminal"), agent.get("job")
        if not (pane or terminal or job) or (action == "force" and not (pane or terminal)):
            raise dispatch.DispatchError("Esta sesión no tiene un cierre compatible desde la oficina.")
        # Closing the lead also ends its team.
        team_busy = any(item["parent"] == target and item["status"] == "working" for item in agents)
        if action == "close" and (pane or terminal) and (agent["status"] == "working" or team_busy):
            raise dispatch.DispatchError("La sesión está trabajando. Esperá a que termine o usá Forzar cierre.")
        entry.parent.mkdir(parents=True, exist_ok=True)
        pending = entry.with_suffix(".tmp")
        pending.write_text(json.dumps({"cwd": agent["cwd"], "name": agent["name"]}), encoding="utf-8")
        pending.replace(entry)
        if pane:
            if dispatch.office_sessions().get(target, {}).get("leader") != pane:
                raise dispatch.DispatchError("El panel de la sesión cambió.")
            if action == "force":
                dispatch.tmux("kill-pane", "-t", pane)
            else:
                screen = dispatch.tmux("capture-pane", "-p", "-t", pane).stdout
                if not dispatch.open_prompt(screen):
                    raise dispatch.DispatchError("Hay un borrador o un diálogo abierto en esa sesión.")
                dispatch.tmux("send-keys", "-t", pane, "/exit", "Enter")
        elif terminal:
            pid, tty = terminal
            if terminal_bridge.live_processes().get(pid) != tty:
                raise dispatch.DispatchError("La pestaña de la sesión cambió.")
            if action == "force":
                os.kill(pid, signal.SIGKILL)
            else:
                screen = terminal_bridge.apple("capture", tty)
                if not dispatch.open_prompt(screen) or terminal_bridge.current_agent(screen)[0]:
                    raise dispatch.DispatchError("Hay un borrador, un diálogo u otro agente abierto en Terminal.")
                terminal_bridge.send_checked(pid, tty, screen, "/exit")
        else:
            try:
                subprocess.run(["claude", "stop", job], capture_output=True, check=True, timeout=5)
            except subprocess.SubprocessError as error:
                raise dispatch.DispatchError("Claude Code no confirmó el cierre de la sesión en segundo plano.") from error


def tmux_guide():
    base = f"tmux -L {shlex.quote(dispatch.SOCKET)}"
    result = dispatch.tmux("list-sessions", "-F", "#{session_name}", check=False)
    if result.returncode and "no server running" not in result.stderr:
        raise dispatch.DispatchError("No pude leer las sesiones de tmux.")
    sessions = []
    for name in filter(None, result.stdout.splitlines()):
        target = shlex.quote("=" + name)
        # zsh expands an unquoted leading equals sign as a command path.
        if target.startswith("="):
            target = f"'{target}'"
        sessions.append({"name": name, "command": f"{base} attach -t {target}"})
    return {"list": f"{base} ls", "panes": f"{base} list-panes -a", "sessions": sessions}


def matching_subagent(directory, member):
    agent_id = member.get("agentId", "")
    suffix = agent_id.split("@", 1)[0]
    for path in directory.glob("agent-*.jsonl"):
        meta = read_json(path.with_suffix(".meta.json"))
        if meta.get("name") == member.get("name") or suffix == path.stem.removeprefix("agent-"):
            return path
    return None


def teammate_trace(directory, sid, name, since=0, before=None):
    paths = sorted(directory.glob("*.jsonl"), key=modified, reverse=True)[:24]
    for path in paths:
        if path.stem == sid or (since and modified(path) < since):
            continue
        try:
            with path.open("rb") as file:
                header = file.read(64_000).splitlines()
        except OSError:
            continue
        for line in header:
            if b'"teamName"' not in line or b'"agentName"' not in line:
                continue
            try:
                row = json.loads(line)
            except (ValueError, UnicodeError):
                continue
            at = timestamp(row.get("timestamp"))
            if (row.get("teamName") == f"session-{sid[:8]}" and row.get("agentName") == name
                    and (not since or at >= since - 2) and (before is None or not at or at < before)):
                return path
    return None


def read_todo():
    try:
        data = json.loads(TODO.read_text())
        return data["items"] if isinstance(data, dict) and isinstance(data.get("items"), list) else []
    except (OSError, ValueError, KeyError):
        return []


def todo_revision(items):
    if not items or any(not isinstance(item, dict) or item.get("status") != "answered" or not item.get("answer")
                        for item in items):
        return ""
    answers = [{key: item.get(key) for key in ("id", "answer", "answeredAt")}
               for item in sorted(items, key=lambda item: str(item.get("id")))]
    return hashlib.sha256(json.dumps(answers, ensure_ascii=False).encode()).hexdigest()


def todo_snapshot(items=None):
    items = read_todo() if items is None else items
    revision = todo_revision(items)
    receipts = read_json(TODO.with_name(".todo-notices.json")) if revision else {}
    statuses = {target: record["status"] for target, record in receipts.items()
                if isinstance(record, dict) and record.get("revision") == revision
                and record.get("status") in ("sending", "sent")}
    return {"items": items, "notice": {"revision": revision, "statuses": statuses}}


def write_todo_json(path, data):
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    temp.replace(path)


def save_todo(body):
    """Stores the owner's answer to one TO-DO item (or reopens it); the PM reads todo.json."""
    key, answer, reopen = body.get("id"), body.get("answer", ""), body.get("reopen") is True
    if not isinstance(key, str) or not isinstance(answer, str) or len(answer) > 2000:
        raise dispatch.DispatchError("La respuesta no es válida.")
    with TODO_LOCK:
        items = read_todo()
        item = next((i for i in items if i.get("id") == key), None)
        if not item:
            raise dispatch.DispatchError("Ese pendiente ya no existe.")
        if reopen:
            item.update(status="open", answer="", answeredAt=None)
        else:
            if not answer.strip():
                raise dispatch.DispatchError("Elegí una opción o escribí tu respuesta.")
            item.update(status="answered", answer=answer.strip(), answeredAt=datetime.now().isoformat(timespec="seconds"))
        write_todo_json(TODO, {"items": items})
        return todo_snapshot(items)


STATIC = {"/": ("index.html", "text/html; charset=utf-8"), "/office.css": ("office.css", "text/css; charset=utf-8"),
          "/favicon.png": ("favicon.png", "image/png"),
          "/office.js": ("office.js", "text/javascript; charset=utf-8"),
          "/office-map.js": ("office-map.js", "text/javascript; charset=utf-8"),
          "/vendor/markdown-it.min.js": ("vendor/markdown-it.min.js", "text/javascript; charset=utf-8")}


class Handler(BaseHTTPRequestHandler):
    def setup(self):
        super().setup()
        self.connection.settimeout(8)

    def valid_host(self):
        return self.headers.get("Host") in (f"127.0.0.1:{self.server.server_port}", f"localhost:{self.server.server_port}")

    def do_GET(self):
        if not self.valid_host():
            self.send_error(403)
            return
        url = urlsplit(self.path)
        if url.path == "/healthz":
            self.respond(200, (office_config.HEALTH + "\n").encode(), "text/plain; charset=utf-8")
            return
        if url.path == "/api/tmux":
            try:
                self.send_json(200, **tmux_guide())
            except dispatch.DispatchError as error:
                self.send_json(503, error=str(error))
            return
        if url.path == "/api/todo":
            self.send_json(200, **todo_snapshot())
            return
        if url.path == "/api/office":
            try:
                query = parse_qs(url.query)
                chat_target = query.get("chat", [None])[0]
                before = query.get("before", [""])[0]
                cursor = int(before) if re.fullmatch(r"[0-9]{1,18}", before) else None
                snapshot = read_office(chat_target, cursor)
                snapshot["engine"] = office_config.ENGINE
                for agent in snapshot["agents"]:
                    if agent.pop("codex", False):
                        agent.pop("cwd", None)
                        continue
                    pane, terminal = agent.pop("pane", ""), agent.pop("terminal", None)
                    agent["canSend"] = bool(pane or terminal)
                    agent["canApprove"] = bool((pane or terminal and len(terminal) == 2) and agent.get("nativeWaiting"))
                    if pane and agent["id"] == chat_target and not agent["canApprove"]:
                        try:
                            permissions.parse(dispatch.tmux("capture-pane", "-p", "-t", pane).stdout)
                            agent["canApprove"] = True
                        except dispatch.DispatchError:
                            pass
                    agent.pop("nativeWaiting", None)
                    agent.pop("path", None)
                    agent["canDismiss"] = bool(agent.pop("dismissKey", ""))
                    agent["channel"] = "Terminal activa" if terminal else "Equipo de la oficina" if pane else ""
                    job = agent.pop("job", None)
                    agent.pop("cwd", None)
                    if not agent["parent"]:
                        agent["canClose"] = bool(pane or terminal or job)
                        agent["canForceClose"] = bool(pane or terminal)
                snapshot["requestToken"] = self.server.request_token
                snapshot["readOnly"] = READONLY
                data = json.dumps(snapshot, ensure_ascii=False).encode()
            except (OSError, ValueError, TypeError, AttributeError, dispatch.DispatchError) as error:
                self.log_error("Could not read Claude activity: %s", type(error).__name__)
                self.send_error(503)
                return
            content_type = "application/json; charset=utf-8"
        elif self.path in STATIC:
            file, content_type = STATIC[self.path]
            data = (HERE / file).read_bytes()
        else:
            self.send_error(404)
            return
        self.respond(200, data, content_type)

    def respond(self, status, data, content_type):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'")
        self.end_headers()
        self.wfile.write(data)

    def send_json(self, status, **payload):
        self.respond(status, json.dumps(payload, ensure_ascii=False).encode(), "application/json; charset=utf-8")

    def do_POST(self):
        if (not self.valid_host() or self.headers.get("Origin") != f"http://{self.headers.get('Host')}"
                or not secrets.compare_digest(self.headers.get("X-Office-Token", ""), self.server.request_token)):
            self.send_json(403, error="Recargá la oficina antes de volver a enviar.")
            return
        if READONLY:
            self.send_json(409, error="Vista previa: los envíos están apagados en esta copia de la oficina.")
            return
        if self.path == "/api/attachment":
            self.upload_attachment()
            return
        if self.path not in ("/api/start", "/api/message", "/api/permission", "/api/session", "/api/todo", "/api/todo/notify"):
            self.send_error(404)
            return
        try:
            length = int(self.headers.get("Content-Length", ""))
            if not 0 < length <= 65536 or self.headers.get_content_type() != "application/json":
                raise ValueError
            body = json.loads(self.rfile.read(length))
            if not isinstance(body, dict):
                raise ValueError
        except (ValueError, UnicodeError, OSError):
            self.send_json(400, error="El envío no tiene un formato válido.")
            return
        try:
            if self.path == "/api/start":
                CODEX.start() if CODEX else dispatch.start(ROOT)
            elif self.path == "/api/permission":
                self.send_json(200, **self.permission(body))
                return
            elif self.path == "/api/todo":
                self.send_json(200, **save_todo(body))
                return
            elif self.path == "/api/todo/notify":
                self.send_json(200, **self.notify_todo(body))
                return
            elif self.path == "/api/session":
                manage_session(body.get("target"), body.get("action"))
            else:
                self.send_json(200, ok=True, **self.deliver(body))
                return
        except terminal_bridge.PromptText as error:
            self.send_json(409, error=str(error), suggestionKey=error.key)
            return
        except dispatch.DispatchError as error:
            self.send_json(409, error=str(error))
            return
        except OSError as error:
            self.log_error("No se pudo completar la operación de sesión: %s", type(error).__name__)
            self.send_json(409, error="No se pudo completar la operación sobre esa sesión.")
            return
        self.send_json(200, ok=True)

    def upload_attachment(self):
        name = self.headers.get("X-Office-File-Name", "")
        try:
            target = unquote(self.headers.get("X-Office-Target", ""), errors="strict")
            length = int(self.headers.get("Content-Length", ""))
            if not target or self.headers.get_content_type() != "application/octet-stream":
                raise ValueError
            self.connected_agent(target)
            key = attachments.store(ATTACHMENTS, target, name, length, self.rfile)
        except (ValueError, UnicodeError):
            self.send_json(400, error="El adjunto no tiene un formato de carga válido.")
            return
        except dispatch.DispatchError as error:
            self.send_json(409, error=str(error))
            return
        except OSError:
            self.send_json(409, error="No pude guardar el archivo completo en la Mac.")
            return
        self.send_json(201, id=key)

    def connected_agent(self, target):
        agent = next((item for item in read_office()["agents"] if item["id"] == target), None)
        if not agent or not (agent.get("pane") or agent.get("terminal") or agent.get("canSend")):
            raise dispatch.DispatchError("Esa sesión no está conectada a los envíos de la oficina.")
        return agent

    def permission(self, body):
        target, kind = body.get("target"), body.get("kind")
        if not isinstance(target, str) or kind not in ("inspect", "allow", "deny"):
            raise dispatch.DispatchError("Elegí una solicitud y una acción válidas.")
        if CODEX:
            if not any(agent["id"] == target and agent["canApprove"] for agent in read_office()["agents"]):
                raise dispatch.DispatchError("La sesión no tiene un permiso pendiente.")
            return CODEX.permission(target, kind, body.get("key"))
        return permissions.decide(self.connected_agent(target), kind, body.get("key"))

    def deliver(self, body):
        target, message, kind = (body.get(key) for key in ("target", "message", "kind"))
        if not all(isinstance(value, str) for value in (target, message, kind)) or kind not in ("task", "reply", "message"):
            raise dispatch.DispatchError("Elegí un destinatario y escribí el mensaje.")
        agent = self.connected_agent(target)
        if kind == "task" and agent["role"] != "lead":
            raise dispatch.DispatchError("Las tareas nuevas se envían al orquestador.")
        if kind == "reply" and (not agent.get("replyKey") or body.get("replyKey") != agent["replyKey"]):
            raise dispatch.DispatchError("La consulta cambió. Abrila de nuevo antes de responder.")
        # v2: a plain message no longer waits for an open question; dispatch closes the dialog first.
        message = attachments.message_with_files(ATTACHMENTS, target, message, body.get("attachments", []))
        if CODEX:
            self.send_to_agent(agent, message)
            return {"receipt": "received", "cleared": []}
        path = agent.get("path")
        start = size_of(path)
        cleared = self.send_to_agent(agent, message, body.get("suggestionKey")) or []
        return {"receipt": self.wait_receipt(agent, path, start, message, cleared), "cleared": cleared}

    def wait_receipt(self, agent, path, start, message, cleared):
        """Claude writes the message to its transcript as soon as it takes it (or queues it)."""
        deadline = time.time() + 4
        while True:
            state = find_receipt(path, start, message)
            if state:
                return state
            if time.time() > deadline:
                if "enter-retry" in cleared or not agent.get("pane") or not dispatch.retry_enter(agent["pane"], message):
                    return "unconfirmed"
                cleared.append("enter-retry")
                deadline = time.time() + 3
            time.sleep(.4)

    def send_to_agent(self, agent, message, suggestion_key=None):
        if CODEX:
            return CODEX.send(agent["id"], message)
        if agent.get("terminal"):
            terminal = agent["terminal"]
            terminal_bridge.send(*terminal[:2], message,
                                 name=terminal[2] if len(terminal) > 2 else "",
                                 suggestion_key=suggestion_key)
        else:
            return dispatch.send(agent["pane"], message)
        return []

    def notify_todo(self, body):
        target = body.get("target")
        if not isinstance(target, str) or not ID.fullmatch(target):
            raise dispatch.DispatchError("El PM no está conectado a la oficina.")
        with TODO_LOCK:
            board = todo_snapshot()
            revision = board["notice"]["revision"]
            if not revision:
                raise dispatch.DispatchError("Respondé todas las preguntas antes de avisarle al PM.")
            if body.get("revision") != revision:
                raise dispatch.DispatchError("El TO-DO cambió. Revisá las respuestas y volvé a avisar.")
            status = board["notice"]["statuses"].get(target)
            if status == "sent":
                return board
            if status == "sending":
                raise dispatch.DispatchError("Hay un aviso por confirmar. Revisá el chat del PM.")
            office = read_office()
            agent = next((item for item in office["agents"] if item["id"] == target), None)
            if office["primaryLeader"] != target or not agent or not (agent.get("terminal") or agent.get("pane") or agent.get("canSend")):
                raise dispatch.DispatchError("El PM se desconectó o cambió. Actualizá la oficina antes de avisar.")
            if todo_revision(read_todo()) != revision:
                raise dispatch.DispatchError("El TO-DO cambió. Revisá las respuestas y volvé a avisar.")
            path = TODO.with_name(".todo-notices.json")
            receipts = read_json(path)
            record = {"revision": revision, "status": "sending"}
            write_todo_json(path, {**receipts, target: record})
            try:
                self.send_to_agent(agent, TODO_NOTICE, body.get("suggestionKey"))
            except dispatch.DispatchError:
                write_todo_json(path, receipts)
                raise
            write_todo_json(path, {**receipts, target: {**record, "status": "sent"}})
            return todo_snapshot()

    def log_message(self, format, *args):
        if args and ("/api/office" in str(args[0]) or "/healthz" in str(args[0])) and str(args[1]) == "200":
            return
        super().log_message(format, *args)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Oficina virtual local de Claude Code")
    parser.add_argument("--port", type=int, default=office_config.PORT)
    parser.add_argument("--read-transcript", action="store_true")
    options = parser.parse_args()
    if options.read_transcript:
        for line in sys.stdin.buffer:
            if b'"api-request-blob"' in line[:128]:
                continue
            try:
                row = json.loads(line)
                role = row.get("type")
                if role not in ("user", "assistant") or row.get("isMeta"):
                    continue
                content = plain((row.get("message") or {}).get("content"))
                text = clean(human_prompt(row, content) if role == "user" else content, 16000)
                if text:
                    print(f"{'Vos' if role == 'user' else 'Claude'}\n{text}\n")
            except (ValueError, AttributeError, TypeError):
                continue
        sys.exit(0)
    with ThreadingHTTPServer(("127.0.0.1", options.port), Handler) as server:
        server.request_token = secrets.token_urlsafe(32)
        print(f"Oficina virtual · http://127.0.0.1:{server.server_port}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
