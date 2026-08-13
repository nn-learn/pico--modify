import hashlib
import json

import pytest

from pico.policy import (
    BUILTIN_POLICY_VERSION,
    PolicyConfigError,
    PolicyEffect,
    PolicyEngine,
    PolicyMatcher,
    PolicyRequest,
    PolicyRule,
    RiskLevel,
    build_builtin_rules,
    build_policy_request,
    load_project_policy,
)


def request(command="pytest -q", *, read_only=False, network=False):
    return PolicyRequest(
        request_id="req-1",
        tool_name="run_shell",
        operation="execute",
        command=command,
        paths=(),
        environment="local",
        network_requested=network,
        read_only=read_only,
        metadata={},
    )


def rule(rule_id, effect, *, mandatory=False, priority=0, command_regex=None):
    return PolicyRule(
        rule_id=rule_id,
        effect=effect,
        risk_level=RiskLevel.CRITICAL if effect == PolicyEffect.DENY else RiskLevel.HIGH,
        reason=rule_id,
        priority=priority,
        mandatory=mandatory,
        match=PolicyMatcher(command_regex=command_regex),
    )


def test_builtin_hard_deny_beats_project_allow():
    engine = PolicyEngine(
        builtin_rules=(
            rule("builtin.destroy", PolicyEffect.DENY, mandatory=True, command_regex=r"rm\s+-rf\s+/"),
        ),
        project_rules=(
            rule("project.allow-all", PolicyEffect.ALLOW, priority=999, command_regex=r".*"),
        ),
    )

    decision = engine.evaluate(request("rm -rf /"), legacy_risky=True)

    assert decision.effect == PolicyEffect.DENY
    assert decision.rule_id == "builtin.destroy"
    assert decision.overridable is False
    assert decision.decision_id == "req-1:builtin.destroy"


def test_project_deny_beats_builtin_mandatory_ask():
    engine = PolicyEngine(
        builtin_rules=(
            rule("builtin.network", PolicyEffect.ASK, mandatory=True, command_regex=r"curl"),
        ),
        project_rules=(
            rule("project.no-downloads", PolicyEffect.DENY, command_regex=r"curl"),
        ),
    )

    decision = engine.evaluate(request("curl https://example.com"), legacy_risky=True)

    assert decision.effect == PolicyEffect.DENY
    assert decision.rule_id == "project.no-downloads"


def test_mandatory_ask_beats_project_allow():
    engine = PolicyEngine(
        builtin_rules=(
            rule("builtin.network", PolicyEffect.ASK, mandatory=True, command_regex=r"curl"),
        ),
        project_rules=(
            rule("project.allow-curl", PolicyEffect.ALLOW, priority=999, command_regex=r"curl"),
        ),
    )

    decision = engine.evaluate(request("curl https://example.com"), legacy_risky=True)

    assert decision.effect == PolicyEffect.ASK
    assert decision.rule_id == "builtin.network"
    assert decision.overridable is True


def test_legacy_risky_fallback_is_preserved():
    engine = PolicyEngine()

    assert engine.evaluate(request(), legacy_risky=False).effect == PolicyEffect.ALLOW
    assert engine.evaluate(request(), legacy_risky=True).effect == PolicyEffect.ASK


