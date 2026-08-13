"""Execution environment boundary for workspace tools."""

import os
import shutil
import subprocess
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Mapping

from .process_protocol import ProcessRequest


@dataclass(frozen=True)
class ProcessResult:
    command: object
    exit_code: int
    stdout: str
    stderr: str
    duration_ms: int
    timed_out: bool = False
    metadata: dict = field(default_factory=dict)

    def render(self):
        return (
            f"exit_code: {self.exit_code}\n"
            f"stdout:\n{self.stdout.strip() or '(empty)'}\n"
            f"stderr:\n{self.stderr.strip() or '(empty)'}"
        )


class WorkspaceEnvironment(ABC):
    @abstractmethod
    def resolve_path(self, raw_path):
        raise NotImplementedError

    @abstractmethod
    def is_file(self, raw_path):
        raise NotImplementedError

    @abstractmethod
    def is_dir(self, raw_path):
        raise NotImplementedError

    @abstractmethod
    def iterdir(self, raw_path):
        raise NotImplementedError

    @abstractmethod
    def rglob(self, raw_path, pattern):
        raise NotImplementedError

    @abstractmethod
    def which(self, name):
        raise NotImplementedError

    @abstractmethod
    def shell_env(self):
        raise NotImplementedError

    @abstractmethod
    def execute(self, command, timeout=30):
        raise NotImplementedError

    def execute_shell(self, command, timeout=30, *, network=False):
        return self.execute(command, timeout=timeout)

    def execute_process(self, request):
        if not isinstance(request, ProcessRequest):
            raise TypeError("request must be a ProcessRequest")
        return self.execute(list(request.argv), timeout=request.timeout_seconds)

    @abstractmethod
    def read_text(self, raw_path, encoding="utf-8", errors="replace"):
        raise NotImplementedError

    @abstractmethod
    def write_text(self, raw_path, content, encoding="utf-8"):
        raise NotImplementedError

    @abstractmethod
    def describe(self):
        raise NotImplementedError


class LocalEnvironment(WorkspaceEnvironment):
    def __init__(
        self,
        root,
        path_resolver: Callable[[str], Path] | None = None,
        shell_env_provider: Callable[[], Mapping[str, str]] | None = None,
    ):
        self.root = Path(root).resolve()
        self._path_resolver = path_resolver
        self._shell_env_provider = shell_env_provider

    def resolve_path(self, raw_path):
        if self._path_resolver is not None:
            return Path(self._path_resolver(str(raw_path)))

        candidate = Path(raw_path)
        if not candidate.is_absolute():
            candidate = self.root / candidate
        resolved = candidate.resolve()
        try:
            inside_workspace = os.path.commonpath([str(self.root), str(resolved)]) == str(self.root)
        except ValueError:
            inside_workspace = False
        if not inside_workspace:
            raise ValueError(f"Path is outside workspace: {raw_path}")
        return resolved

    def shell_env(self):
        if self._shell_env_provider is not None:
            return dict(self._shell_env_provider())
        return dict(os.environ)

    def is_file(self, raw_path):
        return self.resolve_path(raw_path).is_file()

    def is_dir(self, raw_path):
        return self.resolve_path(raw_path).is_dir()

    def iterdir(self, raw_path):
        return self.resolve_path(raw_path).iterdir()

    def rglob(self, raw_path, pattern):
        return self.resolve_path(raw_path).rglob(pattern)

    def which(self, name):
        return shutil.which(name, path=self.shell_env().get("PATH", ""))

    def execute(self, command, timeout=30):
        started_at = time.monotonic()
        use_shell = isinstance(command, str)
        result = subprocess.run(
            command,
            cwd=self.root,
            shell=use_shell,
            capture_output=True,
            text=True,
            timeout=timeout,
            env=self.shell_env(),
        )
        return ProcessResult(
            command=command,
            exit_code=result.returncode,
            stdout=result.stdout,
            stderr=result.stderr,
            duration_ms=int((time.monotonic() - started_at) * 1000),
            metadata={"type": "local", "root": str(self.root)},
        )

    def execute_process(self, request):
        if not isinstance(request, ProcessRequest):
            raise TypeError("request must be a ProcessRequest")
        cwd = self.resolve_path(request.cwd)
        if not cwd.is_dir():
            raise ValueError("process cwd is not a directory")
        base_environment = self.shell_env()
        if request.inherit_env:
            child_environment = {
                name: base_environment[name]
                for name in request.inherit_env
                if name in base_environment
            }
        else:
            child_environment = dict(base_environment)
        child_environment.update(dict(request.env))
        started_at = time.monotonic()
        try:
            result = subprocess.run(
                list(request.argv),
                cwd=cwd,
                shell=False,
                capture_output=True,
                text=True,
                timeout=request.timeout_seconds,
                env=child_environment,
                input=request.stdin,
            )
            exit_code = result.returncode
            stdout = result.stdout
            stderr = result.stderr
            timed_out = False
        except subprocess.TimeoutExpired as error:
            exit_code = 124
            stdout = error.stdout or ""
            stderr = error.stderr or ""
            if isinstance(stdout, bytes):
                stdout = stdout.decode("utf-8", errors="replace")
            if isinstance(stderr, bytes):
                stderr = stderr.decode("utf-8", errors="replace")
            timed_out = True
        return ProcessResult(
            command=request.argv,
            exit_code=exit_code,
            stdout=stdout,
            stderr=stderr,
            duration_ms=int((time.monotonic() - started_at) * 1000),
            timed_out=timed_out,
            metadata={
                "type": "local",
                "root": str(self.root),
                "cwd": str(cwd.relative_to(self.root).as_posix()),
                "executable": request.executable,
                "network": "host" if request.network else "none",
                "shell": False,
            },
        )

    def read_text(self, raw_path, encoding="utf-8", errors="replace"):
        return self.resolve_path(raw_path).read_text(encoding=encoding, errors=errors)

    def write_text(self, raw_path, content, encoding="utf-8"):
        path = self.resolve_path(raw_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        return path.write_text(content, encoding=encoding)

    def describe(self):
        return {"type": "local", "root": str(self.root)}
