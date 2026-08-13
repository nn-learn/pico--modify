"""工具定义与执行辅助逻辑。

可以把这个文件看成 agent 的能力白名单：模型能申请哪些动作、这些动作
如何做参数校验，以及最终如何执行，都是在这里定义的。
"""

from dataclasses import dataclass
from functools import partial

from .process_protocol import ProcessRequest
from .workspace import IGNORED_PATH_NAMES

MAX_TOOL_TIMEOUT_SECONDS = 3600

BASE_TOOL_SPECS = {
    "list_files": {
        "schema": {"path": "str='.'"},
        "risky": False,
        "description": "List files in the workspace.",
    },
    "read_file": {
        "schema": {"path": "str", "start": "int=1", "end": "int=200"},
        "risky": False,
        "description": "Read a UTF-8 file by line range.",
    },
    "search": {
        "schema": {"pattern": "str", "path": "str='.'"},
        "risky": False,
        "description": "Search the workspace with rg or a simple fallback.",
    },
    "run_shell": {
        "schema": {"command": "str", "timeout": "int=20", "network": "bool=false"},
        "risky": True,
        "description": (
            "Run a shell command in the repo root. Network requests require "
            "network=true and approval."
        ),
    },
    "run_process": {
        "schema": {
            "argv": "list[str]",
            "cwd": "str='.'",
            "env": "dict[str,str]={}",
            "inherit_env": "list[str]=[]",
            "timeout": "int=20",
            "network": "bool=false",
            "stdin": "str|null=null",
        },
        "risky": True,
        "description": (
            "Run a process with structured argv and no shell interpretation. "
            "Network requests require network=true and approval."
        ),
    },
    "write_file": {
        "schema": {"path": "str", "content": "str"},
        "risky": True,
        "description": "Write a text file.",
    },
    "patch_file": {
        "schema": {"path": "str", "old_text": "str", "new_text": "str"},
        "risky": True,
        "description": "Replace one exact text block in a file.",
    },
}

DELEGATE_TOOL_SPEC = {
    "schema": {"task": "str", "max_steps": "int=3"},
    "risky": False,
    "description": "Ask a bounded read-only child agent to investigate.",
}


@dataclass(frozen=True)
class ToolOutput:
    content: str
    metadata: dict


def legal_tool_names():
    return set(BASE_TOOL_SPECS) | {"delegate"}

TOOL_EXAMPLES = {
    "list_files": '<tool>{"name":"list_files","args":{"path":"."}}</tool>',
    "read_file": '<tool>{"name":"read_file","args":{"path":"README.md","start":1,"end":80}}</tool>',
    "search": '<tool>{"name":"search","args":{"pattern":"binary_search","path":"."}}</tool>',
    "run_shell": '<tool>{"name":"run_shell","args":{"command":"uv run --with pytest python -m pytest -q","timeout":20,"network":false}}</tool>',
    "run_process": '<tool>{"name":"run_process","args":{"argv":["python","-m","pytest","-q"],"cwd":".","timeout":20,"network":false}}</tool>',
    "write_file": '<tool name="write_file" path="binary_search.py"><content>def binary_search(nums, target):\n    return -1\n</content></tool>',
    "patch_file": '<tool name="patch_file" path="binary_search.py"><old_text>return -1</old_text><new_text>return mid</new_text></tool>',
    "delegate": '<tool>{"name":"delegate","args":{"task":"inspect README.md","max_steps":3}}</tool>',
}


def build_tool_registry(context):
    # 工具不是动态发现的，而是显式注册的。
    # 这样模型看到的是一个有边界、可审计的动作集合。
    tools = {
        name: {**spec, "run": partial(_TOOL_RUNNERS[name], context)}
        for name, spec in BASE_TOOL_SPECS.items()
    }
    # 子 agent 是刻意做成受限能力的：一旦深度耗尽，
    # 就连 delegate 这个工具都不再暴露给模型。
    if context.depth < context.max_depth:
        tools["delegate"] = {**DELEGATE_TOOL_SPEC, "run": partial(tool_delegate, context)}
    return tools


def tool_example(name):
    return TOOL_EXAMPLES.get(name, "")


