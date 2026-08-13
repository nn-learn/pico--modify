"""Narrow context passed from runtime into tool functions."""

from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from .environment import LocalEnvironment


@dataclass
class ToolContext:
    root: Path
    path_resolver: Callable[[str], Path]
    shell_env_provider: Callable[[], dict]
    depth: int
    max_depth: int
    spawn_delegate: Callable[[dict], str]
    environment: object = None

    def __post_init__(self):
        if self.environment is None:
            self.environment = LocalEnvironment(
                root=self.root,
                path_resolver=self.path_resolver,
                shell_env_provider=self.shell_env_provider,
            )

    def path(self, raw_path):
        return self.environment.resolve_path(str(raw_path))

    def shell_env(self):
        return self.environment.shell_env()

    def is_file(self, raw_path):
        return self.environment.is_file(raw_path)

    def is_dir(self, raw_path):
        return self.environment.is_dir(raw_path)

    def iterdir(self, raw_path):
        return self.environment.iterdir(raw_path)

    def rglob(self, raw_path, pattern):
        return self.environment.rglob(raw_path, pattern)

    def which(self, name):
        return self.environment.which(name)

    def execute(self, command, timeout=30):
        return self.environment.execute(command, timeout=timeout)

    def execute_shell(self, command, timeout=30, *, network=False):
        if type(network) is not bool:
            raise ValueError("network must be a boolean")
        execute_shell = getattr(self.environment, "execute_shell", None)
        if execute_shell is not None:
            return execute_shell(command, timeout=timeout, network=network)
        if network:
            raise RuntimeError("environment does not support network-enabled shell execution")
        return self.environment.execute(command, timeout=timeout)

    def execute_process(self, request):
        execute_process = getattr(self.environment, "execute_process", None)
        if execute_process is not None:
            return execute_process(request)
        if request.network:
            raise RuntimeError("environment does not support network-enabled process execution")
        return self.environment.execute(list(request.argv), timeout=request.timeout_seconds)

    def read_text(self, raw_path, encoding="utf-8", errors="replace"):
        return self.environment.read_text(raw_path, encoding=encoding, errors=errors)

    def write_text(self, raw_path, content, encoding="utf-8"):
        return self.environment.write_text(raw_path, content, encoding=encoding)
