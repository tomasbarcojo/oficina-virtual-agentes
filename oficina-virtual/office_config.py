"""Project-scoped configuration shared by the launcher and its subprocesses."""

import hashlib
import json
import os
from pathlib import Path
import shlex

HERE = Path(__file__).resolve().parent
PROJECT = Path(os.environ.get("OFFICE_PROJECT", HERE.parent)).expanduser().resolve()
ENGINE = os.environ.get("OFFICE_ENGINE", "claude")
KEY = hashlib.sha256(f"{ENGINE}:{PROJECT}".encode()).hexdigest()[:12]
DATA = Path(os.environ.get("OFFICE_DATA", Path.home() / ".local/share/oficina-claude" / KEY)).expanduser().resolve()
PORT = int(os.environ.get("OFFICE_PORT", 48000 + int(KEY[:8], 16) % 10000))
SOCKET = os.environ.get("OFFICE_TMUX_SOCKET", f"oficina-{KEY}")
HEALTH = f"oficina-{KEY}"
TODO = Path(os.environ.get("OFFICE_TODO", DATA / "todo.json")).expanduser().resolve()
PROFILE = HERE / "pm.md"


def tmux_environment():
    values = {"OFFICE_PROJECT": PROJECT, "OFFICE_DATA": DATA, "OFFICE_TODO": TODO,
              "OFFICE_PORT": PORT, "OFFICE_ENGINE": ENGINE, "OFFICE_TMUX_SOCKET": SOCKET,
              "PATH": os.environ.get("PATH", os.defpath)}
    for key in ("CLAUDE_CONFIG_DIR", "CODEX_HOME"):
        if key in os.environ:
            values[key] = os.environ[key]
    return [piece for key, value in values.items() for piece in ("-e", f"{key}={value}")]


def pm_settings():
    command = shlex.join(["python3", str(HERE / "delegation.py")])
    hooks = {}
    for event, matcher in {
        "SessionStart": "startup|resume|clear|compact",
        "UserPromptSubmit": "",
        "PreToolUse": "Agent|Task|TaskCreate|TaskUpdate|SendMessage|Bash|Monitor|PowerShell|Workflow",
        "PostToolUse": "Agent|Task|TaskCreate|TaskUpdate|SendMessage",
        "PostToolUseFailure": "Agent|Task|TaskCreate|TaskUpdate|SendMessage",
    }.items():
        hook = {"type": "command", "command": command}
        if event == "PreToolUse":
            hook["onFailure"] = "block"
        group = {"hooks": [hook]}
        if matcher:
            group["matcher"] = matcher
        hooks[event] = [group]
    return json.dumps({"promptSuggestionEnabled": False, "remoteControlAtStartup": False,
                       "env": {"CLAUDE_CODE_EXPERIMENTAL_AGENT_TEAMS": "1"}, "hooks": hooks})
