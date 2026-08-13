"""Docker shell environment boundary and pure command construction."""

import math
import json
import os
import re
import subprocess
import time
import uuid
from dataclasses import dataclass

from .environment import LocalEnvironment, ProcessResult
from .docker_session import DockerSessionError, TaskContainerSession
from .docker_spec import (
    cache_mount_arguments,
    cache_volume_specs,
    isolation_arguments,
    managed_labels,
)
from .process_protocol import ProcessRequest


_CONTAINER_NAME_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}")
_REPOSITORY_COMPONENT_PATTERN = re.compile(
    r"[a-z0-9]+(?:(?:[._]|__|-+)[a-z0-9]+)*"
)
_REGISTRY_LABEL_PATTERN = re.compile(
    r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
)
_IMAGE_TAG_PATTERN = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}")
_IMAGE_DIGEST_PATTERN = re.compile(r"sha256:[0-9a-f]{64}")
_PREFLIGHT_TIMEOUT_SECONDS = 10
_HOST_ENVIRONMENT_KEYS = (
    "PATH",
    "PATHEXT",
    "SystemRoot",
    "WINDIR",
    "ComSpec",
    "HOME",
    "USERPROFILE",
    "TEMP",
    "TMP",
)


def _is_valid_image_reference(image):
    if (
        not isinstance(image, str)
        or not image
        or len(image) > 512
        or image.startswith("-")
        or any(character.isspace() or ord(character) < 32 or ord(character) == 127 for character in image)
        or "=" in image
        or image.count("@") > 1
    ):
        return False

    name_with_tag, separator, digest = image.partition("@")
    if separator and not _IMAGE_DIGEST_PATTERN.fullmatch(digest):
        return False

    repository, tag = _split_image_tag(name_with_tag)
    if repository is None or (tag is not None and not _IMAGE_TAG_PATTERN.fullmatch(tag)):
        return False

    components = repository.split("/")
    if any(not component for component in components):
        return False

    if len(components) > 1 and _looks_like_registry(components[0]):
        if not _is_valid_registry(components[0]):
            return False
        components = components[1:]

    return bool(components) and all(
        _REPOSITORY_COMPONENT_PATTERN.fullmatch(component)
        for component in components
    )


def _split_image_tag(name_with_tag):
    last_slash = name_with_tag.rfind("/")
    last_colon = name_with_tag.rfind(":")
    if last_colon <= last_slash:
        return name_with_tag, None
    repository = name_with_tag[:last_colon]
    tag = name_with_tag[last_colon + 1 :]
    if not repository or not tag:
        return None, None
    return repository, tag


def _looks_like_registry(component):
    return component == "localhost" or "." in component or ":" in component


def _is_valid_registry(registry):
    if registry.count(":") > 1:
        return False

    host = registry
    if ":" in registry:
        host, port = registry.rsplit(":", 1)
        if not port.isascii() or not port.isdigit() or not 1 <= int(port) <= 65535:
            return False

    if not host or len(host) > 253:
        return False
    labels = host.split(".")
    return all(
        label and _REGISTRY_LABEL_PATTERN.fullmatch(label)
        for label in labels
    )


@dataclass(frozen=True)
class SandboxConfig:
    image: str = "pico-sandbox:local"
    cpus: float = 2.0
    memory_mb: int = 2048
    pids_limit: int = 128
    timeout_seconds: int = 120

    def __post_init__(self):
        if not _is_valid_image_reference(self.image):
            raise ValueError("image must be a valid Docker image reference")
        if (
            isinstance(self.cpus, bool)
            or not isinstance(self.cpus, (int, float))
            or not math.isfinite(self.cpus)
            or not 0 < self.cpus <= 64
        ):
            raise ValueError("cpus must be in (0, 64]")
        self._validate_integer_range("memory_mb", self.memory_mb, 128, 262144)
        self._validate_integer_range("pids_limit", self.pids_limit, 16, 32768)
        self._validate_integer_range("timeout_seconds", self.timeout_seconds, 1, 3600)

    @staticmethod
    def _validate_integer_range(name, value, minimum, maximum):
        if type(value) is not int or not minimum <= value <= maximum:
            raise ValueError(f"{name} must be in [{minimum}, {maximum}]")


