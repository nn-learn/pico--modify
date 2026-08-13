"""Structured process requests shared by tools, policies, and verifiers."""

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType
from typing import Mapping


MAX_PROCESS_TIMEOUT_SECONDS = 3600
_ENV_NAME_PATTERN = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def _normalize_env(values):
    normalized = {}
    for raw_name, raw_value in dict(values or {}).items():
        name = str(raw_name)
        value = str(raw_value)
        if not _ENV_NAME_PATTERN.fullmatch(name):
            raise ValueError(f"invalid environment variable name: {name}")
        if "\x00" in value:
            raise ValueError("environment values must not contain NUL")
        normalized[name] = value
    return MappingProxyType(normalized)


def _normalize_cwd(raw_cwd):
    cwd = str(raw_cwd or ".").replace("\\", "/")
    candidate = Path(cwd)
    if candidate.is_absolute() or candidate.drive:
        raise ValueError("cwd must stay inside the workspace")
    if any(part == ".." for part in candidate.parts):
        raise ValueError("cwd must stay inside the workspace")
    return cwd or "."


@dataclass(frozen=True)
class ProcessRequest:
    argv: tuple[str, ...]
    cwd: str = "."
    env: Mapping[str, str] = field(default_factory=dict)
    inherit_env: tuple[str, ...] = ()
    timeout_seconds: int = 30
    network: bool = False
    stdin: str | None = None

    def __post_init__(self):
        argv = tuple(str(value) for value in self.argv)
        if not argv or not argv[0].strip():
            raise ValueError("argv must not be empty")
        if any("\x00" in value for value in argv):
            raise ValueError("argv must not contain NUL")
        if type(self.timeout_seconds) is not int or not (
            1 <= self.timeout_seconds <= MAX_PROCESS_TIMEOUT_SECONDS
        ):
            raise ValueError(
                f"timeout_seconds must be in [1, {MAX_PROCESS_TIMEOUT_SECONDS}]"
            )
        if type(self.network) is not bool:
            raise ValueError("network must be a boolean")
        if self.stdin is not None and not isinstance(self.stdin, str):
            raise ValueError("stdin must be a string or null")
        if isinstance(self.stdin, str) and "\x00" in self.stdin:
            raise ValueError("stdin must not contain NUL")

        inherit_env = tuple(str(name) for name in self.inherit_env)
        for name in inherit_env:
            if not _ENV_NAME_PATTERN.fullmatch(name):
                raise ValueError(f"invalid inherited environment variable name: {name}")

        object.__setattr__(self, "argv", argv)
        object.__setattr__(self, "cwd", _normalize_cwd(self.cwd))
        object.__setattr__(self, "env", _normalize_env(self.env))
        object.__setattr__(self, "inherit_env", inherit_env)

    @property
    def executable(self):
        return self.argv[0]

    def environment(self, source=None):
        source = os.environ if source is None else source
        values = {
            name: str(source[name])
            for name in self.inherit_env
            if name in source
        }
        values.update(dict(self.env))
        return values

    def to_dict(self):
        return {
            "argv": list(self.argv),
            "cwd": self.cwd,
            "env": dict(self.env),
            "inherit_env": list(self.inherit_env),
            "timeout_seconds": self.timeout_seconds,
            "network": self.network,
            "stdin": self.stdin,
        }

    @classmethod
    def from_dict(cls, data):
        return cls(
            argv=tuple(data["argv"]),
            cwd=data.get("cwd", "."),
            env=dict(data.get("env", {})),
            inherit_env=tuple(data.get("inherit_env", ())),
            timeout_seconds=int(data.get("timeout_seconds", 30)),
            network=data.get("network", False),
            stdin=data.get("stdin"),
        )
