import json
import subprocess

from pico.cli import main
from pico.doctor import Doctor, DoctorCheck, DoctorReport


def test_local_doctor_checks_python_package_and_host_without_docker(tmp_path):
    calls = []
    report = Doctor(
        project_root=tmp_path,
        runner=lambda *args, **kwargs: calls.append((args, kwargs)),
    ).run(environment="local")

    assert report.status in {"pass", "warn"}
    assert [check.id for check in report.checks] == [
        "python.runtime",
        "python.package",
        "host.disk",
        "docker.skipped",
    ]
    assert calls == []


def test_docker_doctor_runs_cli_daemon_image_isolation_and_cleanup_checks(tmp_path):
    calls = []

    def runner(command, **kwargs):
        calls.append(command)
        if command[:2] == ["docker", "run"]:
            return subprocess.CompletedProcess(
                command,
                0,
                '{"uid": 1000, "workspace": true, "root_writable": false}\n',
                "",
            )
        if command[:3] == ["docker", "ps", "-a"]:
            return subprocess.CompletedProcess(command, 0, "", "")
        return subprocess.CompletedProcess(command, 0, "ok\n", "")

    report = Doctor(
        project_root=tmp_path,
        image="example/sandbox:test",
        runner=runner,
    ).run(environment="docker")

    checks = {check.id: check for check in report.checks}
    assert report.status == "pass"
    assert checks["docker.cli"].status == "pass"
    assert checks["docker.daemon"].status == "pass"
    assert checks["docker.image"].status == "pass"
    assert checks["docker.isolation"].metadata == {
        "network": "none",
        "read_only": True,
        "user": "1000:1000",
        "project_root_mounted": False,
    }
    assert checks["docker.cleanup"].status == "pass"
    smoke_command = next(command for command in calls if command[:2] == ["docker", "run"])
    assert "--read-only" in smoke_command
    assert smoke_command[smoke_command.index("--network") + 1] == "none"


def test_docker_doctor_classifies_host_cli_timeout(tmp_path):
    def runner(command, **kwargs):
        raise subprocess.TimeoutExpired(command, kwargs["timeout"])

    report = Doctor(project_root=tmp_path, runner=runner).run(environment="docker")

    cli = next(check for check in report.checks if check.id == "docker.cli")
    assert report.status == "fail"
    assert cli.metadata["error_code"] == "docker_host_cli_timeout"


def test_cleanup_stale_removes_only_expired_pico_labeled_resources(tmp_path):
    calls = []

    def runner(command, **kwargs):
        calls.append(command)
        if command[:3] == ["docker", "ps", "-a"]:
            return subprocess.CompletedProcess(command, 0, "old-container\nnew-container\n", "")
        if command[:3] == ["docker", "volume", "ls"]:
            return subprocess.CompletedProcess(command, 0, "old-volume\nnew-volume\n", "")
        if command[:2] == ["docker", "inspect"]:
            resource = command[-1]
            expires = 50 if resource == "old-container" else 150
            return subprocess.CompletedProcess(
                command,
                0,
                json.dumps({"pico.managed": "true", "pico.expires_at": str(expires)}),
                "",
            )
        if command[:3] == ["docker", "volume", "inspect"]:
            resource = command[-1]
            expires = 50 if resource == "old-volume" else 150
            return subprocess.CompletedProcess(
                command,
                0,
                json.dumps({"pico.managed": "true", "pico.expires_at": str(expires)}),
                "",
            )
        return subprocess.CompletedProcess(command, 0, "", "")

    removed = Doctor(
        project_root=tmp_path,
        runner=runner,
        now_provider=lambda: 100,
    ).cleanup_stale_resources()

    assert removed == {
        "containers": ["old-container"],
        "volumes": ["old-volume"],
    }
    assert ["docker", "rm", "-f", "new-container"] not in calls
    assert ["docker", "volume", "rm", "-f", "new-volume"] not in calls


def test_doctor_cli_json_does_not_initialize_model(tmp_path, monkeypatch, capsys):
    report = DoctorReport(
        "pass",
        (DoctorCheck("python.runtime", "pass", 0, "ok"),),
    )
    monkeypatch.setattr("pico.doctor.Doctor.run", lambda self, **kwargs: report)

    exit_code = main(["doctor", "--cwd", str(tmp_path), "--json"])

    payload = json.loads(capsys.readouterr().out)
    assert exit_code == 0
    assert payload["status"] == "pass"
    assert payload["checks"][0]["id"] == "python.runtime"
