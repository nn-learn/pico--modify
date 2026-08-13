"""Host and Docker sandbox diagnostics for a local Pico installation."""

import json
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from .docker_environment import DockerEnvironment, SandboxConfig
from .process_protocol import ProcessRequest


@dataclass(frozen=True)
class DoctorCheck:
    id: str
    status: str
    duration_ms: int
    summary: str
    remediation: str = ""
    metadata: dict = field(default_factory=dict)

    def to_dict(self):
        return {
            "id": self.id,
            "status": self.status,
            "duration_ms": self.duration_ms,
            "summary": self.summary,
            "remediation": self.remediation,
            "metadata": dict(self.metadata),
        }


@dataclass(frozen=True)
class DoctorReport:
    status: str
    checks: tuple[DoctorCheck, ...]

    def to_dict(self):
        return {
            "status": self.status,
            "checks": [check.to_dict() for check in self.checks],
        }


class Doctor:
    def __init__(
        self,
        *,
        project_root=".",
        image="pico-sandbox:local",
        runner=None,
        timeout_seconds=10,
        now_provider=None,
    ):
        self.project_root = Path(project_root).resolve()
        self.image = str(image)
        self.runner = runner or subprocess.run
        self.timeout_seconds = int(timeout_seconds)
        self.now_provider = now_provider or time.time

    def run(self, *, environment="docker", cleanup_stale=False):
        checks = [self._python_check(), self._package_check(), self._host_check()]
        if environment == "local":
            checks.append(
                DoctorCheck(
                    "docker.skipped",
                    "skipped",
                    0,
                    "Docker checks were not requested",
                )
            )
        elif environment == "docker":
            if cleanup_stale:
                checks.append(self._cleanup_stale_check())
            checks.extend(self._docker_checks())
        else:
            raise ValueError("environment must be local or docker")
        if any(check.status == "fail" for check in checks):
            status = "fail"
        elif any(check.status == "warn" for check in checks):
            status = "warn"
        else:
            status = "pass"
        return DoctorReport(status, tuple(checks))

    def cleanup_stale_resources(self):
        now = int(self.now_provider())
        removed = {"containers": [], "volumes": []}
        container_list = self._run(
            [
                "docker",
                "ps",
                "-a",
                "--filter",
                "label=pico.managed=true",
                "--format",
                "{{.ID}}",
            ]
        )
        if container_list.returncode != 0:
            raise RuntimeError("could not list Pico containers")
        for container_id in container_list.stdout.splitlines():
            container_id = container_id.strip()
            if not container_id:
                continue
            labels = self._resource_labels("container", container_id)
            if self._is_expired(labels, now):
                removed_result = self._run(["docker", "rm", "-f", container_id])
                if removed_result.returncode == 0:
                    removed["containers"].append(container_id)

        volume_list = self._run(
            [
                "docker",
                "volume",
                "ls",
                "--filter",
                "label=pico.managed=true",
                "--format",
                "{{.Name}}",
            ]
        )
        if volume_list.returncode != 0:
            raise RuntimeError("could not list Pico volumes")
        for volume_name in volume_list.stdout.splitlines():
            volume_name = volume_name.strip()
            if not volume_name:
                continue
            labels = self._resource_labels("volume", volume_name)
            if self._is_expired(labels, now):
                removed_result = self._run(
                    ["docker", "volume", "rm", "-f", volume_name]
                )
                if removed_result.returncode == 0:
                    removed["volumes"].append(volume_name)
        return removed

    def _resource_labels(self, kind, resource_id):
        prefix = ["docker"] + ([] if kind == "container" else ["volume"])
        command = [
            *prefix,
            "inspect",
            "--format",
            "{{json .Config.Labels}}" if kind == "container" else "{{json .Labels}}",
            resource_id,
        ]
        result = self._run(command)
        if result.returncode != 0:
            return {}
        try:
            labels = json.loads(result.stdout.strip() or "{}")
        except json.JSONDecodeError:
            return {}
        return labels if isinstance(labels, dict) else {}

    @staticmethod
    def _is_expired(labels, now):
        if labels.get("pico.managed") != "true":
            return False
        if "pico.expires_at" not in labels:
            return False
        try:
            return int(labels.get("pico.expires_at", 0)) <= now
        except (TypeError, ValueError):
            return False

    def _python_check(self):
        status = "pass" if sys.version_info >= (3, 10) else "fail"
        return DoctorCheck(
            "python.runtime",
            status,
            0,
            f"Python {sys.version.split()[0]} at {sys.executable}",
            "Install Python 3.10 or newer" if status == "fail" else "",
            {"executable": sys.executable, "venv": sys.prefix != sys.base_prefix},
        )

    @staticmethod
    def _package_check():
        try:
            import pico

            location = str(Path(pico.__file__).resolve())
            return DoctorCheck("python.package", "pass", 0, "Pico package imports", metadata={"path": location})
        except Exception as error:
            return DoctorCheck(
                "python.package",
                "fail",
                0,
                f"Pico package import failed: {type(error).__name__}",
                "Reinstall the project environment",
            )

    def _host_check(self):
        usage = shutil.disk_usage(self.project_root)
        free_mb = usage.free // (1024 * 1024)
        status = "warn" if free_mb < 1024 else "pass"
        return DoctorCheck(
            "host.disk",
            status,
            0,
            f"{free_mb} MiB free on project filesystem",
            "Free at least 1 GiB for staged workspaces and images" if status == "warn" else "",
            {"free_bytes": usage.free},
        )

    def _docker_checks(self):
        checks = []
        cli = self._command_check(
            "docker.cli",
            ["docker", "version", "--format", "{{.Client.Version}}"],
            "Install Docker Desktop and add docker to PATH",
        )
        checks.append(cli)
        if cli.status == "fail":
            return checks
        checks.append(
            self._command_check(
                "docker.context",
                ["docker", "context", "show"],
                "Select a working Docker context",
            )
        )
        daemon = self._command_check(
            "docker.daemon",
            ["docker", "version", "--format", "{{.Server.Version}}"],
            "Start Docker Desktop and wait for the daemon",
        )
        checks.append(daemon)
        if daemon.status == "fail":
            return checks
        image = self._command_check(
            "docker.image",
            [
                "docker",
                "image",
                "inspect",
                "--format",
                "{{.Id}} {{.Architecture}} {{.Config.User}}",
                self.image,
            ],
            f"Build the sandbox image: docker build -f Dockerfile.sandbox -t {self.image} .",
        )
        checks.append(image)
        if image.status == "fail":
            return checks
        checks.extend(self._isolation_smoke_checks())
        return checks

    def _isolation_smoke_checks(self):
        run_id = "doctor-" + uuid.uuid4().hex[:12]
        with tempfile.TemporaryDirectory(prefix="pico-doctor-") as directory:
            root = Path(directory).resolve()
            environment = DockerEnvironment(
                root=root,
                config=SandboxConfig(image=self.image, timeout_seconds=30),
                cache_mode="off",
                run_id=run_id,
            )
            script = "\n".join(
                (
                    "import json, os, pathlib",
                    "workspace = pathlib.Path('/workspace/doctor-write.txt')",
                    "workspace.write_text('ok')",
                    "root_writable = True",
                    "try:",
                    "    pathlib.Path('/doctor-root-write').write_text('x')",
                    "except OSError:",
                    "    root_writable = False",
                    "print(json.dumps({'uid': os.getuid(), 'workspace': workspace.exists(), 'root_writable': root_writable}))",
                )
            )
            command = environment.build_process_command(
                ProcessRequest(
                    argv=("python", "-c", script),
                    timeout_seconds=30,
                ),
                container_name=run_id,
            )
            started_at = time.perf_counter()
            try:
                result = self._run(command, timeout=30)
                duration_ms = int((time.perf_counter() - started_at) * 1000)
            except subprocess.TimeoutExpired:
                return [
                    DoctorCheck(
                        "docker.isolation",
                        "fail",
                        int((time.perf_counter() - started_at) * 1000),
                        "Sandbox smoke test timed out",
                        "Inspect Docker Desktop responsiveness",
                        {"error_code": "docker_host_cli_timeout"},
                    )
                ]
            status = "pass" if result.returncode == 0 else "fail"
            isolation = DoctorCheck(
                "docker.isolation",
                status,
                duration_ms,
                result.stdout.strip() or result.stderr.strip() or "Sandbox smoke test completed",
                "Rebuild the sandbox image and verify Docker security options" if status == "fail" else "",
                {
                    "network": "none",
                    "read_only": "--read-only" in command,
                    "user": command[command.index("--user") + 1],
                    "project_root_mounted": str(self.project_root) in " ".join(command),
                },
            )
            cleanup = self._command_check(
                "docker.cleanup",
                [
                    "docker",
                    "ps",
                    "-a",
                    "--filter",
                    f"label=pico.run_id={run_id}",
                    "--format",
                    "{{.ID}}",
                ],
                "Remove the residual doctor container manually",
                expect_empty=True,
            )
            return [isolation, cleanup]

    def _cleanup_stale_check(self):
        started_at = time.perf_counter()
        try:
            removed = self.cleanup_stale_resources()
            return DoctorCheck(
                "docker.cleanup_stale",
                "pass",
                int((time.perf_counter() - started_at) * 1000),
                f"Removed {len(removed['containers'])} containers and {len(removed['volumes'])} volumes",
                metadata=removed,
            )
        except (OSError, RuntimeError, subprocess.SubprocessError) as error:
            return DoctorCheck(
                "docker.cleanup_stale",
                "fail",
                int((time.perf_counter() - started_at) * 1000),
                str(error),
                "Start Docker and retry stale cleanup",
            )

    def _command_check(self, check_id, command, remediation, *, expect_empty=False):
        started_at = time.perf_counter()
        try:
            result = self._run(command)
        except subprocess.TimeoutExpired:
            return DoctorCheck(
                check_id,
                "fail",
                int((time.perf_counter() - started_at) * 1000),
                "Docker host CLI timed out",
                remediation,
                {"error_code": "docker_host_cli_timeout"},
            )
        except OSError as error:
            return DoctorCheck(
                check_id,
                "fail",
                int((time.perf_counter() - started_at) * 1000),
                str(error),
                remediation,
            )
        output = result.stdout.strip() or result.stderr.strip()
        succeeded = result.returncode == 0 and (not expect_empty or not output)
        return DoctorCheck(
            check_id,
            "pass" if succeeded else "fail",
            int((time.perf_counter() - started_at) * 1000),
            output or ("No residual resources" if expect_empty else "Command succeeded"),
            "" if succeeded else remediation,
            {"exit_code": result.returncode},
        )

    def _run(self, command, *, timeout=None):
        return self.runner(
            command,
            cwd=self.project_root,
            capture_output=True,
            text=True,
            timeout=timeout or self.timeout_seconds,
            shell=False,
        )
