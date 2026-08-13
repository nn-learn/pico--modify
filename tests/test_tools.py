from pathlib import Path

import pytest

from pico.environment import LocalEnvironment, ProcessResult
from pico.tool_context import ToolContext
from pico.tools import (
    BASE_TOOL_SPECS,
    ToolOutput,
    build_tool_registry,
    tool_delegate,
    tool_example,
    tool_read_file,
    tool_run_process,
    tool_run_shell,
    tool_search,
    tool_write_file,
    validate_tool,
)


def test_tool_context_supports_file_tools_without_full_pico(tmp_path):
    (tmp_path / "sample.txt").write_text("alpha\n", encoding="utf-8")
    context = ToolContext(
        root=tmp_path,
        path_resolver=lambda raw_path: (tmp_path / raw_path).resolve(),
        shell_env_provider=lambda: {"PWD": str(tmp_path)},
        depth=0,
        max_depth=1,
        spawn_delegate=lambda args: "unused",
    )

    result = tool_read_file(context, {"path": "sample.txt", "start": 1, "end": 1})

    assert "# sample.txt" in result
    assert "alpha" in result


def test_tool_context_keeps_six_argument_positional_compatibility(tmp_path):
    context = ToolContext(
        tmp_path,
        lambda raw_path: (tmp_path / raw_path).resolve(),
        lambda: {"PWD": str(tmp_path)},
        0,
        1,
        lambda args: "unused",
    )

    assert isinstance(context.environment, LocalEnvironment)


def test_delegate_uses_context_spawn_without_runtime_import(tmp_path):
    calls = []
    context = ToolContext(
        root=tmp_path,
        path_resolver=lambda raw_path: Path(tmp_path / raw_path),
        shell_env_provider=lambda: {"PWD": str(tmp_path)},
        depth=0,
        max_depth=1,
        spawn_delegate=lambda args: calls.append(args) or "delegate_result:\nDone",
    )

    result = tool_delegate(context, {"task": "inspect README.md", "max_steps": 2})

    assert result == "delegate_result:\nDone"
    assert calls == [{"task": "inspect README.md", "max_steps": 2}]


def test_build_tool_registry_binds_runners_to_tool_context(tmp_path):
    context = ToolContext(
        root=tmp_path,
        path_resolver=lambda raw_path: Path(tmp_path / raw_path),
        shell_env_provider=lambda: {"PWD": str(tmp_path)},
        depth=1,
        max_depth=1,
        spawn_delegate=lambda args: "unused",
    )

    tools = build_tool_registry(context)

    assert "read_file" in tools
    assert "delegate" not in tools


def test_run_shell_routes_execution_through_injected_environment(tmp_path):
    calls = []

    class RecordingEnvironment:
        def execute(self, command, timeout=30):
            calls.append((command, timeout))
            return ProcessResult(command, 0, "from environment\n", "", 4)

    context = ToolContext(
        root=tmp_path,
        path_resolver=lambda raw_path: Path(tmp_path / raw_path),
        shell_env_provider=lambda: {"PWD": str(tmp_path)},
        depth=0,
        max_depth=1,
        spawn_delegate=lambda args: "unused",
        environment=RecordingEnvironment(),
    )

    result = tool_run_shell(context, {"command": "echo ignored", "timeout": 9})

    assert calls == [("echo ignored", 9)]
    assert "from environment" in result


def test_run_process_routes_structured_request_through_environment(tmp_path):
    calls = []

    class RecordingEnvironment:
        def execute_process(self, request):
            calls.append(request)
            return ProcessResult(request.argv, 0, "structured\n", "", 4)

    context = ToolContext(
        root=tmp_path,
        path_resolver=lambda raw_path: Path(tmp_path / raw_path),
        shell_env_provider=lambda: {"PWD": str(tmp_path)},
        depth=0,
        max_depth=1,
        spawn_delegate=lambda args: "unused",
        environment=RecordingEnvironment(),
    )

    result = tool_run_process(
        context,
        {"argv": ["python", "-m", "pytest", "-q"], "timeout": 15},
    )

    assert calls[0].argv == ("python", "-m", "pytest", "-q")
    assert calls[0].timeout_seconds == 15
    assert "structured" in result


def test_run_process_schema_prefers_argv_over_shell_command():
    assert BASE_TOOL_SPECS["run_process"]["schema"]["argv"] == "list[str]"
    assert "command" not in BASE_TOOL_SPECS["run_process"]["schema"]


def test_tool_context_execute_shell_falls_back_to_legacy_execute(tmp_path):
    calls = []

    class LegacyEnvironment:
        def execute(self, command, timeout=30):
            calls.append((command, timeout))
            return ProcessResult(command, 0, "ok\n", "", 4)

    context = ToolContext(
        root=tmp_path,
        path_resolver=lambda raw_path: Path(tmp_path / raw_path),
        shell_env_provider=lambda: {},
        depth=0,
        max_depth=1,
        spawn_delegate=lambda args: "unused",
        environment=LegacyEnvironment(),
    )

    result = context.execute_shell("echo ok", timeout=20)

    assert result.exit_code == 0
    assert calls == [("echo ok", 20)]


