"""Send human input to Claude terminals owned by this office."""
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
from threading import Lock
import time
import uuid

import office_config

SOCKET = office_config.SOCKET
SESSION = "orquestador"
PRIMARY_SESSION = "pm-principal"
OFFICE_BIN = Path(__file__).resolve().parent / "bin"
PANE = re.compile(r"%\d+\Z")
UUID = re.compile(r"[a-f0-9-]{36}\Z")
PROMPT = re.compile(r"^\s*❯(?:\s+Try [\"“].*|\s*)$")
SEPARATOR = re.compile(r"^\s*─{5,}")
LOCK = Lock()
OFFICE_INSTRUCTIONS = (
    "Este orquestador se abre desde la oficina virtual del proyecto. "
    "Aplicá las reglas de coordinación y delegación de esta oficina. "
    "Para decisiones de negocio, el líder muestra una consulta agrupada como texto en su conversación. "
    "Si un integrante necesita una decisión directa, escribe la consulta como texto bajo el encabezado "
    "DECISIÓN DIRECTA en su propio panel, avisa a team-lead y espera una respuesta del dueño en ese panel. "
    "Pasá esta instrucción a cada integrante y usá texto de conversación para esas consultas. "
    "Registrá la clasificación de cada delegación según el perfil, incluso después de compactar. "
    "Para sesiones independientes, usá el lanzador de delegaciones de la oficina "
    f"`{shlex.quote(str(OFFICE_BIN / 'delegar'))}`. Conservá Auto mode al crear integrantes de un Agent Team."
)


class DispatchError(Exception):
    pass


def tmux(*args, check=True, data=None):
    binary = shutil.which("tmux")
    if not binary:
        raise DispatchError("Esta instalación necesita tmux para enviar a Claude Code.")
    try:
        return subprocess.run([binary, "-L", SOCKET, *args], input=data, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, timeout=4, text=True, check=check)
    except (OSError, subprocess.SubprocessError) as error:
        raise DispatchError("No pude conectarme con la sesión de Claude Code de la oficina.") from error


def managed_session(name):
    env = tmux("show-environment", "-t", f"={name}", "OFFICE_SESSION_ID", check=False)
    sid = env.stdout.strip().removeprefix("OFFICE_SESSION_ID=")
    if env.returncode or not UUID.fullmatch(sid):
        return {}
    rows = tmux("list-panes", "-s", "-t", f"={name}", "-F",
                "#{pane_id}|#{pane_dead}|#{pane_current_command}|#{window_index}|#{pane_index}",
                check=False).stdout.splitlines()
    panes = set()
    leader = ""
    for row in rows:
        fields = row.split("|")
        if len(fields) != 5:
            continue
        pane, dead, command, window_index, pane_index = fields
        claude_process = command == "claude" or bool(re.fullmatch(r"\d+\.\d+\.\d+(?:[-.][\w.-]+)?", command))
        if PANE.fullmatch(pane) and dead == "0" and claude_process:
            panes.add(pane)
            if window_index == "0" and pane_index == "0":
                leader = pane
    return {"sid": sid, "leader": leader, "panes": panes, "primary": name == PRIMARY_SESSION}


def office_sessions():
    if not shutil.which("tmux"):
        return {}
    sessions = (managed_session(name) for name in (PRIMARY_SESSION, SESSION))
    return {session["sid"]: session for session in sessions if session}


def office_session():
    sessions = office_sessions()
    if not sessions:
        return {}
    preferred = next(iter(sessions.values()))
    return dict(preferred, panes=set().union(*(s["panes"] for s in sessions.values())))


def launch_pm(root, name, sid, args):
    claude = shutil.which("claude")
    if not claude:
        raise DispatchError("La oficina no encontró Claude Code en el PATH.")
    settings = office_config.pm_settings()
    instructions = OFFICE_INSTRUCTIONS + "\n\n" + office_config.PROFILE.read_text(encoding="utf-8")
    instructions += f"\nGuardá las consultas del TO-DO en {office_config.TODO} con este formato: " + (
        '{"items":[{"id":"identificador","title":"Pregunta","context":"Contexto",'
        '"status":"open","options":[{"label":"Opción","recommended":false}]}]}. '
        "Conservá las preguntas y respuestas existentes al agregar otras."
    )
    command = "exec " + shlex.join([
        claude, "--model", "claude-sonnet-5-5", "--effort", "medium",
        "--permission-mode", "auto", "--teammate-mode", "tmux", *args,
        "--settings", settings,
        "--append-system-prompt", instructions,
    ])
    tmux("new-session", "-d", "-s", name, "-c", str(root), "-x", "180", "-y", "48",
         *office_config.tmux_environment(),
         "-e", f"OFFICE_SESSION_ID={sid}", "-e", f"OFFICE_CLAUDE_BIN={claude}",
         "-e", f"PATH={OFFICE_BIN}{os.pathsep}{os.environ.get('PATH', os.defpath)}", command)


