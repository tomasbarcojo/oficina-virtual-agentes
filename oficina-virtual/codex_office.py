"""Codex App Server adapter. Its transport stays inside this process."""

import itertools
import json
from queue import Empty, Queue
import shlex
import shutil
import subprocess
from threading import Lock, Thread

import office_config as config
from dispatch import DispatchError


class CodexOffice:
    def __init__(self):
        self.process = None
        self.start_lock = Lock()
        self.write_lock = Lock()
        self.sequence = itertools.count(1)
        self.responses = {}
        self.approvals = {}
        self.active_turns = {}
        self.loaded = set()
        self.started_thread = None
        self.operation_lock = Lock()

    def write(self, packet):
        with self.write_lock:
            try:
                self.process.stdin.write(json.dumps(packet, ensure_ascii=False) + "\n")
                self.process.stdin.flush()
            except (OSError, ValueError, AttributeError) as error:
                raise DispatchError("Se interrumpió la conexión local con Codex.") from error

    def listen(self, process):
        for line in process.stdout:
            try:
                event = json.loads(line)
            except ValueError:
                continue
            request_id = event.get("id")
            method = event.get("method")
            params = event.get("params") or {}
            if method and request_id is not None:
                if method in ("item/commandExecution/requestApproval", "item/fileChange/requestApproval"):
                    self.approvals[request_id] = params
                else:
                    self.write({"id": request_id, "error": {"code": -32601, "message": "Solicitud no disponible en la oficina."}})
            elif request_id is not None:
                response = self.responses.get(request_id)
                if response:
                    response.put(event)
            elif method == "turn/started":
                self.active_turns[params["threadId"]] = params["turn"]["id"]
            elif method == "turn/completed":
                self.active_turns.pop(params.get("threadId"), None)
            elif method == "serverRequest/resolved":
                self.approvals.pop(params.get("requestId"), None)

    def request(self, method, params, timeout=7):
        request_id = next(self.sequence)
        response = Queue()
        self.responses[request_id] = response
        try:
            self.write({"id": request_id, "method": method, "params": params})
            result = response.get(timeout=timeout)
        except Empty as error:
            raise DispatchError("Codex no confirmó la operación a tiempo.") from error
        finally:
            self.responses.pop(request_id, None)
        if "error" in result:
            raise DispatchError(result["error"].get("message", "Codex rechazó la operación."))
        return result["result"]

    def connect(self):
        with self.start_lock:
            if self.process and self.process.poll() is None:
                return
            binary = shutil.which("codex")
            if not binary:
                raise DispatchError("La oficina no encontró Codex CLI.")
            self.loaded.clear()
            self.active_turns.clear()
            self.approvals.clear()
            self.process = subprocess.Popen(
                [binary, "app-server", "--listen", "stdio://"], cwd=config.PROJECT,
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                encoding="utf-8", bufsize=1,
            )
            Thread(target=self.listen, args=(self.process,), daemon=True).start()
            try:
                self.request("initialize", {"clientInfo": {"name": "oficina_virtual", "version": "1.0"}})
                self.write({"method": "initialized"})
            except DispatchError:
                self.process.terminate()
                raise

    @property
    def pm(self):
        try:
            return (config.DATA / "pm-thread").read_text().strip()
        except OSError:
            return ""

    def start(self):
        with self.operation_lock:
            self.start_pm()

    def start_pm(self):
        self.connect()
        if self.pm:
            return
        instructions = (
            "Sos el PM de una oficina local de Codex. Coordiná tareas y usá subagentes nativos "
            "cuando la sesión los tenga disponibles. Agrupá decisiones para el usuario. "
            f"Registrá preguntas en {config.TODO} con el esquema "
            '{"items":[{"id":"id-unico","title":"Pregunta","context":"Contexto","status":"open",'
            '"options":[{"label":"Opción","recommended":false}]}]}. '
            "Conservá las respuestas existentes. Revisalas si el usuario avisa que ya respondió."
        )
        thread = self.request("thread/start", {"cwd": str(config.PROJECT), "sandbox": "workspace-write",
                                              "approvalPolicy": "on-request", "developerInstructions": instructions})["thread"]
        self.started_thread = thread
        (config.DATA / "pm-thread").write_text(thread["id"])
        self.loaded.add(thread["id"])

    def threads(self):
        self.connect()
        params = {"cwd": str(config.PROJECT), "limit": 100,
                  "sourceKinds": ["cli", "vscode", "exec", "appServer", "subAgent", "subAgentThreadSpawn"]}
        threads = self.request("thread/list", params)["data"]
        if self.pm and not any(thread["id"] == self.pm for thread in threads):
            if self.started_thread and self.started_thread["id"] == self.pm:
                threads.insert(0, self.started_thread)
            else:
                try:
                    threads.insert(0, self.read(self.pm))
                except DispatchError:
                    (config.DATA / "pm-thread").unlink(missing_ok=True)
        return threads

    def read(self, thread):
        return self.request("thread/read", {"threadId": thread, "includeTurns": True})["thread"]

    def send(self, thread, message):
        with self.operation_lock:
            self.send_message(thread, message)

    def send_message(self, thread, message):
        self.connect()
        if thread not in self.loaded:
            self.request("thread/resume", {"threadId": thread, "cwd": str(config.PROJECT),
                                           "sandbox": "workspace-write", "approvalPolicy": "on-request"})
            self.loaded.add(thread)
        turn = self.active_turns.get(thread)
        if turn:
            self.request("turn/steer", {"threadId": thread, "expectedTurnId": turn,
                                        "input": [{"type": "text", "text": message}]})
        else:
            self.request("turn/start", {"threadId": thread, "input": [{"type": "text", "text": message}],
                                        "sandboxPolicy": {"type": "workspaceWrite", "writableRoots": [str(config.DATA)]}})

    def pending(self, thread):
        return next(((key, item) for key, item in list(self.approvals.items()) if item.get("threadId") == thread), None)

    def permission(self, thread, action, key):
        pending = self.pending(thread)
        if not pending:
            raise DispatchError("Codex no registró un permiso compatible en esta sesión.")
        request_id, item = pending
        if action == "inspect":
            detail = [item.get(field) for field in ("reason", "command", "grantRoot")]
            return {"key": str(request_id), "prompt": "\n".join(str(value) for value in detail if value)
                    or "Codex solicita permiso de ejecución o edición para este paso."}
        if action not in ("allow", "deny") or key != str(request_id):
            raise DispatchError("La solicitud cambió. Volvé a abrirla antes de decidir.")
        self.write({"id": request_id, "result": {"decision": "accept" if action == "allow" else "decline"}})
        self.approvals.pop(request_id, None)
        return {}

    def close(self, thread, action):
        if action != "close" or thread in self.active_turns or self.pending(thread):
            raise DispatchError("Esperá a que termine el turno de Codex antes de cerrar la sesión.")
        self.request("thread/archive", {"threadId": thread})
        self.loaded.discard(thread)
        if self.pm == thread:
            (config.DATA / "pm-thread").unlink(missing_ok=True)
            self.started_thread = None