def test_tool_context_rejects_network_for_legacy_environment(tmp_path):
    class LegacyEnvironment:
        def execute(self, command, timeout=30):
            return ProcessResult(command, 0, "unexpected\n", "", 4)

    context = ToolContext(
        root=tmp_path,
        path_resolver=lambda raw_path: Path(tmp_path / raw_path),
        shell_env_provider=lambda: {},
        depth=0,
        max_depth=1,
        spawn_delegate=lambda args: "unused",
        environment=LegacyEnvironment(),
    )

    with pytest.raises(RuntimeError, match="network"):
        context.execute_shell("python download.py", network=True)


@pytest.mark.parametrize("network", [0, 1, "false", None])
def test_tool_context_execute_shell_rejects_non_boolean_network(tmp_path, network):
    calls = []

    class RecordingEnvironment:
        def execute_shell(self, command, timeout=30, *, network=False):
            calls.append((command, timeout, network))
            return ProcessResult(command, 0, "unexpected\n", "", 4)

    context = ToolContext(
        root=tmp_path,
        path_resolver=lambda raw_path: Path(tmp_path / raw_path),
        shell_env_provider=lambda: {},
        depth=0,
        max_depth=1,
        spawn_delegate=lambda args: "unused",
        environment=RecordingEnvironment(),
    )

    with pytest.raises(ValueError, match="network must be a boolean"):
        context.execute_shell("echo ok", network=network)

    assert calls == []


def test_search_uses_execute_while_run_shell_uses_execute_shell(tmp_path):
    calls = []

    class RecordingEnvironment:
        def resolve_path(self, raw_path):
            return tmp_path / raw_path

        def which(self, name):
            return name

        def execute(self, command, timeout=30):
            calls.append(("execute", command, timeout))
            return ProcessResult(command, 0, "README.md:1:demo\n", "", 3)

        def execute_shell(self, command, timeout=30, *, network=False):
            calls.append(("execute_shell", command, timeout, network))
            return ProcessResult(command, 0, "shell\n", "", 4)

    context = ToolContext(
        root=tmp_path,
        path_resolver=lambda raw_path: Path(tmp_path / raw_path),
        shell_env_provider=lambda: {},
        depth=0,
        max_depth=1,
        spawn_delegate=lambda args: "unused",
        environment=RecordingEnvironment(),
    )

    assert tool_search(context, {"pattern": "demo", "path": "."}) == "README.md:1:demo"
    assert "shell" in tool_run_shell(
        context,
        {"command": "python download.py", "timeout": 9, "network": True},
    )
    assert calls == [
        (
            "execute",
            ["rg", "-n", "--smart-case", "--max-count", "200", "demo", str(tmp_path)],
            20,
        ),
        ("execute_shell", "python download.py", 9, True),
    ]


def test_run_shell_schema_declares_boolean_network_default():
    assert BASE_TOOL_SPECS["run_shell"]["schema"] == {
        "command": "str",
        "timeout": "int=20",
        "network": "bool=false",
    }


def test_run_shell_description_explains_network_approval():
    assert BASE_TOOL_SPECS["run_shell"]["description"] == (
        "Run a shell command in the repo root. Network requests require "
        "network=true and approval."
    )


def test_run_shell_canonical_example_defaults_network_off():
    assert tool_example("run_shell") == (
        '<tool>{"name":"run_shell","args":{"command":"uv run --with pytest '
        'python -m pytest -q","timeout":20,"network":false}}</tool>'
    )


@pytest.mark.parametrize("network", [0, 1, "false", None])
def test_run_shell_rejects_non_boolean_network_values(tmp_path, network):
    context = ToolContext(
        root=tmp_path,
        path_resolver=lambda raw_path: Path(tmp_path / raw_path),
        shell_env_provider=lambda: {},
        depth=0,
        max_depth=1,
        spawn_delegate=lambda args: "unused",
    )

    with pytest.raises(ValueError, match="network must be a boolean"):
        validate_tool(context, "run_shell", {"command": "echo ok", "network": network})


def test_run_shell_validation_accepts_3600_second_maximum_and_rejects_larger_values(tmp_path):
    context = ToolContext(
        root=tmp_path,
        path_resolver=lambda raw_path: Path(tmp_path / raw_path),
        shell_env_provider=lambda: {},
        depth=0,
        max_depth=1,
        spawn_delegate=lambda args: "unused",
    )

    validate_tool(context, "run_shell", {"command": "echo ok", "timeout": 3600})

    with pytest.raises(ValueError, match=r"timeout must be in \[1, 3600\]"):
        validate_tool(context, "run_shell", {"command": "echo ok", "timeout": 3601})