def resume_primary(root, sid):
    with LOCK:
        if not UUID.fullmatch(sid) or managed_session(PRIMARY_SESSION):
            raise DispatchError("La conversación no está lista para retomarse como PM.")
        launch_pm(root, PRIMARY_SESSION, sid, ["--resume", sid])


def start(root):
    with LOCK:
        if office_session():
            return
        sid = str(uuid.uuid4())
        launch_pm(root, SESSION, sid, ["--name", "Orquestador · Oficina", "--session-id", sid])


def prompt_box(screen):
    """Returns the text inside Claude's input box, or None when no input box is visible.

    A short teammate pane can cut the box's bottom border off the screen, so the last
    screen line also counts as the end of the box.
    """
    lines = screen.rstrip("\n").splitlines()
    for index in range(len(lines) - 1, max(0, len(lines) - 24), -1):
        if not lines[index].lstrip().startswith("❯") or not SEPARATOR.match(lines[index - 1]):
            continue
        end = index + 1
        while end < len(lines) and not SEPARATOR.match(lines[end]):
            end += 1
        if end - index > 12:
            continue
        first = lines[index].lstrip()[1:].strip()
        if re.fullmatch(r"Try [\"“].*", first):
            first = ""
        return "\n".join([first, *(line.strip() for line in lines[index + 1:end])]).strip()
    return None


def open_prompt(screen):
    return prompt_box(screen) == ""


def validate_message(message):
    if not message.strip() or len(message) > 12000:
        raise DispatchError("Escribí un mensaje de entre 1 y 12.000 caracteres.")
    if any(ord(c) < 32 and c not in "\n\t" or 127 <= ord(c) <= 159 for c in message):
        raise DispatchError("El mensaje contiene caracteres de control.")


def in_copy_mode(pane):
    return tmux("display-message", "-p", "-t", pane, "#{pane_in_mode}", check=False).stdout.strip() == "1"


def clear_pane(pane):
    """Leaves Claude's input box empty without approving anything.

    - tmux scroll mode is closed first (the owner may have scrolled while attached).
    - A draft is stashed with Ctrl+S: Claude keeps it and puts it back after the next send.
    - Esc is pressed only while no input box is visible (a question, a permission or a menu),
      never over the input box, because there it would interrupt Claude's current turn.
    - Enter, digits and y/n are never sent here, so a permission cannot be approved by accident.
    Returns a list of what was cleared, for the delivery receipt.
    """
    cleared = []
    if in_copy_mode(pane):
        tmux("send-keys", "-t", pane, "-X", "cancel", check=False)
        cleared.append("scroll")
        time.sleep(.2)
    for _ in range(3):
        screen = tmux("capture-pane", "-p", "-t", pane).stdout
        box = prompt_box(screen)
        if box == "":
            return cleared
        if box is None:
            cleared.append("permission" if re.search(r"Do you want to (?:proceed|allow)", screen) else "dialog")
            tmux("send-keys", "-t", pane, "Escape")
        else:
            cleared.append("draft")
            tmux("send-keys", "-t", pane, "C-s")
        time.sleep(.6)
    raise DispatchError("No pude dejar libre el campo de Claude en esa sesión. Abrila en tmux para revisarla.")


def send(pane, message):
    if not PANE.fullmatch(pane):
        raise DispatchError("La sesión de destino ya no está disponible.")
    validate_message(message)
    with LOCK:
        active = office_session()
        if pane not in active.get("panes", set()):
            raise DispatchError("La sesión de destino ya no está disponible.")
        cleared = clear_pane(pane)
        name = "oficina-" + uuid.uuid4().hex
        tmux("load-buffer", "-b", name, "-", data=message)
        try:
            tmux("paste-buffer", "-d", "-p", "-r", "-b", name, "-t", pane)
        finally:
            tmux("delete-buffer", "-b", name, check=False)
        # Claude receives the bracketed paste and Enter as separate events.
        time.sleep(0.3)
        if pane not in office_session().get("panes", set()):
            raise DispatchError("La sesión se cerró antes de recibir el mensaje.")
        tmux("send-keys", "-t", pane, "Enter")
        return cleared


def retry_enter(pane, message):
    """Presses Enter again only when our own text is still sitting in the input box."""
    with LOCK:
        box = " ".join((prompt_box(tmux("capture-pane", "-p", "-t", pane).stdout) or "").split())[:30]
        if box and (box.startswith("[Pasted text") or box in " ".join(message.split())):
            tmux("send-keys", "-t", pane, "Enter")
            return True
        return False
