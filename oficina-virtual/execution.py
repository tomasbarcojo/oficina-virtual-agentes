"""Read-only signals of work logged by Claude Code."""
import re

RUN_ID = re.compile(r"[a-zA-Z0-9_-]{1,128}\Z")
NOTICE = re.compile(r"<task-notification>(.*?)</task-notification>", re.I | re.S)
WAIT_REPORT = re.compile(
    r"\b(?:sigue[n]? corriendo|sigue[n]? ejecutándose|sigue[n]? en segundo plano|"
    r"esper(?:o|ando) (?:a que|el aviso|la señal|la confirmación|la respuesta|que termine|que finalice)|"
    r"quedo a la espera|cuando termine|cuando finalice|"
    r"still running|waiting for|once (?:it|they) (?:finishes|finish))\b", re.I,
)
FINISHED = {"completed": "done", "succeeded": "done", "failed": "failed",
            "stopped": "stopped", "killed": "stopped", "cancelled": "stopped", "canceled": "stopped"}


def field(text, name):
    match = re.search(fr"<{name}>\s*(.*?)\s*</{name}>", text, re.S | re.I)
    return match.group(1) if match else ""


class Execution:
    def __init__(self):
        self.active = {}
        self.jobs = {}
        self.tools = {}
        self.report = ""

    def started(self, identifier, label, tool, data, at):
        if not isinstance(identifier, str) or not identifier:
            return
        operation = {"label": label, "startedAt": at, "tool": tool}
        task_id = data.get("task_id") if tool in ("TaskStop", "TaskOutput") else None
        if task_id:
            operation["taskId"] = task_id
        self.tools[identifier] = operation
        self.active[identifier] = operation

    def result(self, identifier, value, is_error, at):
        self.active.pop(identifier, None)
        operation = self.tools.get(identifier, {})
        if not isinstance(value, dict) or is_error:
            return
        job_id = value.get("backgroundTaskId") or value.get("monitorId")
        if isinstance(job_id, str) and RUN_ID.fullmatch(job_id) and job_id not in self.jobs:
            self.jobs[job_id] = {
                "id": job_id, "state": "running",
                "label": operation.get("label", "Tarea en segundo plano"),
                "startedAt": operation.get("startedAt") or at,
            }
        task_id = operation.get("taskId")
        if not isinstance(task_id, str) or not RUN_ID.fullmatch(task_id):
            return
        state = "stopped" if operation.get("tool") == "TaskStop" else FINISHED.get(str(value.get("status", "")))
        if state:
            self.finish(task_id, state, {}, at)

    def finish(self, job_id, state, operation, at):
        if job_id not in self.jobs:
            self.jobs[job_id] = {
                "id": job_id, "label": operation.get("label", "Tarea en segundo plano"),
                "startedAt": operation.get("startedAt", 0),
            }
        self.jobs[job_id].update(state=state, endedAt=at)

    def notification(self, text, at):
        if not isinstance(text, str) or "<task-notification>" not in text.lower():
            return
        for notice in NOTICE.findall(text):
            job_id = field(notice, "task-id")
            state = FINISHED.get(field(notice, "status").lower())
            if state and RUN_ID.fullmatch(job_id):
                tool = self.tools.get(field(notice, "tool-use-id"), {})
                self.finish(job_id, state, tool, at)

    def snapshot(self):
        jobs = list(self.jobs.values())
        return {
            "foreground": [{"label": operation["label"], "startedAt": operation["startedAt"]}
                           for operation in list(self.active.values())[-4:]],
            "jobs": [job for job in jobs if job["state"] == "running"] + [job for job in jobs if job["state"] != "running"][-8:],
            "reportedWait": self.report,
        }
