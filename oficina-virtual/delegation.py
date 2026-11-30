"""Require and record the office PM's delegation decisions."""

import argparse
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import tempfile
import time
from uuid import uuid4

import office_config

STATE = office_config.DATA / "delegations"
PROFILE = office_config.PROFILE
ID = re.compile(r"[A-Za-z0-9_-]{1,128}\Z")
MODEL = re.compile(r"(?:haiku|sonnet|opus|fable|claude-[a-z0-9][a-z0-9.-]{0,90})\Z")
EFFORT = ("low", "medium", "high", "xhigh", "max")
HEADER = "CLASIFICACIÓN OFICINA "
FOLLOW_UP = "SEGUIMIENTO OFICINA "
CONTROL_MESSAGES = {"shutdown_request", "shutdown_response", "plan_approval_response"}
CLI_MANAGEMENT = frozenset({"agents", "logs", "attach", "stop", "kill", "--version", "--help"})
SHELL_WRAPPERS = frozenset({"command", "env", "exec", "nohup", "time"})
TMUX_LAUNCH = frozenset({"new-session", "new-window", "split-window", "respawn-pane", "respawn-window", "run-shell"})
BACKGROUND_JOB = re.compile(r"^\s*backgrounded\s*·\s*([A-Za-z0-9_-]{1,128})\s*·", re.M)


class ClassificationError(ValueError):
    pass


def safe_id(value):
    return isinstance(value, str) and ID.fullmatch(value)


def read(path):
    try:
        value = json.loads(path.read_text())
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def save(session, key, record):
    if not safe_id(session) or not safe_id(key):
        raise ClassificationError("Claude no informó un identificador válido para la delegación.")
    folder = STATE / session
    folder.mkdir(parents=True, mode=0o700, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=folder, delete=False) as file:
        temporary = Path(file.name)
        try:
            json.dump(record, file, ensure_ascii=False)
            file.flush()
            temporary.replace(folder / (key + ".json"))
        finally:
            temporary.unlink(missing_ok=True)


def records(session, limit=30):
    if not safe_id(session):
        return []
    entries = (read(path) for path in (STATE / session).glob("*.json"))
    return sorted((item for item in entries if item.get("id")),
                  key=lambda item: item.get("at", 0), reverse=True)[:limit]


def required_text(value, label, low, high):
    if not isinstance(value, str) or not low <= len(value.strip()) <= high or "\x00" in value:
        raise ClassificationError(f"Indicá {label} con entre {low} y {high} caracteres.")
    return value.strip()


def decision(task, model, effort, reason):
    if not isinstance(model, str) or not MODEL.fullmatch(model) or effort not in EFFORT:
        raise ClassificationError("Elegí un modelo y un effort explícitos: low, medium, high, xhigh o max.")
    return {
        "task": required_text(task, "la tarea", 3, 160),
        "model": model,
        "effort": effort,
        "reason": required_text(reason, "el motivo para ese encargo", 12, 500),
    }


def parse_decision(text):
    if not isinstance(text, str) or not text.startswith(HEADER):
        raise ClassificationError("La delegación requiere una primera línea con CLASIFICACIÓN OFICINA y su JSON.")
    line, _, body = text.partition("\n")
    try:
        data = json.loads(line[len(HEADER):])
        choice = decision(data["tarea"], data["modelo"], data["effort"], data["motivo"])
    except (KeyError, TypeError, json.JSONDecodeError) as error:
        raise ClassificationError("Completá el JSON con tarea, modelo, effort y motivo.") from error
    required_text(body, "el encargo para el agente", 1, 100_000)
    return choice


def shell_commands(command):
    lexer = shlex.shlex(command, posix=True, punctuation_chars="();&|\n")
    lexer.whitespace = " \t\r"
    lexer.whitespace_split = True
    tokens = []
    for word in lexer:
        if word and all(char in "();&|\n" for char in word):
            if tokens:
                yield tokens
                tokens = []
        else:
            tokens.append(word)
    if tokens:
        yield tokens


