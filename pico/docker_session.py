"""Run-scoped offline Docker container session for structured processes."""

import subprocess
import time
import uuid
from dataclasses import dataclass

from .docker_spec import (
    cache_mount_arguments,
    isolation_arguments,
    label_arguments,
    managed_labels,
    stable_id,
)
from .environment import ProcessResult
from .process_protocol import ProcessRequest


@dataclass(frozen=True)
class SessionMetadata:
    run_id: str
    container_name: str
    environment_volume: str
    image: str
    started: bool

    def to_dict(self):
        return {
            "run_id": self.run_id,
            "container_name": self.container_name,
            "environment_volume": self.environment_volume,
            "image": self.image,
            "started": self.started,
        }


@dataclass(frozen=True)
class HealthResult:
    status: str
    running: bool
    error_code: str = ""

    def to_dict(self):
        return {
            "status": self.status,
            "running": self.running,
            "error_code": self.error_code,
        }


@dataclass(frozen=True)
class CleanupResult:
    status: str
    outcomes: dict

    @property
    def succeeded(self):
        return all(value.get("succeeded") is True for value in self.outcomes.values())

    def to_dict(self):
        return {
            "status": self.status,
            "succeeded": self.succeeded,
            "outcomes": dict(self.outcomes),
        }


class DockerSessionError(RuntimeError):
    def __init__(self, code, message):
        self.code = str(code)
        super().__init__(message)


