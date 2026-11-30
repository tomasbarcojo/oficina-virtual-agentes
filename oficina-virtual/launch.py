"""Check dependencies and open the selected project's local dashboard."""

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
from urllib.error import URLError
from urllib.request import ProxyHandler, build_opener
import webbrowser

INSTALL = {
    "claude": "Instalá Claude Code con brew install --cask claude-code, o seguí https://code.claude.com/docs/en/setup",
    "codex": "Instalá Codex CLI con brew install --cask codex, o seguí https://developers.openai.com/codex/cli/",
    "tmux": "Instalá tmux con brew install tmux.",
}


def choose(script):
    try:
        return subprocess.check_output(["osascript", "-e", script], text=True).strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def dependencies(engine):
    missing = [name for name in ("tmux", engine) if not shutil.which(name)]
    if missing:
        raise SystemExit("\n".join(INSTALL[name] for name in missing))
    args = ["auth", "status", "--json"] if engine == "claude" else ["login", "status"]
    try:
        check = subprocess.run([engine, *args], text=True, capture_output=True, timeout=8)
        signed_in = check.returncode == 0 and (engine != "claude" or json.loads(check.stdout).get("loggedIn"))
        help_args = ["--help"] if engine == "claude" else ["app-server", "--help"]
        help_text = subprocess.check_output([engine, *help_args], stderr=subprocess.DEVNULL, text=True, timeout=8)
    except (OSError, ValueError, subprocess.SubprocessError):
        raise SystemExit(f"No pude verificar {engine}. Ejecutá {engine} --version y actualizalo.")
    flags = ("--bg", "--effort") if engine == "claude" else ("--listen",)
    if any(flag not in help_text for flag in flags):
        raise SystemExit(f"La versión instalada de {engine} requiere una actualización.")
    if not signed_in:
        command = "claude auth login" if engine == "claude" else "codex login"
        raise SystemExit(f"Iniciá sesión con {command} y volvé a abrir la oficina.")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("project", nargs="?", default=os.environ.get("OFFICE_PROJECT"))
    parser.add_argument("--engine", choices=("claude", "codex"), default=os.environ.get("OFFICE_ENGINE"))
    parser.add_argument("--no-open", action="store_true")
    args = parser.parse_args()
    engine = args.engine
    if not engine:
        engine = choose('choose from list {"claude", "codex"} with prompt "Elegí el motor de la oficina"')
    if engine not in INSTALL or engine == "tmux":
        raise SystemExit("Elegí Claude Code o Codex, o indicá --engine claude|codex.")
    dependencies(engine)
    project = args.project or choose('POSIX path of (choose folder with prompt "Elegí la carpeta del proyecto")')
    if not project or not Path(project).expanduser().is_dir():
        raise SystemExit("Seleccioná una carpeta existente o pasala como argumento.")
    os.environ.update(OFFICE_PROJECT=str(Path(project).expanduser().resolve()), OFFICE_ENGINE=engine)
    import office_config as config
    config.DATA.mkdir(parents=True, mode=0o700, exist_ok=True)
    config.TODO.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    try:
        with config.TODO.open("x", encoding="utf-8") as file:
            file.write('{"items": []}\n')
    except FileExistsError:
        pass
    tmux = ["tmux", "-L", config.SOCKET]
    url = f"http://127.0.0.1:{config.PORT}/"
    if subprocess.run([*tmux, "has-session", "-t", "=web"], capture_output=True).returncode:
        subprocess.run([*tmux, "new-session", "-d", "-s", "web", "-c", str(config.HERE), *config.tmux_environment(),
                        sys.executable, "-B", str(config.HERE / "server.py")], check=True)
    opener = build_opener(ProxyHandler({}))
    for _ in range(25):
        try:
            with opener.open(url + "healthz", timeout=.4) as response:
                if response.read().decode().strip() == config.HEALTH:
                    print(f"Oficina virtual ({engine}) · {url}")
                    if not args.no_open:
                        webbrowser.open(url)
                    return
                raise SystemExit("El puerto está ocupado por otra oficina. Indicá otro con OFFICE_PORT.")
        except (URLError, TimeoutError):
            time.sleep(.2)
    raise SystemExit(f"La oficina no respondió. Revisá tmux -L {config.SOCKET} attach -t '=web'.")


if __name__ == "__main__":
    main()
