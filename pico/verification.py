"""Verification contracts and persisted verifier results."""

import json
import os
import sys
from dataclasses import dataclass
from pathlib import Path

from .process_protocol import ProcessRequest


MAX_REPAIR_ROUNDS = 10


@dataclass(frozen=True)
class VerificationCommand:
    id: str
    request: ProcessRequest
    required: bool = True

    def __post_init__(self):
        if not str(self.id).strip():
            raise ValueError("verification command id must not be empty")
        if not isinstance(self.request, ProcessRequest):
            raise TypeError("request must be a ProcessRequest")
        if type(self.required) is not bool:
            raise ValueError("required must be a boolean")

    def to_dict(self):
        return {
            "id": self.id,
            "request": self.request.to_dict(),
            "required": self.required,
        }

    @classmethod
    def from_dict(cls, data):
        return cls(
            id=str(data["id"]),
            request=ProcessRequest.from_dict(data["request"]),
            required=data.get("required", True),
        )


@dataclass(frozen=True)
class VerificationContract:
    source: str
    expected_paths: tuple[str, ...] = ()
    forbidden_paths: tuple[str, ...] = ()
    commands: tuple[VerificationCommand, ...] = ()
    required_artifacts: tuple[str, ...] = ()
    max_repair_rounds: int = 2

    def __post_init__(self):
        if not str(self.source).strip():
            raise ValueError("source must not be empty")
        if type(self.max_repair_rounds) is not int or not (
            0 <= self.max_repair_rounds <= MAX_REPAIR_ROUNDS
        ):
            raise ValueError(
                f"max_repair_rounds must be in [0, {MAX_REPAIR_ROUNDS}]"
            )
        object.__setattr__(self, "expected_paths", tuple(map(str, self.expected_paths)))
        object.__setattr__(self, "forbidden_paths", tuple(map(str, self.forbidden_paths)))
        object.__setattr__(self, "commands", tuple(self.commands))
        object.__setattr__(
            self,
            "required_artifacts",
            tuple(map(str, self.required_artifacts)),
        )

    def to_dict(self):
        return {
            "source": self.source,
            "expected_paths": list(self.expected_paths),
            "forbidden_paths": list(self.forbidden_paths),
            "commands": [command.to_dict() for command in self.commands],
            "required_artifacts": list(self.required_artifacts),
            "max_repair_rounds": self.max_repair_rounds,
        }

    @classmethod
    def from_dict(cls, data):
        return cls(
            source=str(data["source"]),
            expected_paths=tuple(data.get("expected_paths", ())),
            forbidden_paths=tuple(data.get("forbidden_paths", ())),
            commands=tuple(
                VerificationCommand.from_dict(value)
                for value in data.get("commands", ())
            ),
            required_artifacts=tuple(data.get("required_artifacts", ())),
            max_repair_rounds=int(data.get("max_repair_rounds", 2)),
        )


@dataclass(frozen=True)
class VerificationCommandResult:
    command_id: str
    status: str
    required: bool
    request: ProcessRequest
    exit_code: int | None = None
    stdout: str = ""
    stderr: str = ""
    duration_ms: int = 0
    timed_out: bool = False
    error_code: str = ""

    def to_dict(self):
        return {
            "command_id": self.command_id,
            "status": self.status,
            "required": self.required,
            "request": self.request.to_dict(),
            "exit_code": self.exit_code,
            "stdout": self.stdout,
            "stderr": self.stderr,
            "duration_ms": self.duration_ms,
            "timed_out": self.timed_out,
            "error_code": self.error_code,
        }

    @classmethod
    def from_dict(cls, data):
        return cls(
            command_id=str(data["command_id"]),
            status=str(data["status"]),
            required=bool(data.get("required", True)),
            request=ProcessRequest.from_dict(data["request"]),
            exit_code=data.get("exit_code"),
            stdout=str(data.get("stdout", "")),
            stderr=str(data.get("stderr", "")),
            duration_ms=int(data.get("duration_ms", 0)),
            timed_out=bool(data.get("timed_out", False)),
            error_code=str(data.get("error_code", "")),
        )


