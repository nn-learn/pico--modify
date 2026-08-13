"""运行工件落盘。

session.json 负责保存“可恢复的会话状态”；RunStore 负责保存“单次运行的审计工件”，
例如 task_state、trace 和 report。两者分开后，恢复现场和复盘证据不会混在一起。
"""

import json
import tempfile
from pathlib import Path

RUN_ARTIFACT_SCHEMA_VERSION = "pico-run-v1"


def _stamp_schema_version(payload):
    stamped = dict(payload)
    stamped.setdefault("schema_version", RUN_ARTIFACT_SCHEMA_VERSION)
    return stamped


def _run_id(value):
    if hasattr(value, "run_id"):
        return value.run_id
    return str(value)


class RunStore:
    def __init__(self, root):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)

    def run_dir(self, run_id):
        return self.root / _run_id(run_id)

    def task_state_path(self, run_id):
        return self.run_dir(run_id) / "task_state.json"

    def trace_path(self, run_id):
        return self.run_dir(run_id) / "trace.jsonl"

    def report_path(self, run_id):
        return self.run_dir(run_id) / "report.json"

    def report_html_path(self, run_id):
        return self.run_dir(run_id) / "report.html"

    def run_context_path(self, run_id):
        return self.run_dir(run_id) / "run_context.json"

    def baseline_path(self, run_id):
        return self.run_dir(run_id) / "baseline.json"

    def changeset_path(self, run_id):
        return self.run_dir(run_id) / "changeset.json"

    def patch_path(self, run_id):
        return self.run_dir(run_id) / "patch.diff"

    def verification_path(self, run_id):
        return self.run_dir(run_id) / "verification.json"

    def apply_plan_path(self, run_id):
        return self.run_dir(run_id) / "apply_plan.json"

    def apply_journal_path(self, run_id):
        return self.run_dir(run_id) / "apply_journal.jsonl"

    def apply_result_path(self, run_id):
        return self.run_dir(run_id) / "apply_result.json"

    def start_run(self, task_state):
        # 每次 ask() 都会生成一个 run 目录。
        # 这样一次用户请求对应一组独立工件，后续排查更容易。
        run_dir = self.run_dir(task_state)
        run_dir.mkdir(parents=True, exist_ok=True)
        self.write_task_state(task_state)
        return run_dir

    def write_task_state(self, task_state):
        path = self.task_state_path(task_state)
        path.parent.mkdir(parents=True, exist_ok=True)
        self._write_json_atomic(path, _stamp_schema_version(task_state.to_dict()))
        return path

    def append_trace(self, task_state, event):
        path = self.trace_path(task_state)
        path.parent.mkdir(parents=True, exist_ok=True)
        # trace 采用 jsonl 追加写入，原因是 agent 运行过程是流式事件序列，
        # 逐条落盘比“最后一次性写整份 trace”更稳，也更适合调试。
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(_stamp_schema_version(event), sort_keys=True, ensure_ascii=True))
            handle.write("\n")
        return path

    def write_report(self, task_state, report):
        path = self.report_path(task_state)
        path.parent.mkdir(parents=True, exist_ok=True)
        self._write_json_atomic(path, _stamp_schema_version(report))
        return path

    def write_apply_plan(self, run_id, plan):
        path = self.apply_plan_path(run_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        self._write_json_atomic(path, plan)
        return path

    def write_verification(self, run_id, contract, result):
        path = self.verification_path(run_id)
        attempts = []
        if path.is_file():
            existing = json.loads(path.read_text(encoding="utf-8"))
            attempts = list(existing.get("attempts", ()))
        attempts.append(result.to_dict())
        payload = {
            "run_id": _run_id(run_id),
            "contract": contract.to_dict(),
            "status": result.status,
            "latest": result.to_dict(),
            "attempts": attempts,
        }
        self._write_json_atomic(path, _stamp_schema_version(payload))
        return path

    def write_verification_contract(self, run_id, contract):
        path = self.verification_path(run_id)
        payload = {
            "run_id": _run_id(run_id),
            "contract": contract.to_dict(),
            "status": "not_run",
            "latest": None,
            "attempts": [],
        }
        self._write_json_atomic(path, _stamp_schema_version(payload))
        return path

    def load_verification(self, run_id):
        path = self.verification_path(run_id)
        if not path.is_file():
            return None
        return json.loads(path.read_text(encoding="utf-8"))

    def write_apply_result(self, run_id, result):
        path = self.apply_result_path(run_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        self._write_json_atomic(path, result)
        return path

    def load_task_state(self, task_id):
        return json.loads(self.task_state_path(task_id).read_text(encoding="utf-8"))

    def load_report(self, task_id):
        return json.loads(self.report_path(task_id).read_text(encoding="utf-8"))

    def load_trace(self, run_id):
        path = self.trace_path(run_id)
        if not path.exists():
            return []
        events = [
            json.loads(line)
            for line in path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        return sorted(events, key=lambda event: int(event["sequence"]))

    def _write_json_atomic(self, path, payload):
        # 原子写：先写临时文件，再 replace。
        # 这样即使中途异常，也不容易留下半截 JSON。
        with tempfile.NamedTemporaryFile(
            "w",
            encoding="utf-8",
            delete=False,
            dir=str(path.parent),
            prefix=path.name + ".",
            suffix=".tmp",
        ) as handle:
            json.dump(payload, handle, indent=2, sort_keys=True)
            handle.write("\n")
            temp_name = handle.name
        Path(temp_name).replace(path)
