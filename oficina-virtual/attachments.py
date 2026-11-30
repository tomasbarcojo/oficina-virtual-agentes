"""Store local attachments and resolve them for the intended office conversation."""
import hashlib
from pathlib import Path
import re
import shutil
from urllib.parse import unquote
from uuid import uuid4

from dispatch import DispatchError

MAX_SIZE = 100 * 1024 * 1024
MAX_FILES = 8
EXTENSIONS = {".pdf", ".doc", ".docx", ".odt", ".rtf", ".ppt", ".pptx",
              ".xls", ".xlsx", ".ods", ".csv", ".tsv", ".txt", ".md", ".json",
              ".png", ".jpeg", ".jpg", ".gif", ".webp", ".heic", ".bmp",
              ".mp4", ".mov", ".webm", ".m4v", ".mkv"}
FILE_ID = re.compile(r"[a-f0-9]{32}\Z")
TARGET_FOLDER = re.compile(r"[a-f0-9]{64}\Z")
MESSAGE_HEADER = "Archivos adjuntos disponibles localmente:\n"


def target_folder(root, target):
    return root / hashlib.sha256(target.encode()).hexdigest()


def store(root, target, encoded_name, size, source):
    if len(encoded_name) > 1200:
        raise DispatchError("El nombre del archivo es demasiado largo.")
    try:
        name = unquote(encoded_name, errors="strict")
    except UnicodeError as error:
        raise DispatchError("No pude leer el nombre del archivo.") from error
    name = Path(name.replace("\\", "/")).name
    extension = Path(name).suffix.lower()
    if extension not in EXTENSIONS:
        raise DispatchError("Ese formato de archivo no está disponible para adjuntar.")
    if not 1 <= size <= MAX_SIZE:
        raise DispatchError("El archivo debe tener contenido y pesar como máximo 100 MB.")
    stem = re.sub(r"[^\w .()\-]", "_", Path(name).stem)[:100].strip(" .") or "adjunto"
    folder = target_folder(root, target) / uuid4().hex
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    folder.parent.mkdir(mode=0o700, exist_ok=True)
    folder.mkdir(mode=0o700)
    try:
        with (folder / (stem + extension)).open("xb") as output:
            remaining = size
            while remaining:
                chunk = source.read(min(remaining, 256 * 1024))
                if not chunk:
                    raise DispatchError("La carga del archivo se interrumpió.")
                output.write(chunk)
                remaining -= len(chunk)
    except (OSError, DispatchError):
        shutil.rmtree(folder, ignore_errors=True)
        raise
    return folder.name


def message_with_files(root, target, message, ids):
    if not isinstance(ids, list) or len(ids) > MAX_FILES or not all(
            isinstance(key, str) and FILE_ID.fullmatch(key) for key in ids):
        raise DispatchError("Los adjuntos del mensaje no son válidos.")
    if not ids:
        return message
    scope = target_folder(root, target)
    paths = []
    for key in dict.fromkeys(ids):
        entries = list((scope / key).glob("*"))
        if len(entries) != 1 or not entries[0].is_file() or entries[0].is_symlink() or not entries[0].resolve().is_relative_to(scope.resolve()):
            raise DispatchError("No encontré un adjunto para esta sesión. Volvé a adjuntarlo.")
        paths.append(f"- `{entries[0]}`")
    files = MESSAGE_HEADER + "\n".join(paths)
    return f"{message}\n\n{files}" if message.strip() else files


def split_message(root, message):
    text, marker, footer = message.rpartition("\n\n" + MESSAGE_HEADER)
    if not marker:
        if not message.startswith(MESSAGE_HEADER):
            return message, []
        text, footer = "", message.removeprefix(MESSAGE_HEADER)
    names = []
    lines = footer.splitlines()
    if not 1 <= len(lines) <= MAX_FILES:
        return message, []
    for line in lines:
        match = re.fullmatch(r"- `([^`]+)`", line)
        if not match:
            return message, []
        path = Path(match[1])
        if not path.is_relative_to(root):
            return message, []
        parts = path.relative_to(root).parts
        if (len(parts) != 3 or not TARGET_FOLDER.fullmatch(parts[0]) or
                not FILE_ID.fullmatch(parts[1]) or path.suffix.lower() not in EXTENSIONS):
            return message, []
        names.append(path.name)
    return text, names
