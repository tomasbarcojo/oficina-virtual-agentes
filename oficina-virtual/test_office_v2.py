"""Self-checks for the v2 delivery fixes. Run: python3 test_office_v2.py"""
import json
import tempfile
from pathlib import Path
from unittest import mock

import dispatch
import server

SEP = "─" * 40
assert dispatch.prompt_box(f"text\n{SEP} Title ─\n❯ \n{SEP}\n  status") == ""
# Short teammate pane: the bottom border is cut off the screen.
assert dispatch.prompt_box(f"✳ Puzzling…\n\n{SEP} @position-build ─\n❯ ") == ""
assert dispatch.prompt_box(f"{SEP}\n❯ draft A1\n  draft A2\n{SEP}\n") == "draft A1\ndraft A2"
# A question dialog has no input box, even though it shows ❯ on an option.
assert dispatch.prompt_box(f"{SEP}\n ☐ Color\n¿Rojo o azul?\n❯ 1. Rojo\n  2. Azul\nEsc to cancel\n{SEP} T ─") is None

rows = [
    {"type": "user", "message": {"content": "hola"}, "timestamp": "2026-11-26T03:00:00Z"},
    {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "t1", "name": "Bash", "input": {}}],
                                      "stop_reason": "tool_use"}, "timestamp": "2026-11-26T03:00:01Z"},
    {"type": "queue-operation", "operation": "enqueue", "content": "llegó mientras trabajaba"},
    {"type": "queue-operation", "operation": "remove", "content": "llegó mientras trabajaba"},
    {"type": "attachment", "attachment": {"type": "queued_command", "prompt": "llegó mientras trabajaba",
                                          "origin": {"kind": "human"}}, "timestamp": "2026-11-26T03:00:02Z"},
    {"type": "queue-operation", "operation": "enqueue", "content": "todavía en cola"},
]
with tempfile.TemporaryDirectory() as folder:
    path = Path(folder) / "t.jsonl"
    path.write_text("\n".join(json.dumps(row) for row in rows) + "\n")
    trace = server.inspect_trace(path, include_chat=True)
    assert trace["queued"] == ["todavía en cola"], trace["queued"]
    chat = [(m["role"], m["text"], m.get("midTurn", False)) for m in trace["chat"]]
    assert ("user", "llegó mientras trabajaba", True) in chat, chat
    assert server.find_receipt(path, 0, "llegó  mientras\ntrabajaba") == "received"
    assert server.find_receipt(path, 0, "todavía en cola") == "queued"
    assert server.find_receipt(path, path.stat().st_size, "hola") == ""

# The lead answered and ended its turn while the CLI keeps the session "busy" for its team.
SID = "11111111-2222-3333-4444-555555555555"
lead_rows = [
    {"type": "user", "turnOrigin": "human", "message": {"content": "go"}, "timestamp": "2026-11-26T03:00:00Z"},
    {"type": "assistant", "message": {"content": [{"type": "text", "text": "Done."}], "stop_reason": "end_turn"},
     "timestamp": "2026-11-26T03:00:05Z"},
]
woken = {"type": "user", "turnOrigin": "task_notification", "promptSource": "system", "timestamp": "2026-11-26T03:00:09Z",
         "message": {"content": "<task-notification><task-id>a1</task-id><status>completed</status></task-notification>"}}
with tempfile.TemporaryDirectory() as folder:
    home, cwd = Path(folder), str(server.ROOT)
    (home / "sessions").mkdir()
    (home / "sessions" / "1.json").write_text(json.dumps({
        "sessionId": SID, "cwd": cwd, "pid": 1, "kind": "interactive", "status": "busy", "statusUpdatedAt": 1000}))
    (home / "teams" / "session-11111111").mkdir(parents=True)
    (home / "teams" / "session-11111111" / "config.json").write_text(json.dumps({
        "leadSessionId": SID, "members": [{"name": "mate", "isActive": True, "backendType": "in-process"}]}))
    server.CLAUDE = home
    log = server.transcript(cwd, SID)
    log.parent.mkdir(parents=True)
    with mock.patch.object(server, "cli_sessions", return_value=[]), \
            mock.patch.object(server, "alive", return_value=True), \
            mock.patch.object(server, "live_panes", return_value=None), \
            mock.patch.object(dispatch, "office_sessions", return_value={}), \
            mock.patch.object(server.terminal_bridge, "live_processes", return_value={}):
        def cards():
            log.write_text("\n".join(json.dumps(row) for row in lead_rows) + "\n")
            return {agent["id"]: agent for agent in server.read_office()["agents"]}

        found = cards()
        assert found[SID]["status"] == "idle", found[SID]["status"]
        assert found[SID]["workingSince"] == 0 and "equipo" in found[SID]["activity"], found[SID]["activity"]
        assert found[f"{SID}:mate"]["status"] == "working"
        lead_rows.append(woken)
        assert cards()[SID]["status"] == "working", "a background notice starts a new turn"
print("ok")