@dataclass(frozen=True)
class VerificationResult:
    run_id: str
    status: str
    source: str
    repair_round: int
    command_results: tuple[VerificationCommandResult, ...] = ()
    violations: tuple[str, ...] = ()
    duration_ms: int = 0

    def __post_init__(self):
        if self.status not in {"passed", "failed", "error", "not_run"}:
            raise ValueError("invalid verification status")

    def to_dict(self):
        return {
            "run_id": self.run_id,
            "status": self.status,
            "source": self.source,
            "repair_round": self.repair_round,
            "command_results": [result.to_dict() for result in self.command_results],
            "violations": list(self.violations),
            "duration_ms": self.duration_ms,
        }

    @classmethod
    def from_dict(cls, data):
        return cls(
            run_id=str(data["run_id"]),
            status=str(data["status"]),
            source=str(data.get("source", "unknown")),
            repair_round=int(data.get("repair_round", 0)),
            command_results=tuple(
                VerificationCommandResult.from_dict(value)
                for value in data.get("command_results", ())
            ),
            violations=tuple(map(str, data.get("violations", ()))),
            duration_ms=int(data.get("duration_ms", 0)),
        )

    def failure_summary(self):
        lines = list(self.violations)
        for result in self.command_results:
            if result.status == "passed":
                continue
            detail = result.stderr.strip() or result.stdout.strip() or result.error_code
            lines.append(
                f"{result.command_id}: {result.status}"
                + (f" (exit {result.exit_code})" if result.exit_code is not None else "")
                + (f"\n{detail}" if detail else "")
            )
        return "\n\n".join(lines) or f"verification status: {self.status}"


def _verification_path(project_root, configured_path):
    root = Path(project_root).resolve(strict=True)
    path = Path(configured_path)
    path = path if path.is_absolute() else root / path
    resolved = path.resolve()
    if os.path.commonpath([str(root), str(resolved)]) != str(root):
        raise ValueError("verification file must stay inside the project")
    return resolved


def _command_from_project_config(data):
    if "request" in data:
        command = VerificationCommand.from_dict(data)
    else:
        command = VerificationCommand(
            id=str(data["id"]),
            request=ProcessRequest(
                argv=tuple(data["argv"]),
                cwd=data.get("cwd", "."),
                env=dict(data.get("env", {})),
                inherit_env=tuple(data.get("inherit_env", ())),
                timeout_seconds=data.get("timeout", data.get("timeout_seconds", 120)),
                network=data.get("network", False),
                stdin=data.get("stdin"),
            ),
            required=data.get("required", True),
        )
    if command.request.network:
        raise ValueError("verification commands must be offline")
    return command


def load_verification_contract(
    project_root,
    configured_path=".pico/verification.json",
    *,
    max_repair_rounds=2,
    environment_type="local",
):
    path = _verification_path(project_root, configured_path)
    if path.is_file():
        payload = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(payload, dict) or payload.get("version", 1) != 1:
            raise ValueError("verification config must be a version 1 object")
        commands = tuple(
            _command_from_project_config(value)
            for value in payload.get("commands", ())
        )
        configured_rounds = payload.get("max_repair_rounds", max_repair_rounds)
        return VerificationContract(
            source=f"repository:{path.relative_to(Path(project_root).resolve()).as_posix()}",
            expected_paths=tuple(payload.get("expected_paths", ())),
            forbidden_paths=tuple(payload.get("forbidden_paths", ())),
            commands=commands,
            required_artifacts=tuple(payload.get("required_artifacts", ())),
            max_repair_rounds=min(int(configured_rounds), int(max_repair_rounds)),
        )
    return discover_verification_contract(
        project_root,
        max_repair_rounds=max_repair_rounds,
        environment_type=environment_type,
    )


def discover_verification_contract(
    project_root,
    *,
    max_repair_rounds=2,
    environment_type="local",
):
    root = Path(project_root).resolve(strict=True)
    commands = []
    sources = []
    python_tests = (root / "tests").is_dir() or any(root.glob("test_*.py"))
    if python_tests and any(
        (root / name).is_file()
        for name in ("pyproject.toml", "pytest.ini", "setup.cfg", "tox.ini")
    ):
        executable = sys.executable if environment_type == "local" else "python"
        commands.append(
            VerificationCommand(
                id="pytest",
                request=ProcessRequest(
                    argv=(executable, "-m", "pytest", "-q"),
                    timeout_seconds=300,
                ),
            )
        )
        sources.append("python")

    package_path = root / "package.json"
    if package_path.is_file():
        package = json.loads(package_path.read_text(encoding="utf-8"))
        if isinstance(package, dict) and "test" in dict(package.get("scripts", {})):
            if (root / "pnpm-lock.yaml").is_file():
                argv = ("pnpm", "test")
            elif (root / "yarn.lock").is_file():
                argv = ("yarn", "test")
            else:
                argv = ("npm", "test")
            commands.append(
                VerificationCommand(
                    id="package-test",
                    request=ProcessRequest(argv=argv, timeout_seconds=300),
                )
            )
            sources.append("javascript")

    if (root / "pom.xml").is_file():
        commands.append(
            VerificationCommand(
                id="maven-test",
                request=ProcessRequest(
                    argv=("mvn", "-q", "test"),
                    timeout_seconds=600,
                ),
            )
        )
        sources.append("maven")

    return VerificationContract(
        source="detected:" + ",".join(sources) if sources else "none",
        commands=tuple(commands),
        max_repair_rounds=max_repair_rounds,
    )