def validate_tool(context, name, args):
    args = args or {}

    if name == "list_files":
        path = context.path(args.get("path", "."))
        if not context.is_dir(path):
            raise ValueError("path is not a directory")
        return

    if name == "read_file":
        path = context.path(args["path"])
        if not context.is_file(path):
            raise ValueError("path is not a file")
        start = int(args.get("start", 1))
        end = int(args.get("end", 200))
        if start < 1 or end < start:
            raise ValueError("invalid line range")
        return

    if name == "search":
        pattern = str(args.get("pattern", "")).strip()
        if not pattern:
            raise ValueError("pattern must not be empty")
        context.path(args.get("path", "."))
        return

    if name == "run_shell":
        command = str(args.get("command", "")).strip()
        if not command:
            raise ValueError("command must not be empty")
        timeout = int(args.get("timeout", 20))
        if timeout < 1 or timeout > MAX_TOOL_TIMEOUT_SECONDS:
            raise ValueError(f"timeout must be in [1, {MAX_TOOL_TIMEOUT_SECONDS}]")
        if type(args.get("network", False)) is not bool:
            raise ValueError("network must be a boolean")
        return

    if name == "run_process":
        request = _process_request(args)
        cwd = context.path(request.cwd)
        if not context.is_dir(cwd):
            raise ValueError("cwd is not a directory")
        return

    if name == "write_file":
        path = context.path(args["path"])
        if context.is_dir(path):
            raise ValueError("path is a directory")
        if "content" not in args:
            raise ValueError("missing content")
        return

    if name == "patch_file":
        # patch_file 故意做得很严格：old_text 必须精确命中且只能出现一次，
        # 这样修改行为才是确定的，失败原因也更容易解释。
        path = context.path(args["path"])
        if not context.is_file(path):
            raise ValueError("path is not a file")
        old_text = str(args.get("old_text", ""))
        if not old_text:
            raise ValueError("old_text must not be empty")
        if "new_text" not in args:
            raise ValueError("missing new_text")
        text = context.read_text(path, encoding="utf-8")
        count = text.count(old_text)
        if count != 1:
            raise ValueError(f"old_text must occur exactly once, found {count}")
        return

    if name == "delegate":
        task = str(args.get("task", "")).strip()
        if not task:
            raise ValueError("task must not be empty")
        if context.depth >= context.max_depth:
            raise ValueError("delegate depth exceeded")
        return


def tool_list_files(context, args):
    path = context.path(args.get("path", "."))
    if not context.is_dir(path):
        raise ValueError("path is not a directory")
    entries = [
        item for item in sorted(context.iterdir(path), key=lambda item: (context.is_file(item), item.name.lower()))
        if item.name not in IGNORED_PATH_NAMES
    ]
    lines = []
    for entry in entries[:200]:
        kind = "[D]" if context.is_dir(entry) else "[F]"
        lines.append(f"{kind} {entry.relative_to(context.root)}")
    return "\n".join(lines) or "(empty)"


def tool_read_file(context, args):
    path = context.path(args["path"])
    if not context.is_file(path):
        raise ValueError("path is not a file")
    start = int(args.get("start", 1))
    end = int(args.get("end", 200))
    if start < 1 or end < start:
        raise ValueError("invalid line range")
    lines = context.read_text(path, encoding="utf-8", errors="replace").splitlines()
    body = "\n".join(f"{number:>4}: {line}" for number, line in enumerate(lines[start - 1:end], start=start))
    return f"# {path.relative_to(context.root)}\n{body}"


def tool_search(context, args):
    pattern = str(args.get("pattern", "")).strip()
    if not pattern:
        raise ValueError("pattern must not be empty")
    path = context.path(args.get("path", "."))

    if context.which("rg"):
        # 优先用 rg，因为搜索会非常频繁，搜索延迟会直接影响 agent 控制循环。
        result = context.execute(
            ["rg", "-n", "--smart-case", "--max-count", "200", pattern, str(path)],
            timeout=20,
        )
        return result.stdout.strip() or result.stderr.strip() or "(no matches)"

    matches = []
    files = [path] if context.is_file(path) else [
        item for item in context.rglob(path, "*")
        if context.is_file(item) and not any(part in IGNORED_PATH_NAMES for part in item.relative_to(context.root).parts)
    ]
    for file_path in files:
        for number, line in enumerate(context.read_text(file_path, encoding="utf-8", errors="replace").splitlines(), start=1):
            if pattern.lower() in line.lower():
                matches.append(f"{file_path.relative_to(context.root)}:{number}:{line}")
                if len(matches) >= 200:
                    return "\n".join(matches)
    return "\n".join(matches) or "(no matches)"


