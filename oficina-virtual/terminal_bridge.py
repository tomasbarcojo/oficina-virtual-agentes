"""Conservative input routing to a live Claude process in macOS Terminal."""
from hashlib import sha256
import os
from pathlib import Path
import re
import subprocess
import time

from dispatch import DispatchError, LOCK, SEPARATOR, open_prompt, validate_message

SCRIPT = Path(__file__).with_name("terminal.applescript")
TTY = re.compile(r"(?:tty[sp][a-zA-Z0-9]+)\Z")
CLAUDE = re.compile(r"(?:claude|\d+\.\d+\.\d+(?:[-.][\w.-]+)?)\Z")
AGENT_NAME = re.compile(r"[\w-]{1,80}\Z")


class PromptText(DispatchError):
    def __init__(self, key):
        super().__init__("Si el texto gris es una sugerencia de Claude, podés enviar desde acá. Si es un borrador tuyo, revisalo en Terminal.")
        self.key = key


def apple(*args):
    command = ["/usr/bin/osascript", str(SCRIPT), *args]
    try:
        return subprocess.run(command, capture_output=True, timeout=6, text=True, check=True).stdout
    except subprocess.CalledProcessError as error:
        if "(1001)" in error.stderr:
            raise DispatchError("El panel cambió antes del envío. Volvé a abrir la consulta.") from None
        raise DispatchError("Terminal no aceptó la conexión. Si macOS pide permiso de automatización, habilitalo y volvé a intentar.") from None
    except (OSError, subprocess.SubprocessError):
        raise DispatchError("Terminal no aceptó la conexión. Si macOS pide permiso de automatización, habilitalo y volvé a intentar.") from None


def terminal_ttys():
    try:
        return set(apple("list").splitlines())
    except DispatchError:
        return set()


def live_processes():
    try:
        result = subprocess.run(
            ["/bin/ps", "-ax", "-o", "pid=,uid=,tty=,state=,comm="],
            capture_output=True, timeout=3, text=True, check=True,
        )
    except (OSError, subprocess.SubprocessError):
        return {}
    candidates = {}
    for line in result.stdout.splitlines():
        fields = line.split(maxsplit=4)
        if len(fields) != 5:
            continue
        pid, uid, tty, state, command = fields
        if uid == str(os.getuid()) and TTY.fullmatch(tty) and "+" in state and CLAUDE.fullmatch(Path(command).name):
            candidates[int(pid)] = "/dev/" + tty
    return candidates


def send_checked(pid, tty, screen, text):
    if live_processes().get(pid) != tty:
        raise DispatchError("La sesión cambió antes del envío.")
    if apple("send", tty, screen.strip("\n"), text).strip() != "sent":
        raise DispatchError("No encontré la pestaña original de esa sesión.")


def current_agent(screen):
    header = re.compile(r"^\s*─{5,}\s+@([\w-]+)\s+─+\s*$")
    lines = screen.splitlines()
    for i in range(len(lines) - 1, max(0, len(lines) - 20), -1):
        match = header.fullmatch(lines[i - 1])
        if match and lines[i].lstrip().startswith("❯"):
            return match.group(1), lines[i], next((line for line in lines[i + 1:] if line.strip()), "")
    return "", "", ""


def viewing(screen, name):
    selected, line, next_line = current_agent(screen)
    prompt = re.compile(r"^\s*❯\s*(?:Message @" + re.escape(name) + r"(?:…|\.\.\.))?\s*$")
    return selected == name and bool(prompt.fullmatch(line) and SEPARATOR.match(next_line))


def open_agent(pid, tty, screen, name):
    if not AGENT_NAME.fullmatch(name):
        raise DispatchError("Este integrante no tiene un nombre de panel compatible.")
    if viewing(screen, name):
        return screen
    if not open_prompt(screen):
        raise DispatchError("El panel principal no está libre para abrir el integrante.")
    send_checked(pid, tty, screen, "/tasks")
    time.sleep(.35)
    screen = apple("capture", tty)
    detail = re.compile(r"^\s*@" + re.escape(name) + r"\s+\(", re.M)
    if not detail.search(screen):
        candidates = []
        selected = None
        for line in screen.splitlines():
            match = re.match(r"^\s*(❯\s*)?(?:[⏺◯●○]\s+)?@([\w-]+)(?:\s|$)", line)
            if match:
                if match.group(1):
                    selected = len(candidates)
                candidates.append(match.group(2))
        if selected is None or candidates.count(name) != 1 or "to" not in screen[-700:]:
            raise DispatchError("Claude no muestra un selector compatible para ese integrante.")
        offset = candidates.index(name) - selected
        keys = ("\x1b[B" if offset > 0 else "\x1b[A") * abs(offset)
        send_checked(pid, tty, screen, keys)
        time.sleep(.35)
        screen = apple("capture", tty)
    if not detail.search(screen) or "f to foreground" not in screen:
        raise DispatchError("No pude confirmar el panel del integrante solicitado.")
    send_checked(pid, tty, screen, "f")
    time.sleep(.35)
    screen = apple("capture", tty)
    if not viewing(screen, name):
        raise DispatchError("Claude no dejó el campo de respuesta abierto para ese integrante.")
    return screen


def send(pid, tty, message, name="", suggestion_key=None):
    validate_message(message)
    with LOCK:
        if live_processes().get(pid) != tty:
            raise DispatchError("Claude ya no está en primer plano en esa pestaña de Terminal.")
        screen = apple("capture", tty)
        if name:
            screen = open_agent(pid, tty, screen, name)
        elif current_agent(screen)[0]:
            raise DispatchError("La pestaña está mostrando el panel de otro agente.")
        else:
            lines = screen.splitlines()
            prompt = next((lines[i].strip() for i in range(len(lines) - 2, max(0, len(lines) - 10), -1)
                           if lines[i].lstrip().startswith("❯") and SEPARATOR.match(lines[i - 1])
                           and SEPARATOR.match(lines[i + 1])), "")
            if not prompt:
                raise DispatchError("La conversación tiene un diálogo abierto o no está mostrando el campo principal de Claude.")
            if prompt != "❯":
                key = sha256(f"{pid}\0{tty}\0{prompt}\0{message}".encode()).hexdigest()
                if key != suggestion_key:
                    raise PromptText(key)
        # Terminal adds Enter after the paste. Embedded line breaks stay inside it.
        send_checked(pid, tty, screen, f"\x1b[200~{message}\x1b[201~")