def unclassified_shell_launch(command, depth=0):
    if depth >= 4:
        return False
    for words in shell_commands(command):
        while words and (re.match(r"^[a-zA-Z_]\w*=", words[0]) or Path(words[0]).name in SHELL_WRAPPERS):
            words = words[1:]
        if not words:
            continue
        binary, args = Path(words[0]).name, words[1:]
        if binary == "claude" and (not args or args[0] not in CLI_MANAGEMENT):
            return True
        if binary in {"bash", "sh", "zsh", "fish", "ksh", "eval"}:
            for index, arg in enumerate(args):
                if binary == "eval" or (arg.startswith("-") and "c" in arg and index + 1 < len(args)):
                    script = " ".join(args) if binary == "eval" else args[index + 1]
                    if unclassified_shell_launch(script, depth + 1):
                        return True
                    break
        if binary == "tmux":
            if any(arg in {"send-keys", "send", "paste-buffer"} for arg in args):
                return True
            for index, arg in enumerate(args):
                if arg not in TMUX_LAUNCH:
                    continue
                for offset in range(index + 1, len(args)):
                    if Path(args[offset]).name == "claude" or "claude" in args[offset]:
                        if unclassified_shell_launch(shlex.join(args[offset:]), depth + 1):
                            return True
                        if unclassified_shell_launch(args[offset], depth + 1):
                            return True
    return False


def enforce_shell(command):
    try:
        launched = unclassified_shell_launch(command)
    except ValueError:
        launched = bool(re.search(r"(^|\s)claude(?:\s|$)", command))
    if launched:
        raise ClassificationError("Para abrir o asignar trabajo a otra sesión usá Agent, SendMessage o oficina-virtual/bin/delegar con clasificación.")


def record_call(session, key, choice, route, target="", task_id="", marker=""):
    record = {
        **choice, "id": key, "route": route, "target": target, "taskId": task_id,
        "at": time.time(), "status": "autorizada", "marker": marker,
    }
    save(session, key, record)
    return record


def before_tool(event):
    session, key = event["session_id"], event.get("tool_use_id")
    tool, data = event.get("tool_name"), event.get("tool_input") or {}
    if tool in ("Bash", "Monitor", "PowerShell"):
        enforce_shell(data.get("command") or "")
        return
    if tool == "Workflow":
        raise ClassificationError("Delegá cada entrega con Agent o con oficina-virtual/bin/delegar para registrar su clasificación.")
    if tool in ("Agent", "Task"):
        pick = parse_decision(data.get("prompt"))
        if data.get("model") != pick["model"] or data.get("effort") != pick["effort"]:
            raise ClassificationError("Los campos model y effort de Agent deben coincidir con la clasificación.")
        record_call(session, key, pick, "agent", data.get("name") or data.get("description") or "")
        return
    if tool in ("TaskCreate", "TaskUpdate") and data.get("owner"):
        description = data.get("description")
        pick = parse_decision(description)
        record_call(session, key, pick, "task", data["owner"], str(data.get("taskId") or ""),
                    description.split("\n", 1)[0])
        return
    if tool != "SendMessage" or data.get("type") in CONTROL_MESSAGES:
        return
    target = data.get("recipient") or data.get("to") or ""
    if not isinstance(target, str) or not target.strip():
        raise ClassificationError("Para delegar o coordinar con SendMessage indicá un destinatario concreto.")
    body = data.get("message") or data.get("content") or ""
    if isinstance(body, str) and body.startswith(FOLLOW_UP):
        first, _, message = body.partition("\n")
        previous = first[len(FOLLOW_UP):].strip()
        prior = read(STATE / session / (previous + ".json")) if safe_id(previous) else {}
        if prior.get("target") == target and prior.get("status") != "fallida" and message.strip():
            return
        raise ClassificationError("Un seguimiento requiere el ID de una delegación previa a ese mismo agente.")
    pick = parse_decision(body)
    record_call(session, key, pick, "message", target, marker=body.split("\n", 1)[0])