def tool_run_shell(context, args):
    return tool_run_shell_output(context, args).content


def _process_request(args):
    argv = args.get("argv", ())
    if not isinstance(argv, (list, tuple)) or not all(
        isinstance(value, str) for value in argv
    ):
        raise ValueError("argv must be a list of strings")
    env = args.get("env", {})
    if not isinstance(env, dict):
        raise ValueError("env must be an object")
    inherit_env = args.get("inherit_env", ())
    if not isinstance(inherit_env, (list, tuple)) or not all(
        isinstance(value, str) for value in inherit_env
    ):
        raise ValueError("inherit_env must be a list of strings")
    return ProcessRequest(
        argv=tuple(argv),
        cwd=args.get("cwd", "."),
        env=env,
        inherit_env=tuple(inherit_env),
        timeout_seconds=args.get("timeout", 20),
        network=args.get("network", False),
        stdin=args.get("stdin"),
    )


def tool_run_process(context, args):
    return tool_run_process_output(context, args).content


def tool_run_process_output(context, args):
    request = _process_request(args)
    process = context.execute_process(request)
    return ToolOutput(
        content=process.render(),
        metadata={
            "exit_code": process.exit_code,
            "timed_out": getattr(process, "timed_out", False),
            "environment": dict(getattr(process, "metadata", {})),
            "process_request": request.to_dict(),
        },
    )


def tool_run_shell_output(context, args):
    command = str(args.get("command", "")).strip()
    if not command:
        raise ValueError("command must not be empty")
    timeout = int(args.get("timeout", 20))
    if timeout < 1 or timeout > MAX_TOOL_TIMEOUT_SECONDS:
        raise ValueError(f"timeout must be in [1, {MAX_TOOL_TIMEOUT_SECONDS}]")
    network = args.get("network", False)
    if type(network) is not bool:
        raise ValueError("network must be a boolean")
    process = context.execute_shell(command, timeout=timeout, network=network)
    return ToolOutput(
        content=process.render(),
        metadata={
            "exit_code": process.exit_code,
            "timed_out": getattr(process, "timed_out", False),
            "environment": dict(getattr(process, "metadata", {})),
        },
    )


def tool_write_file(context, args):
    path = context.path(args["path"])
    content = str(args["content"])
    context.write_text(path, content, encoding="utf-8")
    return f"wrote {path.relative_to(context.root)} ({len(content)} chars)"


def tool_patch_file(context, args):
    path = context.path(args["path"])
    if not context.is_file(path):
        raise ValueError("path is not a file")
    old_text = str(args.get("old_text", ""))
    if not old_text:
        raise ValueError("old_text must not be empty")
    if "new_text" not in args:
        raise ValueError("missing new_text")
    text = context.read_text(path, encoding="utf-8")
    count = text.count(old_text)
    if count != 1:
        raise ValueError(f"old_text must occur exactly once, found {count}")
    context.write_text(path, text.replace(old_text, str(args["new_text"]), 1), encoding="utf-8")
    return f"patched {path.relative_to(context.root)}"


def tool_delegate(context, args):
    if context.depth >= context.max_depth:
        raise ValueError("delegate depth exceeded")
    task = str(args.get("task", "")).strip()
    if not task:
        raise ValueError("task must not be empty")
    return context.spawn_delegate(args)


_TOOL_RUNNERS = {
    "list_files": tool_list_files,
    "read_file": tool_read_file,
    "search": tool_search,
    "run_shell": tool_run_shell_output,
    "run_process": tool_run_process_output,
    "write_file": tool_write_file,
    "patch_file": tool_patch_file,
}