def test_run_shell_execution_forwards_3600_second_timeout_and_rejects_larger_values(tmp_path):
    calls = []

    class RecordingEnvironment:
        def execute_shell(self, command, timeout=30, *, network=False):
            calls.append((command, timeout, network))
            return ProcessResult(command, 0, "ok\n", "", 3)

    context = ToolContext(
        root=tmp_path,
        path_resolver=lambda raw_path: Path(tmp_path / raw_path),
        shell_env_provider=lambda: {},
        depth=0,
        max_depth=1,
        spawn_delegate=lambda args: "unused",
        environment=RecordingEnvironment(),
    )

    tool_run_shell(context, {"command": "echo ok", "timeout": 3600})

    assert calls == [("echo ok", 3600, False)]
    with pytest.raises(ValueError, match=r"timeout must be in \[1, 3600\]"):
        tool_run_shell(context, {"command": "echo ok", "timeout": 3601})


def test_direct_run_shell_still_returns_text(tmp_path):
    class RecordingEnvironment:
        def execute(self, command, timeout=30):
            return ProcessResult(command, 0, "ok\n", "", 3)

    context = ToolContext(
        root=tmp_path,
        path_resolver=lambda raw_path: Path(tmp_path / raw_path),
        shell_env_provider=lambda: {"PWD": str(tmp_path)},
        depth=0,
        max_depth=1,
        spawn_delegate=lambda args: "unused",
        environment=RecordingEnvironment(),
    )

    result = tool_run_shell(context, {"command": "echo ok", "timeout": 20})

    assert isinstance(result, str)
    assert "exit_code:" in result


def test_registry_run_shell_returns_structured_output(tmp_path):
    class RecordingEnvironment:
        def execute(self, command, timeout=30):
            return ProcessResult(command, 0, "ok\n", "", 3)

    context = ToolContext(
        root=tmp_path,
        path_resolver=lambda raw_path: Path(tmp_path / raw_path),
        shell_env_provider=lambda: {"PWD": str(tmp_path)},
        depth=0,
        max_depth=1,
        spawn_delegate=lambda args: "unused",
        environment=RecordingEnvironment(),
    )

    result = build_tool_registry(context)["run_shell"]["run"]({"command": "echo ok", "timeout": 20})

    assert isinstance(result, ToolOutput)
    assert "exit_code:" in result.content
    assert result.metadata["exit_code"] == 0


def test_read_file_routes_io_through_injected_environment(tmp_path):
    calls = []

    class RecordingEnvironment:
        def resolve_path(self, _raw_path):
            return tmp_path / "virtual.txt"

        def is_file(self, raw_path):
            calls.append(("is_file", raw_path))
            return True

        def read_text(self, raw_path, encoding="utf-8", errors="replace"):
            calls.append(("read_text", raw_path, encoding, errors))
            return "virtual content\n"

    context = ToolContext(
        root=tmp_path,
        path_resolver=lambda raw_path: Path(tmp_path / raw_path),
        shell_env_provider=lambda: {},
        depth=0,
        max_depth=1,
        spawn_delegate=lambda args: "unused",
        environment=RecordingEnvironment(),
    )

    result = tool_read_file(context, {"path": "ignored.txt", "start": 1, "end": 1})

    assert calls == [
        ("is_file", tmp_path / "virtual.txt"),
        ("read_text", tmp_path / "virtual.txt", "utf-8", "replace"),
    ]
    assert "virtual content" in result


def test_write_file_routes_io_through_injected_environment(tmp_path):
    calls = []

    class RecordingEnvironment:
        def resolve_path(self, _raw_path):
            return tmp_path / "virtual.txt"

        def write_text(self, raw_path, content, encoding="utf-8"):
            calls.append((raw_path, content, encoding))

    context = ToolContext(
        root=tmp_path,
        path_resolver=lambda raw_path: Path(tmp_path / raw_path),
        shell_env_provider=lambda: {},
        depth=0,
        max_depth=1,
        spawn_delegate=lambda args: "unused",
        environment=RecordingEnvironment(),
    )

    result = tool_write_file(context, {"path": "ignored.txt", "content": "new content"})

    assert calls == [(tmp_path / "virtual.txt", "new content", "utf-8")]
    assert result == "wrote virtual.txt (11 chars)"


def test_search_routes_rg_execution_through_injected_environment(tmp_path):
    calls = []

    class RecordingEnvironment:
        def resolve_path(self, raw_path):
            return tmp_path / raw_path

        def which(self, name):
            calls.append(("which", name))
            return "rg"

        def execute(self, command, timeout=30):
            calls.append((command, timeout))
            return ProcessResult(str(command), 0, "README.md:1:demo\n", "", 3)

    context = ToolContext(
        root=tmp_path,
        path_resolver=lambda raw_path: Path(tmp_path / raw_path),
        shell_env_provider=lambda: {},
        depth=0,
        max_depth=1,
        spawn_delegate=lambda args: "unused",
        environment=RecordingEnvironment(),
    )
    result = tool_search(context, {"pattern": "demo", "path": "."})

    assert calls == [
        ("which", "rg"),
        (["rg", "-n", "--smart-case", "--max-count", "200", "demo", str(tmp_path)], 20)
    ]
    assert result == "README.md:1:demo"
