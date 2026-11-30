"""Inspect and answer an explicit one-time permission in Claude's native UI."""
import hashlib
import re

from dispatch import DispatchError, LOCK, SEPARATOR, office_session, tmux
import terminal_bridge

QUESTION = re.compile(r"^\s*(?:Do you want to proceed\?|Do you want to allow .+\?)\s*$", re.I)
OPTION = re.compile(r"^\s*(?:❯\s*)?([1-9])\.\s+(.+?)\s*$")
HEADERS = ("bash command", "read file", "edit file", "write file", "tool use", "mcp tool")
ONCE = {"yes", "allow", "allow once", "yes, once"}
DENY = {"no", "deny", "don't allow"}


def parse(screen):
    lines = screen.splitlines()
    index = next((i for i in range(len(lines) - 1, -1, -1) if QUESTION.fullmatch(lines[i])), None)
    if index is None:
        raise DispatchError("Claude no está mostrando un permiso compatible en esta sesión.")
    start = next((i for i in range(index - 1, -1, -1) if SEPARATOR.match(lines[i])), None)
    if start is None:
        raise DispatchError("No se ve el permiso completo. Revisalo en Claude Code.")
    block = lines[start + 1:index]
    if not block or not block[0].strip().lower().startswith(HEADERS):
        raise DispatchError("Este diálogo requiere revisión en Claude Code.")
    options = {}
    for line in lines[index + 1:index + 8]:
        choice = OPTION.fullmatch(line)
        if choice:
            key, label = choice.groups()
            options[label.lower()] = key
    allow = next((n for label, n in options.items() if label in ONCE), None)
    deny = next((n for label, n in options.items() if label in DENY), None)
    if not allow or not deny or any("…" in line or "..." in line for line in block):
        raise DispatchError("No pude verificar las opciones o el detalle completo. Revisalo en Claude Code.")
    prompt = "\n".join(line.rstrip() for line in [*block, lines[index]]).strip()
    key = hashlib.sha256(f"{allow}:{deny}:{prompt}".encode()).hexdigest()
    return {"key": key, "prompt": prompt, "allow": allow, "deny": deny}


def capture(agent):
    terminal = agent.get("terminal")
    if terminal:
        if len(terminal) != 2 or not agent.get("nativeWaiting"):
            raise DispatchError("La sesión principal no registró un permiso pendiente.")
        pid, tty = terminal
        if terminal_bridge.live_processes().get(pid) != tty:
            raise DispatchError("Claude ya no está en primer plano en esa pestaña.")
        return terminal_bridge.apple("capture", tty)
    pane = agent.get("pane")
    if not pane or pane not in office_session().get("panes", set()):
        raise DispatchError("Esta sesión no está conectada a los permisos de la oficina.")
    return tmux("capture-pane", "-p", "-t", pane).stdout


def decide(agent, action, key):
    with LOCK:
        screen = capture(agent)
        permission = parse(screen)
        if action == "inspect":
            return {"key": permission["key"], "prompt": permission["prompt"]}
        if not key or key != permission["key"]:
            raise DispatchError("El permiso cambió. Volvé a abrirlo antes de decidir.")
        terminal = agent.get("terminal")
        if terminal:
            pid, tty = terminal
            if terminal_bridge.live_processes().get(pid) != tty:
                raise DispatchError("La sesión cambió antes de enviar la decisión.")
            if terminal_bridge.apple("send", tty, screen.strip("\n"), permission[action]).strip() != "sent":
                raise DispatchError("No encontré la pestaña de la solicitud.")
        else:
            if parse(capture(agent))["key"] != key:
                raise DispatchError("El permiso cambió antes de enviar la decisión.")
            tmux("send-keys", "-t", agent["pane"], permission[action])
        return {}