def cards(client, target, before, clean):
    threads = client.threads()
    known = {thread["id"] for thread in threads}
    agents = []
    for thread in threads:
        sid = thread["id"]
        parent = thread.get("parentThreadId")
        parent = parent if parent in known else ""
        approval = client.pending(sid)
        active = thread.get("status", {}).get("type") == "active" or sid in client.active_turns
        status = "waiting" if approval else "working" if active else "idle"
        messages, cursor = None, None
        if sid == target:
            messages = []
            try:
                turns = client.read(sid).get("turns", [])
            except DispatchError:
                turns = []
            for turn in turns:
                for item in turn.get("items", []):
                    kind = item.get("type")
                    if kind == "agentMessage":
                        text, role = item.get("text"), "assistant"
                    elif kind == "userMessage":
                        text = "\n".join(block.get("text", "") for block in item.get("content", []))
                        role = "user"
                    else:
                        continue
                    if text:
                        messages.append({"id": len(messages), "role": role, "text": clean(text, 16000)})
            end = min(len(messages), before) if before is not None else len(messages)
            cursor = end - 40 if end > 40 else None
            messages = messages[max(0, end - 40):end]
        name = clean(thread.get("name") or thread.get("agentNickname") or thread.get("preview"), 90)
        agents.append({
            "id": sid, "name": name or ("Orquestador · Codex" if sid == client.pm else "Sesión de Codex"),
            "role": "lead" if sid == client.pm else "helper" if parent else "session",
            "parent": parent, "status": status, "cwd": thread["cwd"], "codex": True,
            "runtime": {"source": "configured", "model": thread.get("model") or "",
                        "effort": thread.get("reasoningEffort") or ""},
            "question": ["Permiso de Codex", "Abrí la solicitud en la ficha de la sesión."] if approval else None,
            "canSend": not parent, "canApprove": bool(approval),
            "canClose": not parent and status == "idle", "canForceClose": False, "canDismiss": False,
            "chat": messages, "chatBefore": cursor,
            "command": shlex.join(["codex", "resume", "-C", thread["cwd"], sid]),
            "updated": thread.get("updatedAt", 0), "where": config.PROJECT.name, "location": "Codex App Server",
        })
    return {"agents": agents, "primaryLeader": client.pm if client.pm in known else None,
            "canStartOffice": not client.pm, "officeStarted": bool(client.pm)}
