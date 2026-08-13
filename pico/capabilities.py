"""Capability requests derived from model-facing tools."""

import hashlib
import json
import uuid
from dataclasses import dataclass
from enum import Enum


class Capability(str, Enum):
    WORKSPACE_READ = "workspace.read"
    WORKSPACE_WRITE = "workspace.write"
    WORKSPACE_APPLY = "workspace.apply"
    PROCESS_EXECUTE = "process.execute"
    PROCESS_SHELL = "process.shell"
    NETWORK_ACCESS = "network.access"
    DEPENDENCY_INSTALL = "dependency.install"
    CREDENTIAL_READ = "credential.read"
    GIT_READ = "git.read"
    GIT_COMMIT = "git.commit"
    GIT_PUSH = "git.push"


@dataclass(frozen=True)
class CapabilityRequest:
    request_id: str
    subject: str
    capability: Capability
    tool_name: str
    paths: tuple[str, ...]
    executable: str | None
    argv: tuple[str, ...]
    environment: str
    network_requested: bool

    @property
    def fingerprint(self):
        payload = self.to_dict()
        canonical = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
        return "sha256:" + hashlib.sha256(canonical).hexdigest()

    def to_dict(self):
        return {
            "request_id": self.request_id,
            "subject": self.subject,
            "capability": self.capability.value,
            "tool_name": self.tool_name,
            "paths": list(self.paths),
            "executable": self.executable,
            "argv": list(self.argv),
            "environment": self.environment,
            "network_requested": self.network_requested,
        }


@dataclass(frozen=True)
class CapabilityGrant:
    grant_id: str
    capability: Capability
    request_fingerprint: str
    scope: str
    approved_by: str
    constraints: dict

    @classmethod
    def for_request(cls, request, *, approved_by, scope="call"):
        if scope != "call":
            raise ValueError("only call-scoped grants are supported")
        return cls(
            grant_id="grant_" + uuid.uuid4().hex,
            capability=request.capability,
            request_fingerprint=request.fingerprint,
            scope=scope,
            approved_by=str(approved_by),
            constraints={
                "paths": list(request.paths),
                "executable": request.executable,
                "argv": list(request.argv),
                "environment": request.environment,
                "network_requested": request.network_requested,
            },
        )

    def to_dict(self):
        return {
            "grant_id": self.grant_id,
            "capability": self.capability.value,
            "request_fingerprint": self.request_fingerprint,
            "scope": self.scope,
            "approved_by": self.approved_by,
            "constraints": dict(self.constraints),
        }


def _process_argv(tool_name, args):
    if tool_name == "run_process":
        return tuple(str(value) for value in args.get("argv", ()))
    if tool_name == "run_shell":
        return ()
    return ()


def _dependency_install_requested(tool_name, args, argv):
    command = str(args.get("command", "")).lower()
    if tool_name == "run_shell":
        markers = (
            "pip install",
            "uv add",
            "uv sync",
            "npm install",
            "npm ci",
            "pnpm install",
            "yarn install",
            "mvn dependency:",
        )
        return any(marker in command for marker in markers)
    lowered = [value.lower() for value in argv]
    if not lowered:
        return False
    executable = lowered[0].rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
    if executable in {"pip", "pip.exe", "pip3", "pip3.exe"}:
        return len(lowered) > 1 and lowered[1] == "install"
    if executable in {"python", "python.exe", "python3", "python3.exe"}:
        return len(lowered) > 3 and lowered[1:4] == ["-m", "pip", "install"]
    if executable in {"uv", "uv.exe"}:
        return len(lowered) > 1 and lowered[1] in {"add", "sync", "pip"}
    if executable in {"npm", "npm.cmd", "pnpm", "pnpm.cmd", "yarn", "yarn.cmd"}:
        return len(lowered) > 1 and lowered[1] in {"install", "add", "ci"}
    if executable in {"mvn", "mvn.cmd", "mvnw", "mvnw.cmd"}:
        return any(value.startswith("dependency:") for value in lowered[1:])
    return False


def build_capability_requests(
    *,
    request_id,
    tool_name,
    args,
    paths=(),
    environment,
    subject="agent",
):
    capability_by_tool = {
        "list_files": Capability.WORKSPACE_READ,
        "read_file": Capability.WORKSPACE_READ,
        "search": Capability.WORKSPACE_READ,
        "write_file": Capability.WORKSPACE_WRITE,
        "patch_file": Capability.WORKSPACE_WRITE,
        "run_process": Capability.PROCESS_EXECUTE,
        "run_shell": Capability.PROCESS_SHELL,
        "delegate": Capability.WORKSPACE_READ,
    }
    primary = capability_by_tool.get(str(tool_name), Capability.PROCESS_EXECUTE)
    argv = _process_argv(tool_name, args)
    executable = argv[0] if argv else None
    capabilities = [primary]
    if args.get("network", False) is True:
        capabilities.append(Capability.NETWORK_ACCESS)
    if _dependency_install_requested(tool_name, args, argv):
        capabilities.append(Capability.DEPENDENCY_INSTALL)
    normalized_paths = tuple(str(path).replace("\\", "/") for path in paths)
    return tuple(
        CapabilityRequest(
            request_id=f"{request_id}:{capability.value}",
            subject=str(subject),
            capability=capability,
            tool_name=str(tool_name),
            paths=normalized_paths,
            executable=executable,
            argv=argv,
            environment=str(environment),
            network_requested=args.get("network", False) is True,
        )
        for capability in capabilities
    )