class TaskContainerSession:
    def __init__(
        self,
        *,
        root,
        run_id,
        config,
        runner,
        shell_env_provider,
        image_identity=None,
        cache_mode="read-write",
        event_sink=None,
        name_factory=None,
    ):
        self.root = root
        self.run_id = str(run_id)
        self.config = config
        self.runner = runner
        self.shell_env_provider = shell_env_provider
        self.image_identity = image_identity or config.image
        self.cache_mode = cache_mode
        self.event_sink = event_sink
        self.name_factory = name_factory or (
            lambda: f"pico-task-{uuid.uuid4().hex}"
        )
        self.container_name = self.name_factory()
        self.environment_volume = f"pico-run-{stable_id(self.run_id, 20)}-venv"
        self.metadata = None

    def build_create_command(self):
        labels = managed_labels(
            self.run_id,
            self.root,
            resource_kind="task-container",
        )
        workspace_mount = f"type=bind,source={self.root},target=/workspace"
        environment_mount = (
            "type=volume,source="
            f"{self.environment_volume},target=/workspace/.venv"
        )
        return [
            "docker",
            "create",
            "--name",
            self.container_name,
            *isolation_arguments(self.config, network=False, labels=labels),
            "--mount",
            workspace_mount,
            "--mount",
            environment_mount,
            *cache_mount_arguments(self.image_identity, self.cache_mode),
            "--workdir",
            "/workspace",
            "--",
            self.config.image,
            "sleep",
            "infinity",
        ]

    def build_exec_command(self, request):
        if not isinstance(request, ProcessRequest):
            raise TypeError("request must be a ProcessRequest")
        if request.network:
            raise ValueError("task container sessions are always offline")
        container_cwd = "/workspace"
        if request.cwd not in {"", "."}:
            container_cwd += "/" + request.cwd.replace("\\", "/").strip("/")
        environment_arguments = []
        for key, value in sorted(
            request.environment(self.shell_env_provider()).items()
        ):
            environment_arguments.extend(["--env", f"{key}={value}"])
        interactive = ["--interactive"] if request.stdin is not None else []
        return [
            "docker",
            "exec",
            *interactive,
            "--workdir",
            container_cwd,
            *environment_arguments,
            self.container_name,
            *request.argv,
        ]

    def start(self):
        if self.metadata is not None:
            return self.metadata
        labels = managed_labels(
            self.run_id,
            self.root,
            resource_kind="environment-volume",
        )
        volume_command = [
            "docker",
            "volume",
            "create",
            *label_arguments(labels),
            self.environment_volume,
        ]
        self._require_success(volume_command, "docker_session_volume_failed")
        try:
            self._require_success(
                self.build_create_command(),
                "docker_session_create_failed",
            )
            self._require_success(
                ["docker", "start", self.container_name],
                "docker_session_start_failed",
            )
        except BaseException:
            self.close()
            raise
        self.metadata = SessionMetadata(
            run_id=self.run_id,
            container_name=self.container_name,
            environment_volume=self.environment_volume,
            image=self.config.image,
            started=True,
        )
        self._emit("container_session_started", self.metadata.to_dict())
        return self.metadata

    def execute(self, request):
        if not isinstance(request, ProcessRequest):
            raise TypeError("request must be a ProcessRequest")
        self.start()
        command = self.build_exec_command(request)
        started_at = time.perf_counter()
        metadata = {
            "type": "docker",
            "execution_mode": "task",
            "session_id": self.container_name,
            "container_name": self.container_name,
            "image": self.config.image,
            "network": "none",
            "cwd": request.cwd,
            "executable": request.executable,
            "shell": False,
            "error_code": "",
        }
        try:
            completed = self.runner(
                command,
                cwd=self.root,
                capture_output=True,
                text=True,
                input=request.stdin,
                timeout=min(request.timeout_seconds, self.config.timeout_seconds),
                shell=False,
                env=self.shell_env_provider(),
            )
        except subprocess.TimeoutExpired as error:
            cleanup = self.close()
            metadata["error_code"] = "docker_timeout"
            metadata["cleanup"] = cleanup.to_dict()
            return ProcessResult(
                request.argv,
                124,
                self._decode(error.stdout),
                self._decode(error.stderr),
                self._duration_ms(started_at),
                timed_out=True,
                metadata=metadata,
            )
        except (OSError, subprocess.SubprocessError) as error:
            raise DockerSessionError(
                "docker_execution_failed",
                "Docker task session execution failed",
            ) from error
        exit_code = completed.returncode
        if exit_code == 125:
            metadata["error_code"] = "docker_execution_failed"
        return ProcessResult(
            request.argv,
            exit_code,
            self._decode(completed.stdout),
            self._decode(completed.stderr),
            self._duration_ms(started_at),
            timed_out=False,
            metadata=metadata,
        )

    def execute_shell(self, command, *, timeout=30):
        request = ProcessRequest(
            argv=("bash", "-lc", str(command)),
            timeout_seconds=timeout,
        )
        result = self.execute(request)
        return ProcessResult(
            str(command),
            result.exit_code,
            result.stdout,
            result.stderr,
            result.duration_ms,
            timed_out=result.timed_out,
            metadata={**result.metadata, "shell": True},
        )

    def health(self):
        if self.metadata is None:
            result = HealthResult("not_started", False)
        else:
            try:
                completed = self.runner(
                    [
                        "docker",
                        "inspect",
                        "--format",
                        "{{.State.Running}}",
                        self.container_name,
                    ],
                    cwd=self.root,
                    capture_output=True,
                    text=True,
                    timeout=min(10, self.config.timeout_seconds),
                    shell=False,
                    env=self.shell_env_provider(),
                )
                running = completed.returncode == 0 and completed.stdout.strip() == "true"
                result = HealthResult("healthy" if running else "unhealthy", running)
            except (OSError, subprocess.SubprocessError):
                result = HealthResult("error", False, "docker_health_failed")
        self._emit("container_session_health", result.to_dict())
        return result

    def close(self):
        outcomes = {}
        for action, command in (
            ("stop", ["docker", "stop", "--time", "2", self.container_name]),
            ("remove", ["docker", "rm", "-f", self.container_name]),
            ("volume", ["docker", "volume", "rm", "-f", self.environment_volume]),
        ):
            try:
                completed = self.runner(
                    command,
                    cwd=self.root,
                    capture_output=True,
                    text=True,
                    timeout=min(10, self.config.timeout_seconds),
                    shell=False,
                    env=self.shell_env_provider(),
                )
                outcomes[action] = {
                    "attempted": True,
                    "succeeded": completed.returncode == 0,
                    "exit_code": completed.returncode,
                }
            except BaseException:
                outcomes[action] = {
                    "attempted": True,
                    "succeeded": False,
                    "exit_code": None,
                }
        self.metadata = None
        result = CleanupResult(
            "cleaned" if all(value["succeeded"] for value in outcomes.values()) else "cleanup_failed",
            outcomes,
        )
        self._emit("container_session_stopped", result.to_dict())
        return result

    def _require_success(self, command, error_code):
        try:
            completed = self.runner(
                command,
                cwd=self.root,
                capture_output=True,
                text=True,
                timeout=min(10, self.config.timeout_seconds),
                shell=False,
                env=self.shell_env_provider(),
            )
        except (OSError, subprocess.SubprocessError) as error:
            raise DockerSessionError(error_code, "Docker task session setup failed") from error
        if completed.returncode != 0:
            raise DockerSessionError(error_code, self._decode(completed.stderr).strip())
        return completed

    def _emit(self, event, payload):
        if self.event_sink is not None:
            self.event_sink(event, payload)

    @staticmethod
    def _decode(value):
        if value is None:
            return ""
        if isinstance(value, bytes):
            return value.decode("utf-8", errors="replace")
        return str(value)

    @staticmethod
    def _duration_ms(started_at):
        return max(0, int((time.perf_counter() - started_at) * 1000))