def test_missing_policy_uses_canonical_empty_fingerprint(tmp_path):
    loaded = load_project_policy(tmp_path / ".pico" / "policy.json")
    canonical = json.dumps(
        {"rules": [], "version": 1},
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")

    assert loaded.rules == ()
    assert loaded.fingerprint == hashlib.sha256(canonical).hexdigest()
    assert BUILTIN_POLICY_VERSION == "pico-policy-v1"


def test_invalid_project_policy_reports_source_path(tmp_path):
    path = tmp_path / ".pico" / "policy.json"
    path.parent.mkdir()
    path.write_text('{"version": 1, "rules": [{"id": "broken"}]}', encoding="utf-8")

    with pytest.raises(PolicyConfigError, match=r"policy\.json.*effect"):
        load_project_policy(path)


def test_duplicate_rule_ids_are_rejected(tmp_path):
    path = tmp_path / "policy.json"
    path.write_text(
        json.dumps(
            {
                "version": 1,
                "rules": [
                    {"id": "same", "effect": "allow", "match": {}},
                    {"id": "same", "effect": "deny", "match": {}},
                ],
            }
        ),
        encoding="utf-8",
    )

    with pytest.raises(PolicyConfigError, match="duplicate rule id"):
        load_project_policy(path)


@pytest.mark.parametrize(
    ("command", "expected_effect"),
    [
        ("pytest -q", PolicyEffect.ALLOW),
        ("uv run pytest -q", PolicyEffect.ALLOW),
        ("pip install requests", PolicyEffect.ASK),
        ("uv add requests", PolicyEffect.ASK),
        ("rm -rf /", PolicyEffect.DENY),
        ("rm -r /", PolicyEffect.DENY),
        ("format C:", PolicyEffect.DENY),
        ("shutdown /s", PolicyEffect.DENY),
    ],
)
def test_builtin_shell_classification(command, expected_effect):
    engine = PolicyEngine(builtin_rules=build_builtin_rules(".pico/policy.json"))
    decision = engine.evaluate(request(command), legacy_risky=True)
    assert decision.effect == expected_effect


def test_network_request_is_mandatory_ask():
    policy_request = build_policy_request(
        request_id="req-net",
        tool_name="run_shell",
        args={"command": "python download.py", "network": True},
        environment="docker",
        read_only=False,
    )
    engine = PolicyEngine(
        builtin_rules=build_builtin_rules(".pico/policy.json"),
        project_rules=(
            rule("project.allow-all", PolicyEffect.ALLOW, priority=999, command_regex=r".*"),
        ),
    )

    decision = engine.evaluate(policy_request, legacy_risky=True)

    assert decision.effect == PolicyEffect.ASK


def test_structured_safe_test_process_is_builtin_allow(tmp_path):
    engine = PolicyEngine.from_project(tmp_path / "missing-policy.json")
    policy_request = build_policy_request(
        request_id="req-process",
        tool_name="run_process",
        args={"argv": ["python", "-m", "pytest", "-q"], "network": False},
        environment="docker",
        read_only=False,
    )

    decision = engine.evaluate(policy_request, legacy_risky=True)

    assert decision.effect == PolicyEffect.ALLOW
    assert decision.rule_id == "builtin.safe.process"


def test_policy_v2_matches_capability_and_executable(tmp_path):
    policy_path = tmp_path / "policy.json"
    policy_path.write_text(
        """{
          "version": 2,
          "rules": [{
            "id": "project.python-tests",
            "effect": "allow",
            "match": {
              "capability": "process.execute",
              "executable": "python",
              "argv_prefix": ["python", "-m", "pytest"]
            }
          }]
        }""",
        encoding="utf-8",
    )
    engine = PolicyEngine.from_project(policy_path)
    policy_request = build_policy_request(
        request_id="req-capability",
        tool_name="run_process",
        args={"argv": ["python", "-m", "pytest", "tests"]},
        environment="docker",
        read_only=False,
        capabilities=("process.execute",),
    )

    decision = engine.evaluate(policy_request, legacy_risky=True)

    assert decision.effect == PolicyEffect.ALLOW
    assert decision.rule_id == "project.python-tests"


@pytest.mark.parametrize(
    ("command", "expected_effect", "expected_rule_id"),
    [
        ("pytest -q; rm -rf /", PolicyEffect.DENY, "builtin.system.destroy"),
        ("pytest -q && pip install x", PolicyEffect.ASK, "builtin.package.install"),
        ("rm -rf /; echo done", PolicyEffect.DENY, "builtin.system.destroy"),
        ("rm -rf /./", PolicyEffect.DENY, "builtin.system.destroy"),
        ("format C: /q", PolicyEffect.DENY, "builtin.system.destroy"),
    ],
)
def test_builtin_shell_rules_handle_compound_and_destructive_commands(
    command, expected_effect, expected_rule_id
):
    engine = PolicyEngine(builtin_rules=build_builtin_rules(".pico/policy.json"))

    decision = engine.evaluate(request(command), legacy_risky=True)

    assert decision.effect == expected_effect
    assert decision.rule_id == expected_rule_id


def test_shutdown_cancel_still_hits_conservative_raw_hard_deny():
    engine = PolicyEngine(builtin_rules=build_builtin_rules(".pico/policy.json"))

    decision = engine.evaluate(request("shutdown /a"), legacy_risky=True)

    assert decision.effect == PolicyEffect.DENY
    assert decision.rule_id == "builtin.system.destroy"


def test_float_policy_version_is_rejected(tmp_path):
    path = tmp_path / "policy.json"
    path.write_text('{"version": 1.0, "rules": []}', encoding="utf-8")

    with pytest.raises(PolicyConfigError, match="version must be 1"):
        load_project_policy(path)


def test_read_only_request_is_denied_before_matching_rules():
    policy_request = build_policy_request(
        request_id="req-read-only",
        tool_name="write_file",
        args={},
        environment="docker",
        read_only=True,
    )

    decision = PolicyEngine().evaluate(policy_request)

    assert decision.effect == PolicyEffect.DENY
    assert decision.rule_id == "builtin.read-only"
    assert decision.overridable is False


def test_active_policy_write_requires_approval():
    policy_request = build_policy_request(
        request_id="req-policy-write",
        tool_name="write_file",
        args={},
        environment="docker",
        read_only=False,
        paths=(".pico\\policy.json",),
    )
    engine = PolicyEngine(builtin_rules=build_builtin_rules(".pico/policy.json"))

    decision = engine.evaluate(policy_request)

    assert decision.effect == PolicyEffect.ASK
    assert decision.rule_id == "builtin.active-policy.write"


def test_describe_returns_project_policy_identity(tmp_path):
    path = tmp_path / "policy.json"
    engine = PolicyEngine.from_project(path)
    loaded = load_project_policy(path)

    assert engine.describe() == {
        "builtin_version": BUILTIN_POLICY_VERSION,
        "project_policy_path": str(path),
        "project_policy_fingerprint": loaded.fingerprint,
    }


@pytest.mark.parametrize("network_value", ["true", 1, None])
def test_non_boolean_network_argument_is_not_requested(network_value):
    policy_request = build_policy_request(
        request_id="req-network",
        tool_name="run_shell",
        args={"network": network_value},
        environment="docker",
        read_only=False,
    )

    assert policy_request.network_requested is False


@pytest.mark.parametrize(
    ("command", "expected_effect", "expected_rule_id"),
    [
        ("pytest -q & rm -rf /", PolicyEffect.DENY, "builtin.system.destroy"),
        ("pytest -q\npip install x", PolicyEffect.ASK, "builtin.package.install"),
        ("pytest $(rm -rf /)", PolicyEffect.DENY, "builtin.system.destroy"),
        ("pytest `pip install x`", PolicyEffect.ASK, "builtin.package.install"),
    ],
)
def test_builtin_classifiers_handle_additional_shell_execution_forms(
    command, expected_effect, expected_rule_id
):
    engine = PolicyEngine(builtin_rules=build_builtin_rules(".pico/policy.json"))

    decision = engine.evaluate(request(command), legacy_risky=True)

    assert decision.effect == expected_effect
    assert decision.rule_id == expected_rule_id


@pytest.mark.parametrize("command", ["pytest $(rm -rf /)", "pytest `pip install x`"])
def test_safe_tests_never_allow_command_substitution(command):
    engine = PolicyEngine(builtin_rules=build_builtin_rules(".pico/policy.json"))

    decision = engine.evaluate(request(command), legacy_risky=True)

    assert decision.effect != PolicyEffect.ALLOW


def test_shutdown_cancel_followed_by_another_segment_is_still_hard_denied():
    engine = PolicyEngine(builtin_rules=build_builtin_rules(".pico/policy.json"))

    decision = engine.evaluate(request("shutdown /a; echo ok"), legacy_risky=True)

    assert decision.effect == PolicyEffect.DENY
    assert decision.rule_id == "builtin.system.destroy"


@pytest.mark.parametrize("command", ["shutdown -h now", "shutdown -r now", "shutdown.exe /s"])
def test_destructive_shutdown_forms_are_hard_denied(command):
    engine = PolicyEngine(builtin_rules=build_builtin_rules(".pico/policy.json"))

    decision = engine.evaluate(request(command), legacy_risky=True)

    assert decision.effect == PolicyEffect.DENY
    assert decision.rule_id == "builtin.system.destroy"


@pytest.mark.parametrize(
    "command",
    [
        "Restart-Computer",
        "restart-computer -Force",
        "STOP-COMPUTER",
        "poweroff",
        "POWEROFF.EXE",
        "halt",
        "Halt.Exe",
        "systemctl poweroff",
        "SYSTEMCTL.EXE POWEROFF",
    ],
)
def test_canonical_host_shutdown_forms_are_non_overridable_hard_denies(command):
    engine = PolicyEngine(
        builtin_rules=build_builtin_rules(".pico/policy.json"),
        project_rules=(
            rule("project.allow-all", PolicyEffect.ALLOW, priority=999, command_regex=r".*"),
        ),
    )

    decision = engine.evaluate(request(command), legacy_risky=False)

    assert decision.effect == PolicyEffect.DENY
    assert decision.rule_id == "builtin.system.destroy"
    assert decision.overridable is False


@pytest.mark.parametrize(
    "command",
    [
        "python tools/restart-computer-helper.py",
        "echo stop-computer-policy",
        "cat docs/poweroff-notes.txt",
        "echo halt_reason",
        "echo systemctl-poweroff",
    ],
)
def test_host_shutdown_words_embedded_in_paths_and_identifiers_are_not_hard_denied(command):
    engine = PolicyEngine(builtin_rules=build_builtin_rules(".pico/policy.json"))

    decision = engine.evaluate(request(command), legacy_risky=True)

    assert decision.effect == PolicyEffect.ASK
    assert decision.rule_id != "builtin.system.destroy"


@pytest.mark.parametrize(
    "command",
    [
        "curl https://example.com/archive.tgz",
        "wget https://example.com/archive.tgz",
        "Invoke-WebRequest https://example.com/archive.tgz",
        "iwr https://example.com/archive.tgz",
        "Invoke-RestMethod https://example.com/api",
        "irm https://example.com/api",
        "scp artifact.tgz host:/tmp/",
        "rsync -a dist/ host:/tmp/dist/",
        "git clone https://example.com/project.git",
        "git pull origin main",
        "git fetch --all",
        "git push origin main",
        "git -c protocol.version=2 fetch origin",
        'powershell.exe -Command "Invoke-WebRequest https://example.com/archive.tgz"',
    ],
)
def test_remote_capable_commands_are_mandatory_ask_despite_project_allow(command):
    engine = PolicyEngine(
        builtin_rules=build_builtin_rules(".pico/policy.json"),
        project_rules=(
            rule("project.allow-all", PolicyEffect.ALLOW, priority=999, command_regex=r".*"),
        ),
    )

    decision = engine.evaluate(request(command), legacy_risky=True)

    assert decision.effect == PolicyEffect.ASK
    assert decision.rule_id != "project.allow-all"


@pytest.mark.parametrize(
    "command",
    [
        "alembic upgrade head",
        "python -m alembic upgrade head",
        "python manage.py migrate",
        "./manage.py migrate",
        "prisma migrate deploy",
        "bundle exec rails db:migrate",
    ],
)
def test_database_migrations_are_mandatory_ask_despite_project_allow(command):
    engine = PolicyEngine(
        builtin_rules=build_builtin_rules(".pico/policy.json"),
        project_rules=(
            rule("project.allow-all", PolicyEffect.ALLOW, priority=999, command_regex=r".*"),
        ),
    )

    decision = engine.evaluate(request(command), legacy_risky=True)

    assert decision.effect == PolicyEffect.ASK
    assert decision.rule_id != "project.allow-all"


@pytest.mark.parametrize(
    "command",
    [
        "rm -rf build",
        "Remove-Item build -Recurse -Force",
        "del /s /q build\\*",
        "rmdir /s /q build",
        "git clean -fdx",
        "git clean --force -d",
    ],
)
def test_broad_recursive_cleanup_is_mandatory_ask_despite_project_allow(command):
    engine = PolicyEngine(
        builtin_rules=build_builtin_rules(".pico/policy.json"),
        project_rules=(
            rule("project.allow-all", PolicyEffect.ALLOW, priority=999, command_regex=r".*"),
        ),
    )

    decision = engine.evaluate(request(command), legacy_risky=True)

    assert decision.effect == PolicyEffect.ASK
    assert decision.rule_id != "project.allow-all"


@pytest.mark.parametrize(
    "path",
    [
        ".env",
        ".env.local",
        "config/service.pem",
        "config/deploy.key",
        "config/database-credentials.json",
        "config/app-secret.yaml",
        ".ssh/id_ed25519",
        ".netrc",
        ".npmrc",
        ".pypirc",
        ".aws/credentials",
        ".SSH/ID_ED25519",
        ".NPMRC",
        ".AWS/CREDENTIALS",
    ],
)
def test_credential_like_writes_are_mandatory_ask_despite_project_allow(path):
    policy_request = build_policy_request(
        request_id="req-secret-write",
        tool_name="write_file",
        args={},
        environment="local",
        read_only=False,
        paths=(path,),
    )
    engine = PolicyEngine(
        builtin_rules=build_builtin_rules(".pico/policy.json"),
        project_rules=(
            PolicyRule(
                rule_id="project.allow-writes",
                effect=PolicyEffect.ALLOW,
                risk_level=RiskLevel.LOW,
                reason="project allow",
                priority=999,
                mandatory=False,
                match=PolicyMatcher(operation="write", path_globs=("**/*",)),
            ),
        ),
    )

    decision = engine.evaluate(policy_request, legacy_risky=True)

    assert decision.effect == PolicyEffect.ASK
    assert decision.rule_id == "builtin.credential.write"


@pytest.mark.parametrize(
    "command",
    [
        "mkfs.ext4 /dev/sda1",
        "newfs /dev/ada0p1",
        "diskpart /s layout.txt",
        "Format-Volume -DriveLetter C",
        "Clear-Disk -Number 0 -RemoveData",
        "Initialize-Disk -Number 0",
        "Remove-Item C:\\ -Recurse -Force",
        'powershell.exe -Command "Format-Volume -DriveLetter C"',
        'pwsh -Command "Remove-Item -Recurse C:\\"',
        "Remove-Item C:\\* -Recurse -Force",
        "rmdir /s /q C:\\",
        "del /s /q C:\\*",
        "rm -rf /*",
        ":(){ :|:& };:",
        "docker run --privileged alpine",
        "docker --context default run --privileged alpine",
        "docker --context default run --network host alpine",
        "docker --context default run -v /var/run/docker.sock:/sock alpine",
        "docker --context default run -v /:/host alpine",
        "docker run --network host alpine",
        "docker run --net=host alpine",
        "docker run -v /var/run/docker.sock:/var/run/docker.sock alpine",
        "docker run -v //./pipe/docker_engine://./pipe/docker_engine windows",
        "docker run -v \\\\.\\pipe\\docker_engine:\\\\.\\pipe\\docker_engine windows",
        "docker run -v /:/host alpine",
        "docker run -v C:\\:/host windows",
        "docker run --mount type=bind,source=/,target=/host alpine",
    ],
)
def test_common_system_and_docker_escape_forms_are_hard_denied(command):
    engine = PolicyEngine(
        builtin_rules=build_builtin_rules(".pico/policy.json"),
        project_rules=(
            rule("project.allow-all", PolicyEffect.ALLOW, priority=999, command_regex=r".*"),
        ),
    )

    decision = engine.evaluate(request(command), legacy_risky=True)

    assert decision.effect == PolicyEffect.DENY
    assert decision.rule_id in {"builtin.system.destroy", "builtin.docker.escape"}
    assert decision.overridable is False


@pytest.mark.parametrize(
    "command",
    [
        "echo curl",
        'echo "download later with curl"',
    ],
)
def test_non_catastrophic_command_text_stays_at_mandatory_ask(command):
    engine = PolicyEngine(builtin_rules=build_builtin_rules(".pico/policy.json"))

    decision = engine.evaluate(request(command), legacy_risky=True)

    assert decision.effect == PolicyEffect.ASK


def test_raw_hard_deny_markers_apply_inside_suspicious_quoted_text():
    engine = PolicyEngine(builtin_rules=build_builtin_rules(".pico/policy.json"))

    decision = engine.evaluate(
        request('echo "note; mkfs.ext4 /dev/x"'),
        legacy_risky=True,
    )

    assert decision.effect == PolicyEffect.DENY
    assert decision.rule_id == "builtin.system.destroy"


def test_docker_raw_marker_denies_suspicious_container_command_arguments():
    engine = PolicyEngine(builtin_rules=build_builtin_rules(".pico/policy.json"))

    decision = engine.evaluate(
        request("docker run alpine echo --privileged"),
        legacy_risky=True,
    )

    assert decision.effect == PolicyEffect.DENY
    assert decision.rule_id == "builtin.docker.escape"


@pytest.mark.parametrize(
    "path_glob",
    [
        "",
        "src/\x00*.py",
        "/etc/*",
        r"C:\temp\*",
        "C:temp/*",
        "src/../secrets/*",
        "src/[abc.py",
        "src/abc].py",
        "src/[].py",
    ],
)
def test_invalid_project_path_globs_are_rejected_with_source_context(tmp_path, path_glob):
    policy_path = tmp_path / "policy.json"
    policy_path.write_text(
        json.dumps(
            {
                "version": 1,
                "rules": [
                    {
                        "id": "invalid-path",
                        "effect": "deny",
                        "match": {"path_glob": path_glob},
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    with pytest.raises(PolicyConfigError) as caught:
        load_project_policy(policy_path)

    assert str(policy_path) in str(caught.value)
    assert "path_glob" in str(caught.value)


def test_valid_workspace_relative_project_path_globs_are_preserved(tmp_path):
    policy_path = tmp_path / "policy.json"
    path_globs = ["src/**/*.py", ".env", ".pico/policy.json", "src/[ab]*.py"]
    policy_path.write_text(
        json.dumps(
            {
                "version": 1,
                "rules": [
                    {
                        "id": "valid-paths",
                        "effect": "ask",
                        "match": {"path_glob": path_globs},
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    loaded = load_project_policy(policy_path)

    assert loaded.rules[0].match.path_globs == tuple(path_globs)


@pytest.mark.parametrize("path", ["src/a.py", "src/pkg/deep/a.py"])
def test_double_star_workspace_glob_matches_zero_or_more_segments(path):
    matcher = PolicyMatcher(path_globs=("src/**/*.py",))
    policy_request = build_policy_request(
        request_id="req-glob",
        tool_name="write_file",
        args={},
        environment="local",
        read_only=False,
        paths=(path,),
    )

    assert matcher.matches(policy_request) is True


def test_literal_bracket_workspace_glob_is_valid_and_matches(tmp_path):
    policy_path = tmp_path / "policy.json"
    policy_path.write_text(
        json.dumps(
            {
                "version": 1,
                "rules": [
                    {
                        "id": "literal-brackets",
                        "effect": "ask",
                        "match": {"path_glob": "docs/[[]draft[]].md"},
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    loaded = load_project_policy(policy_path)
    policy_request = build_policy_request(
        request_id="req-brackets",
        tool_name="write_file",
        args={},
        environment="local",
        read_only=False,
        paths=("docs/[draft].md",),
    )

    assert loaded.rules[0].match.matches(policy_request) is True


def test_explicit_none_active_policy_path_keeps_loaded_path_fallback(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    policy_path = tmp_path / ".pico" / "policy.json"
    policy_path.parent.mkdir()
    policy_path.write_text(
        json.dumps(
            {
                "version": 1,
                "rules": [
                    {
                        "id": "project.allow-policy-write",
                        "effect": "allow",
                        "priority": 999,
                        "match": {
                            "operation": "write",
                            "path_glob": ".pico/policy.json",
                        },
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    engine = PolicyEngine.from_project(
        ".pico/policy.json",
        active_policy_path=None,
    )
    policy_request = build_policy_request(
        request_id="req-explicit-none",
        tool_name="write_file",
        args={},
        environment="local",
        read_only=False,
        paths=(".pico/policy.json",),
    )

    decision = engine.evaluate(policy_request, legacy_risky=True)

    assert decision.effect == PolicyEffect.ASK
    assert decision.rule_id == "builtin.active-policy.write"


@pytest.mark.parametrize(
    "command",
    [
        "sudo custom-shell-tool --opaque",
        "python -X dev -m alembic upgrade head",
        "git --exec-path=/tmp/git fetch origin",
        'cmd /c "unknown-mutator --all"',
    ],
)
def test_unknown_or_option_heavy_shell_commands_are_mandatory_ask_despite_project_allow(command):
    engine = PolicyEngine(
        builtin_rules=build_builtin_rules(".pico/policy.json"),
        project_rules=(
            rule("project.allow-all", PolicyEffect.ALLOW, priority=999, command_regex=r".*"),
        ),
    )

    decision = engine.evaluate(request(command), legacy_risky=False)

    assert decision.effect == PolicyEffect.ASK
    assert decision.rule_id != "project.allow-all"


@pytest.mark.parametrize(
    "command",
    [
        "pytest -q",
        "uv run pytest -q",
        "ruff check .",
        "ruff check pico tests",
        "ruff.exe check .",
        "uv run ruff check .",
        "uv.exe run ruff.exe check .",
        "ruff format --check .",
        "uv run ruff format --check pico tests",
    ],
)
def test_strict_safe_test_and_lint_commands_remain_direct_allow(command):
    engine = PolicyEngine(builtin_rules=build_builtin_rules(".pico/policy.json"))

    decision = engine.evaluate(request(command), legacy_risky=True)

    assert decision.effect == PolicyEffect.ALLOW


@pytest.mark.parametrize(
    "command",
    [
        "ruff check --fix .",
        "uv run ruff check --fix-only .",
        "ruff check --unsafe-fixes .",
        "ruff check --diff .",
        "ruff check --add-noqa .",
        "ruff check --add-ignore .",
        "ruff check --output-file report.txt .",
        "ruff format .",
        "uv run ruff format pico",
        "ruff format /",
        "ruff check /tmp/project",
        r"ruff check C:\outside\project",
        r"uv run ruff check \\server\share\project",
        "ruff format --check /tmp/project",
        "ruff check ../outside",
        "ruff check .; echo composed",
        "uv run ruff check . && echo composed",
    ],
)
def test_mutating_or_non_workspace_ruff_commands_require_mandatory_ask(command):
    engine = PolicyEngine(
        builtin_rules=build_builtin_rules(".pico/policy.json"),
        project_rules=(
            rule("project.allow-all", PolicyEffect.ALLOW, priority=999, command_regex=r".*"),
        ),
    )

    decision = engine.evaluate(request(command), legacy_risky=False)

    assert decision.effect == PolicyEffect.ASK
    assert decision.rule_id == "builtin.shell.catch-all"


@pytest.mark.parametrize(
    "command",
    [
        r"C:\outside\ruff.exe check .",
        "/tmp/ruff check .",
        r"..\tools\ruff.exe check .",
        r"\\server\share\ruff.exe check .",
        "./ruff check .",
        "tools/ruff check .",
        r"C:\outside\uv.exe run ruff check .",
        "/tmp/uv run ruff check .",
        r"..\tools\uv.exe run ruff check .",
        r"\\server\share\uv.exe run ruff check .",
        "./uv run ruff check .",
        "tools/uv run ruff check .",
        r"uv run C:\outside\ruff.exe check .",
        "uv run /tmp/ruff check .",
        r"uv.exe run ..\tools\ruff.exe check .",
        r"uv run \\server\share\ruff.exe check .",
        "uv run ./ruff check .",
        "uv run tools/ruff check .",
    ],
)
def test_path_qualified_ruff_executables_and_uv_wrappers_require_mandatory_ask(command):
    engine = PolicyEngine(
        builtin_rules=build_builtin_rules(".pico/policy.json"),
        project_rules=(
            rule("project.allow-all", PolicyEffect.ALLOW, priority=999, command_regex=r".*"),
        ),
    )

    decision = engine.evaluate(request(command), legacy_risky=False)

    assert decision.effect == PolicyEffect.ASK
    assert decision.rule_id == "builtin.shell.catch-all"


@pytest.mark.parametrize(
    "command",
    [
        "sudo mkfs.xfs /dev/x",
        'bash -lc "shutdown -h now"',
        'cmd /c "format.com C: /q"',
        "powershell.exe -EncodedCommand RgBvAHIAbQBhAHQALQBWAG8AbAB1AG0AZQA=",
        "sudo rm --recursive --force /",
        'echo "docker --context hidden run --privileged alpine"',
        "sudo docker --context default container run --privileged alpine",
        "docker compose run --network=host app",
        "docker anything -v /:/host alpine",
        "docker anything -v /var/run/docker.sock:/sock alpine",
    ],
)
def test_raw_catastrophic_and_docker_markers_are_hard_denied_through_wrappers(command):
    engine = PolicyEngine(
        builtin_rules=build_builtin_rules(".pico/policy.json"),
        project_rules=(
            rule("project.allow-all", PolicyEffect.ALLOW, priority=999, command_regex=r".*"),
        ),
    )

    decision = engine.evaluate(request(command), legacy_risky=False)

    assert decision.effect == PolicyEffect.DENY
    assert decision.overridable is False


@pytest.mark.parametrize(
    ("pattern", "relative_path"),
    [
        ("/workspace/.pico/policy.json", "workspace/.pico/policy.json"),
        ("C:/workspace/policy.json", "C:/workspace/policy.json"),
        (r"\\server\share\policy.json", "server/share/policy.json"),
    ],
)
def test_absolute_drive_and_unc_globs_never_match_workspace_relative_paths(pattern, relative_path):
    matcher = PolicyMatcher(path_globs=(pattern,))
    policy_request = build_policy_request(
        request_id="req-absolute-glob",
        tool_name="write_file",
        args={},
        environment="local",
        read_only=False,
        paths=(relative_path,),
    )

    assert matcher.matches(policy_request) is False


@pytest.mark.parametrize(
    "command",
    [
        "rm -rf --no-preserve-root ///",
        "rm -rf /./",
        "rm -rf /././",
        "sudo docker run -v /./:/host alpine",
        "sudo docker run --mount type=bind,source=/./,target=/host alpine",
        'sudo docker --context default run --network "host" alpine',
        "sudo docker --context default run --network 'host' alpine",
        'bash -lc "docker run --net \'host\' alpine"',
        "cmd /c \"docker run --net 'host' alpine\"",
    ],
)
def test_canonical_root_spellings_and_quoted_host_network_are_hard_denied(command):
    engine = PolicyEngine(
        builtin_rules=build_builtin_rules(".pico/policy.json"),
        project_rules=(
            rule("project.allow-all", PolicyEffect.ALLOW, priority=999, command_regex=r".*"),
        ),
    )

    decision = engine.evaluate(request(command), legacy_risky=False)

    assert decision.effect == PolicyEffect.DENY
    assert decision.overridable is False


@pytest.mark.parametrize(
    "command",
    [
        "rm -rf /tmp",
        "rm -rf /var/cache",
        "docker run -v /var:/host alpine",
        "docker run --mount type=bind,source=/tmp,target=/host alpine",
        "docker run --network bridge alpine",
    ],
)
def test_ordinary_absolute_subpaths_do_not_match_host_root_hard_deny(command):
    engine = PolicyEngine(builtin_rules=build_builtin_rules(".pico/policy.json"))

    decision = engine.evaluate(request(command), legacy_risky=True)

    assert decision.effect == PolicyEffect.ASK