class DockerEnvironmentError(RuntimeError):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


class DockerEnvironment(LocalEnvironment):
    def __init__(
        self,
        root,
        config=None,
        runner=None,
        name_factory=None,
        path_resolver=None,
        shell_env_provider=None,
        execution_mode="command",
        run_id="",
        cache_mode="read-write",
        event_sink=None,
        session_factory=None,
    ):
        try:
            canonical_root = self._canonical_workspace(root)
        except (OSError, RuntimeError) as exc:
            raise DockerEnvironmentError(
                "invalid_workspace",
                f"Workspace is unavailable: {root}",
            ) from exc
        if canonical_root.parent == canonical_root:
            raise DockerEnvironmentError(
                "invalid_workspace",
                f"Workspace must not be a host filesystem root: {canonical_root}",
            )
        if "," in str(canonical_root):
            raise DockerEnvironmentError(
                "invalid_workspace",
                f"Workspace path must not contain a comma: {canonical_root}",
            )
        if not canonical_root.is_dir():
            raise DockerEnvironmentError(
                "invalid_workspace",
                f"Workspace is not a directory: {canonical_root}",
            )

        super().__init__(
            root=canonical_root,
            path_resolver=path_resolver,
            shell_env_provider=(
                shell_env_provider
                if shell_env_provider is not None
                else self._minimal_host_environment
            ),
        )
        self.config = config if config is not None else SandboxConfig()
        if not isinstance(self.config, SandboxConfig):
            raise TypeError("config must be a SandboxConfig")
        self._runner = runner if runner is not None else subprocess.run
        self._name_factory = name_factory if name_factory is not None else self._default_name
        if execution_mode not in {"command", "task"}:
            raise ValueError("execution_mode must be command or task")
        if cache_mode not in {"off", "read", "read-write"}:
            raise ValueError("cache_mode must be off, read, or read-write")
        self.execution_mode = execution_mode
        self.run_id = str(run_id or "adhoc")
        self.cache_mode = cache_mode
        self.event_sink = event_sink
        self._session_factory = session_factory or TaskContainerSession
        self._task_session = None
        self._image_identity = self.config.image
        self._preflight_complete = False

    @staticmethod
    def _canonical_workspace(root):
        return LocalEnvironment(root=root).root.resolve(strict=True)

    @staticmethod
    def _default_name():
        return f"pico-{uuid.uuid4().hex}"

    @staticmethod
    def _minimal_host_environment():
        return {
            key: os.environ[key]
            for key in _HOST_ENVIRONMENT_KEYS
            if key in os.environ
        }

    def describe(self):
        return {
            "type": "docker",
            "root": str(self.root),
            "image": self.config.image,
            "network_default": "none",
            "cpus": self.config.cpus,
            "memory_mb": self.config.memory_mb,
            "pids_limit": self.config.pids_limit,
            "timeout_seconds": self.config.timeout_seconds,
            "execution_mode": self.execution_mode,
            "cache_mode": self.cache_mode,
            "cache_volumes": [
                spec["name"]
                for spec in cache_volume_specs(
                    self._image_identity,
                    self.cache_mode,
                )
            ],
        }

    def _container_arguments(self, *, network, resource_kind):
        labels = managed_labels(
            self.run_id,
            self.root,
            resource_kind=resource_kind,
        )
        return [
            *isolation_arguments(self.config, network=network, labels=labels),
            *cache_mount_arguments(self._image_identity, self.cache_mode),
        ]

    def _virtual_environment_mount(self):
        if self.execution_mode != "task":
            return "type=volume,target=/workspace/.venv"
        return (
            "type=volume,source="
            f"{self._session().environment_volume},target=/workspace/.venv"
        )

    def build_run_command(
        self,
        command,
        timeout=30,
        *,
        network=False,
        container_name=None,
    ):
        if not isinstance(command, str) or not command.strip():
            raise ValueError("command must not be empty")
        if type(network) is not bool:
            raise ValueError("network must be a boolean")
        if type(timeout) is not int or timeout < 1:
            raise ValueError("timeout must be a positive integer")
        self._validate_workspace()

        name = self._name_factory() if container_name is None else container_name
        if not isinstance(name, str) or not _CONTAINER_NAME_PATTERN.fullmatch(name):
            raise ValueError("container_name must use Docker-safe name syntax")

        workspace_mount = f"type=bind,source={self.root},target=/workspace"
        virtual_environment_mount = self._virtual_environment_mount()
        return [
            "docker",
            "run",
            "--rm",
            "--name",
            name,
            *self._container_arguments(
                network=network,
                resource_kind=("network-command" if network else "command-container"),
            ),
            "--mount",
            workspace_mount,
            "--mount",
            virtual_environment_mount,
            "--workdir",
            "/workspace",
            "--",
            self.config.image,
            "bash",
            "-lc",
            command,
        ]

    def build_process_command(self, request, *, container_name=None):
        if not isinstance(request, ProcessRequest):
            raise TypeError("request must be a ProcessRequest")
        self._validate_workspace()
        name = self._name_factory() if container_name is None else container_name
        if not isinstance(name, str) or not _CONTAINER_NAME_PATTERN.fullmatch(name):
            raise ValueError("container_name must use Docker-safe name syntax")
        workspace_mount = f"type=bind,source={self.root},target=/workspace"
        virtual_environment_mount = self._virtual_environment_mount()
        container_cwd = "/workspace"
        if request.cwd not in {"", "."}:
            container_cwd += "/" + request.cwd.replace("\\", "/").strip("/")
        environment_arguments = []
        for key, value in sorted(request.environment(self.shell_env()).items()):
            environment_arguments.extend(["--env", f"{key}={value}"])
        return [
            "docker",
            "run",
            "--rm",
            "--name",
            name,
            *self._container_arguments(
                network=request.network,
                resource_kind=(
                    "network-command"
                    if request.network
                    else "command-container"
                ),
            ),
            "--mount",
            workspace_mount,
            "--mount",
            virtual_environment_mount,
            "--workdir",
            container_cwd,
            *environment_arguments,
            "--",
            self.config.image,
            *request.argv,
        ]

    def preflight(self):
        self._validate_workspace()
        child_env = self.shell_env()
        preflight_timeout = min(_PREFLIGHT_TIMEOUT_SECONDS, self.config.timeout_seconds)
        version = self._run_preflight(
            ["docker", "version", "--format", "{{.Server.Version}}"],
            error_code="docker_unavailable",
            error_message="Docker CLI or daemon is unavailable",
            timeout=preflight_timeout,
            env=child_env,
        )
        if self._return_code(version) != 0:
            raise DockerEnvironmentError(
                "docker_unavailable",
                "Docker CLI or daemon is unavailable",
            )

        image = self._run_preflight(
            ["docker", "image", "inspect", self.config.image],
            error_code="docker_unavailable",
            error_message="Docker CLI or daemon is unavailable",
            timeout=preflight_timeout,
            env=child_env,
        )
        if self._return_code(image) != 0:
            raise DockerEnvironmentError(
                "docker_image_missing",
                (
                    f"Docker sandbox image is unavailable: {self.config.image}. "
                    "Build it with: docker build -f Dockerfile.sandbox "
                    f"-t {self.config.image} ."
                ),
            )
        try:
            payload = json.loads(self._decode_output(getattr(image, "stdout", "")))
            if isinstance(payload, list) and payload and payload[0].get("Id"):
                self._image_identity = str(payload[0]["Id"])
        except (AttributeError, json.JSONDecodeError, TypeError):
            pass
        self._preflight_complete = True

    def _validate_workspace(self):
        try:
            canonical_root = self.root.resolve(strict=True)
        except (OSError, RuntimeError) as exc:
            raise DockerEnvironmentError(
                "invalid_workspace",
                f"Workspace is unavailable: {self.root}",
            ) from exc
        if (
            canonical_root.parent == canonical_root
            or not canonical_root.is_dir()
            or canonical_root != self.root
        ):
            raise DockerEnvironmentError(
                "invalid_workspace",
                f"Workspace is invalid: {self.root}",
            )
        if "," in str(canonical_root):
            raise DockerEnvironmentError(
                "invalid_workspace",
                f"Workspace path must not contain a comma: {canonical_root}",
            )

    def _run_preflight(self, command, *, error_code, error_message, timeout, env):
        try:
            return self._runner(
                command,
                capture_output=True,
                text=True,
                shell=False,
                timeout=timeout,
                env=env,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise DockerEnvironmentError(error_code, error_message) from exc

    @staticmethod
    def _return_code(result):
        if hasattr(result, "returncode"):
            return result.returncode
        if hasattr(result, "exit_code"):
            return result.exit_code
        raise DockerEnvironmentError(
            "docker_unavailable",
            "Docker runner returned an unsupported result",
        )

    def execute_shell(self, command, timeout=30, *, network=False):
        if isinstance(timeout, bool):
            raise ValueError("timeout must be a positive integer")
        try:
            effective_timeout = min(int(timeout), self.config.timeout_seconds)
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError("timeout must be a positive integer") from exc

        if self.execution_mode == "task" and not network:
            try:
                return self._session().execute_shell(
                    command,
                    timeout=effective_timeout,
                )
            except DockerSessionError as error:
                raise DockerEnvironmentError(error.code, str(error)) from error

        container_name = self._name_factory()
        run_command = self.build_run_command(
            command,
            timeout=effective_timeout,
            network=network,
            container_name=container_name,
        )
        return self._execute_container(
            command=command,
            run_command=run_command,
            effective_timeout=effective_timeout,
            container_name=container_name,
            network=network,
        )

    def execute_process(self, request):
        if not isinstance(request, ProcessRequest):
            raise TypeError("request must be a ProcessRequest")
        if not self.resolve_path(request.cwd).is_dir():
            raise ValueError("process cwd is not a directory")
        effective_timeout = min(
            request.timeout_seconds,
            self.config.timeout_seconds,
        )
        if self.execution_mode == "task" and not request.network:
            try:
                return self._session().execute(request)
            except DockerSessionError as error:
                raise DockerEnvironmentError(error.code, str(error)) from error
        container_name = self._name_factory()
        run_command = self.build_process_command(
            request,
            container_name=container_name,
        )
        return self._execute_container(
            command=request.argv,
            run_command=run_command,
            effective_timeout=effective_timeout,
            container_name=container_name,
            network=request.network,
            metadata_extra={
                "cwd": request.cwd,
                "executable": request.executable,
                "shell": False,
            },
        )

    def _execute_container(
        self,
        *,
        command,
        run_command,
        effective_timeout,
        container_name,
        network,
        metadata_extra=None,
    ):
        if not self._preflight_complete:
            self.preflight()

        child_env = self.shell_env()
        metadata = self._execution_metadata(container_name, network)
        metadata.update(dict(metadata_extra or {}))
        started_at = time.perf_counter()
        try:
            completed = self._runner(
                run_command,
                cwd=self.root,
                capture_output=True,
                text=True,
                timeout=effective_timeout,
                shell=False,
                env=child_env,
            )
        except subprocess.TimeoutExpired as exc:
            cleanup = self._cleanup_container(container_name, child_env)
            metadata["cleanup"] = cleanup
            metadata["cleanup_succeeded"] = all(
                outcome["succeeded"] for outcome in cleanup.values()
            )
            metadata["error_code"] = "docker_timeout"
            return ProcessResult(
                command,
                124,
                self._decode_output(exc.stdout),
                self._decode_output(exc.stderr),
                self._duration_ms(started_at),
                timed_out=True,
                metadata=metadata,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise DockerEnvironmentError(
                "docker_execution_failed",
                "Docker CLI execution failed",
            ) from exc
        except BaseException as exc:
            cleanup = self._cleanup_container(container_name, child_env)
            cleanup_succeeded = all(
                outcome["succeeded"] for outcome in cleanup.values()
            )
            metadata["cleanup"] = cleanup
            metadata["cleanup_succeeded"] = cleanup_succeeded
            for attribute, value in (
                ("docker_execution_metadata", dict(metadata)),
                ("docker_container_name", container_name),
                ("docker_cleanup", cleanup),
                ("docker_cleanup_succeeded", cleanup_succeeded),
            ):
                try:
                    setattr(exc, attribute, value)
                except BaseException:
                    pass
            raise

        try:
            exit_code = self._return_code(completed)
        except DockerEnvironmentError as exc:
            raise DockerEnvironmentError(
                "docker_execution_failed",
                "Docker runner returned an unsupported result",
            ) from exc
        stdout = self._decode_output(getattr(completed, "stdout", ""))
        stderr = self._decode_output(getattr(completed, "stderr", ""))
        if exit_code == 125:
            metadata["error_code"] = "docker_execution_failed"
        return ProcessResult(
            command,
            exit_code,
            stdout,
            stderr,
            self._duration_ms(started_at),
            timed_out=False,
            metadata=metadata,
        )

    def _execution_metadata(self, container_name, network):
        return {
            "type": "docker",
            "image": self.config.image,
            "network": "bridge" if network else "none",
            "cpu_limit": self.config.cpus,
            "memory_limit_mb": self.config.memory_mb,
            "pids_limit": self.config.pids_limit,
            "container_name": container_name,
            "cleanup": {
                "kill": {
                    "attempted": False,
                    "succeeded": None,
                    "exit_code": None,
                },
                "remove": {
                    "attempted": False,
                    "succeeded": None,
                    "exit_code": None,
                },
            },
            "cleanup_succeeded": True,
            "error_code": "",
            "execution_mode": "command",
            "cache_mode": self.cache_mode,
        }

    def _session(self):
        if self._task_session is None:
            self._task_session = self._session_factory(
                root=self.root,
                run_id=self.run_id,
                config=self.config,
                runner=self._runner,
                shell_env_provider=self.shell_env,
                image_identity=self._image_identity,
                cache_mode=self.cache_mode,
                event_sink=self.event_sink,
            )
        return self._task_session

    def health(self):
        if self.execution_mode != "task" or self._task_session is None:
            return None
        return self._task_session.health()

    def close(self):
        if self._task_session is None:
            return None
        result = self._task_session.close()
        self._task_session = None
        return result

    def _cleanup_container(self, container_name, child_env):
        cleanup_timeout = min(
            _PREFLIGHT_TIMEOUT_SECONDS,
            self.config.timeout_seconds,
        )
        cleanup = {}
        for action, cleanup_command in (
            ("kill", ["docker", "kill", container_name]),
            ("remove", ["docker", "rm", "-f", container_name]),
        ):
            try:
                completed = self._runner(
                    cleanup_command,
                    cwd=self.root,
                    capture_output=True,
                    text=True,
                    timeout=cleanup_timeout,
                    shell=False,
                    env=child_env,
                )
                exit_code = self._return_code(completed)
                cleanup[action] = {
                    "attempted": True,
                    "succeeded": exit_code == 0,
                    "exit_code": exit_code,
                }
            except BaseException:
                cleanup[action] = {
                    "attempted": True,
                    "succeeded": False,
                    "exit_code": None,
                }
        return cleanup

    @staticmethod
    def _decode_output(output):
        if output is None:
            return ""
        if isinstance(output, bytes):
            return output.decode("utf-8", errors="replace")
        return str(output)

    @staticmethod
    def _duration_ms(started_at):
        return max(0, int((time.perf_counter() - started_at) * 1000))
