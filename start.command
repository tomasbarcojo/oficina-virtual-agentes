#!/bin/sh
set -eu
here=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
PATH="/opt/homebrew/bin:/usr/local/bin:$HOME/.local/bin:$PATH"
export PATH
if ! command -v python3 >/dev/null || ! python3 -c 'import sys; sys.exit(sys.version_info < (3, 10))'; then
    printf '%s\n' 'Instalá Python 3.10 o posterior. Con Homebrew: brew install python' >&2
    exit 1
fi
exec python3 -B "$here/oficina-virtual/launch.py" "$@"