def after_tool(event):
    session, key = event["session_id"], event.get("tool_use_id")
    if not safe_id(key):
        return
    record = read(STATE / session / (key + ".json"))
    if not record:
        return
    name = event["hook_event_name"]
    record["status"] = "fallida" if name == "PostToolUseFailure" else "enviada"
    result = event.get("tool_response")
    if isinstance(result, dict):
        agent_id = result.get("agentId") or result.get("agent_id")
        if isinstance(agent_id, str):
            record["agentId"] = agent_id[:160]
        task = result.get("task")
        if isinstance(task, dict) and task.get("id"):
            record["taskId"] = str(task["id"])
    save(session, key, record)
    if record["status"] == "enviada":
        return f"Delegación registrada. ID para seguimiento al mismo destinatario: {key}"


def pm_session(event):
    session = event.get("session_id")
    if not safe_id(session) or event.get("agent_id"):
        return False
    managed = os.environ.get("OFFICE_SESSION_ID")
    return managed == session


def context():
    section = PROFILE.read_text(encoding="utf-8").split("## Clasificador de encargos", 1)[1]
    return "Regla del PM de la oficina, vigente incluso después de compactar.\n" + section.split("\n## ", 1)[0].strip()


def hook(event):
    if not pm_session(event):
        return
    name = event["hook_event_name"]
    if name == "SessionStart":
        feedback = context()
    elif name == "UserPromptSubmit":
        feedback = ("Al delegar, la oficina exige la clasificación de cada encargo antes de ejecutar Agent, SendMessage "
                    "o una asignación con owner. Usá CLASIFICACIÓN OFICINA y los campos tarea, modelo, effort y motivo "
                    "del perfil. Para abrir sesiones independientes, usá oficina-virtual/bin/delegar.")
    elif name == "PreToolUse":
        before_tool(event)
        return
    else:
        feedback = after_tool(event)
    if feedback:
        print(json.dumps({"hookSpecificOutput": {"hookEventName": name, "additionalContext": feedback}}, ensure_ascii=False))


def launch():
    cli = argparse.ArgumentParser(description="Delegar un encargo a una sesión independiente de la oficina.")
    for arg in ("name", "task", "model", "effort", "reason", "prompt"):
        cli.add_argument("--" + arg, required=True)
    args = cli.parse_args()
    session = os.environ.get("OFFICE_SESSION_ID")
    if not safe_id(session):
        raise ClassificationError("Ejecutá delegar desde el PM gestionado por la oficina.")
    if not safe_id(args.name):
        raise ClassificationError("Usá un nombre de sesión con letras, números, guiones o guiones bajos.")
    choice = decision(args.task, args.model, args.effort, args.reason)
    prompt = required_text(args.prompt, "el encargo para el agente", 1, 100_000)
    child = str(uuid4())
    record = record_call(session, child, choice, "independent", args.name)
    wrapper = str(office_config.HERE / "bin" / "claude")
    try:
        result = subprocess.run([
            wrapper, "--bg", "--name", args.name,
            "--model", choice["model"], "--effort", choice["effort"], "--", prompt,
        ], stdout=subprocess.PIPE, text=True)
    except OSError:
        save(session, child, {**record, "status": "fallida"})
        raise
    print(result.stdout, end="")
    record["status"] = "enviada" if result.returncode == 0 else "fallida"
    match = BACKGROUND_JOB.search(result.stdout)
    if match:
        record["jobId"] = match[1]
        try:
            jobs = subprocess.run([wrapper, "agents", "--json"], capture_output=True, text=True, timeout=4, check=True)
            for job in json.loads(jobs.stdout):
                if job.get("id") == match[1] and safe_id(job.get("sessionId")):
                    record["sessionId"] = job["sessionId"]
                    break
        except (OSError, subprocess.SubprocessError, ValueError, AttributeError, TypeError):
            pass
    save(session, child, record)
    if result.returncode == 0:
        print(f"Delegación registrada: {child}")
    return result.returncode


def main():
    try:
        if Path(sys.argv[0]).name == "delegar":
            return launch()
        hook(json.load(sys.stdin))
        return 0
    except (OSError, ValueError, KeyError, TypeError) as error:
        print(f"Oficina virtual: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
