"""命令行入口。

这个模块负责把“用户怎么启动 pico”翻译成 runtime 能理解的对象：
解析参数、挑模型后端、构建工作区快照、恢复或新建 session，
最后进入 one-shot 或交互式循环。
"""

import argparse
import json
import math
import os
import shutil
import subprocess
import sys
import textwrap
import webbrowser
from pathlib import Path

from .config import load_project_env, provider_env
from .docker_environment import SandboxConfig
from .policy import PolicyEngine
from .providers.clients import AnthropicCompatibleModelClient, OllamaModelClient, OpenAICompatibleModelClient
from .runtime import Pico, SessionStore
from .workspace import WorkspaceContext, middle

DEFAULT_SECRET_ENV_NAMES = (
    "PICO_OPENAI_API_KEY",
    "OPENAI_API_KEY",
    "OPENAI_API_TOKEN",
    "PICO_ANTHROPIC_API_KEY",
    "ANTHROPIC_API_KEY",
    "ANTHROPIC_AUTH_TOKEN",
    "PICO_DEEPSEEK_API_KEY",
    "DEEPSEEK_API_KEY",
    "PICO_RIGHT_CODES_API_KEY",
    "RIGHT_CODES_API_KEY",
    "GITHUB_PAT",
    "GH_PAT",
)

WELCOME_ART = (
    "        /\\___/\\\\",
    "       (  o o  )",
    "       /   ^   \\\\",
    "      /|       |\\\\",
)
WELCOME_NAME = "pico"
WELCOME_SUBTITLE = "local coding agent"
WELCOME_STATUS = "calm shell, ready for work"
HELP_DETAILS = textwrap.dedent(
    """\
    Commands:
    /help    Show this help message.
    /memory  Show the agent's distilled working memory.
    /session Show the path to the saved session file.
    /reset   Clear the current session history and memory.
    /exit    Exit the agent.
    """
).strip()


DEFAULT_OLLAMA_MODEL = "qwen3.5:4b"
DEFAULT_OLLAMA_HOST = "http://127.0.0.1:11434"
DEFAULT_OPENAI_MODEL = "gpt-5.4"
DEFAULT_OPENAI_BASE_URL = "https://www.right.codes/codex/v1"
DEFAULT_ANTHROPIC_MODEL = "claude-sonnet-4-6"
DEFAULT_ANTHROPIC_BASE_URL = "https://www.right.codes/claude/v1"
DEFAULT_DEEPSEEK_MODEL = "deepseek-v4-pro"
DEFAULT_DEEPSEEK_BASE_URL = "https://api.deepseek.com/anthropic"
DEFAULT_PROVIDER = "deepseek"
PROVIDER_CHOICES = ("ollama", "openai", "anthropic", "deepseek")
SECRET_ENV_NAMES_VAR = "PICO_SECRET_ENV_NAMES"
DEFAULT_SANDBOX_SETTINGS = {
    "environment": "local",
    "policy_file": ".pico/policy.json",
    "image": "pico-sandbox:local",
    "cpus": 2.0,
    "memory_mb": 2048,
    "pids_limit": 128,
    "timeout_seconds": 120,
}
DEFAULT_RUNTIME_SETTINGS = {
    "workspace_mode": "direct",
    "workspace_backend": "auto",
    "execution_mode": "command",
    "apply_changes": "ask",
    "max_repair_rounds": 2,
    "verification_file": ".pico/verification.json",
    "cache_mode": "read-write",
}
SANDBOX_SETTING_SOURCES = {
    "environment": ("environment", "PICO_ENVIRONMENT", "--environment"),
    "policy_file": ("policy_file", "PICO_POLICY_FILE", "--policy-file"),
    "image": ("sandbox_image", "PICO_SANDBOX_IMAGE", "--sandbox-image"),
    "cpus": ("sandbox_cpus", "PICO_SANDBOX_CPUS", "--sandbox-cpus"),
    "memory_mb": (
        "sandbox_memory_mb",
        "PICO_SANDBOX_MEMORY_MB",
        "--sandbox-memory-mb",
    ),
    "pids_limit": (
        "sandbox_pids_limit",
        "PICO_SANDBOX_PIDS_LIMIT",
        "--sandbox-pids-limit",
    ),
    "timeout_seconds": (
        "sandbox_timeout",
        "PICO_SANDBOX_TIMEOUT",
        "--sandbox-timeout",
    ),
}
RUNTIME_SETTING_SOURCES = {
    "workspace_mode": ("workspace_mode", "PICO_WORKSPACE_MODE", "--workspace-mode"),
    "workspace_backend": (
        "workspace_backend",
        "PICO_WORKSPACE_BACKEND",
        "--workspace-backend",
    ),
    "execution_mode": ("execution_mode", "PICO_EXECUTION_MODE", "--execution-mode"),
    "apply_changes": ("apply_changes", "PICO_APPLY_CHANGES", "--apply-changes"),
    "max_repair_rounds": (
        "max_repair_rounds",
        "PICO_MAX_REPAIR_ROUNDS",
        "--max-repair-rounds",
    ),
    "verification_file": (
        "verification_file",
        "PICO_VERIFICATION_FILE",
        "--verification-file",
    ),
    "cache_mode": ("cache_mode", "PICO_CACHE_MODE", "--cache-mode"),
}


class _EffectiveDefaultsHelpFormatter(argparse.ArgumentDefaultsHelpFormatter):
    def _get_help_string(self, action):
        if action.default is None:
            return action.help
        return super()._get_help_string(action)


def _effective_provider(args):
    # Provider 选择优先级：
    # 1. 用户显式传入 --provider
    # 2. 项目 .env / shell 里的 PICO_PROVIDER
    # 3. 代码里的默认 provider
    provider = getattr(args, "provider", None) or provider_env(
        "PICO_PROVIDER", default=DEFAULT_PROVIDER
    )
    if provider not in PROVIDER_CHOICES:
        choices = ", ".join(PROVIDER_CHOICES)
        raise ValueError(f"unknown provider: {provider}. expected one of: {choices}")
    return provider


def _effective_model(args, provider):
    # 模型选择优先级：
    # 1. 用户显式传入 --model
    # 2. provider 对应的环境变量
    # 3. 代码里的默认值
    explicit_model = getattr(args, "model", None)
    if explicit_model:
        return explicit_model
    if provider == "openai":
        model = provider_env("PICO_OPENAI_MODEL", ("OPENAI_MODEL",))
        if model:
            return model
        return DEFAULT_OPENAI_MODEL
    if provider == "anthropic":
        model = provider_env("PICO_ANTHROPIC_MODEL", ("ANTHROPIC_MODEL",))
        if model:
            return model
        return DEFAULT_ANTHROPIC_MODEL
    if provider == "deepseek":
        model = provider_env("PICO_DEEPSEEK_MODEL", ("DEEPSEEK_MODEL",))
        if model:
            return model
        return DEFAULT_DEEPSEEK_MODEL
    return DEFAULT_OLLAMA_MODEL


def _configured_secret_names(args):
    configured_secret_names = set(DEFAULT_SECRET_ENV_NAMES)
    configured_secret_names.update(str(name).upper() for name in args.secret_env_names)
    extra_names = os.environ.get(SECRET_ENV_NAMES_VAR, "")
    if extra_names.strip():
        configured_secret_names.update(
            item.strip().upper()
            for item in extra_names.split(",")
            if item.strip()
        )
    return sorted(configured_secret_names)


def _configured_value(args, field):
    argument_name, environment_name, option_name = SANDBOX_SETTING_SOURCES[field]
    explicit = getattr(args, argument_name, None)
    if explicit is not None:
        return explicit, option_name
    if environment_name in os.environ:
        return os.environ[environment_name], environment_name
    return DEFAULT_SANDBOX_SETTINGS[field], f"default {field}"


def _parse_sandbox_float(value, source):
    if isinstance(value, bool):
        raise ValueError(f"invalid {source}: expected a finite number")
    try:
        parsed = float(value)
    except (TypeError, ValueError, OverflowError) as error:
        raise ValueError(f"invalid {source}: expected a finite number") from error
    if not math.isfinite(parsed):
        raise ValueError(f"invalid {source}: expected a finite number")
    return parsed


def _parse_sandbox_int(value, source):
    if isinstance(value, bool):
        raise ValueError(f"invalid {source}: expected an integer")
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError) as error:
        raise ValueError(f"invalid {source}: expected an integer") from error


def effective_sandbox_settings(args):
    values = {}
    sources = {}
    for field in DEFAULT_SANDBOX_SETTINGS:
        values[field], sources[field] = _configured_value(args, field)

    environment = str(values["environment"]).strip().lower()
    if environment not in {"local", "docker"}:
        raise ValueError(
            f"invalid {sources['environment']}: expected local or docker"
        )

    policy_file = str(values["policy_file"]).strip()
    if not policy_file:
        raise ValueError(f"invalid {sources['policy_file']}: path must not be empty")
    image = str(values["image"]).strip()
    cpus = _parse_sandbox_float(values["cpus"], sources["cpus"])
    memory_mb = _parse_sandbox_int(values["memory_mb"], sources["memory_mb"])
    pids_limit = _parse_sandbox_int(values["pids_limit"], sources["pids_limit"])
    timeout_seconds = _parse_sandbox_int(
        values["timeout_seconds"], sources["timeout_seconds"]
    )

    try:
        config = SandboxConfig(
            image=image,
            cpus=cpus,
            memory_mb=memory_mb,
            pids_limit=pids_limit,
            timeout_seconds=timeout_seconds,
        )
    except ValueError as error:
        field = str(error).split(" ", 1)[0]
        source = sources.get(field, "sandbox configuration")
        raise ValueError(f"invalid {source}: {error}") from error

    return {
        "environment": environment,
        "policy_file": policy_file,
        "image": config.image,
        "cpus": config.cpus,
        "memory_mb": config.memory_mb,
        "pids_limit": config.pids_limit,
        "timeout_seconds": config.timeout_seconds,
    }


def effective_runtime_settings(args):
    values = {}
    sources = {}
    for field, (argument_name, environment_name, option_name) in RUNTIME_SETTING_SOURCES.items():
        explicit = getattr(args, argument_name, None)
        if explicit is not None:
            values[field], sources[field] = explicit, option_name
        elif environment_name in os.environ:
            values[field], sources[field] = os.environ[environment_name], environment_name
        else:
            values[field], sources[field] = DEFAULT_RUNTIME_SETTINGS[field], f"default {field}"

    choices = {
        "workspace_mode": {"auto", "direct", "staged"},
        "workspace_backend": {"auto", "snapshot", "git-worktree"},
        "execution_mode": {"command", "task"},
        "apply_changes": {"ask", "auto", "never"},
        "cache_mode": {"off", "read", "read-write"},
    }
    normalized = {}
    for field, allowed in choices.items():
        value = str(values[field]).strip().lower()
        if value not in allowed:
            expected = ", ".join(sorted(allowed))
            raise ValueError(f"invalid {sources[field]}: expected one of {expected}")
        normalized[field] = value

    max_repair_rounds = _parse_sandbox_int(
        values["max_repair_rounds"],
        sources["max_repair_rounds"],
    )
    if not 0 <= max_repair_rounds <= 10:
        raise ValueError(
            f"invalid {sources['max_repair_rounds']}: expected an integer in [0, 10]"
        )
    verification_file = str(values["verification_file"]).strip()
    if not verification_file:
        raise ValueError(f"invalid {sources['verification_file']}: path must not be empty")

    normalized["max_repair_rounds"] = max_repair_rounds
    normalized["verification_file"] = verification_file
    return normalized


def _build_model_client(args):
    provider = _effective_provider(args)
    # CLI 只负责把 provider 选择翻译成具体 client。
    # 真正的提示词格式、缓存支持、HTTP 协议差异，都封装在 models.py 里。
    if provider == "openai":
        model = _effective_model(args, provider)
        base_url = getattr(args, "base_url", None) or provider_env("PICO_OPENAI_API_BASE", ("OPENAI_API_BASE",), DEFAULT_OPENAI_BASE_URL)
        api_key = provider_env(
            "PICO_OPENAI_API_KEY",
            ("OPENAI_API_KEY", "PICO_RIGHT_CODES_API_KEY", "RIGHT_CODES_API_KEY", "PICO_ANTHROPIC_API_KEY", "ANTHROPIC_API_KEY"),
        )
        return OpenAICompatibleModelClient(
            model=model,
            base_url=base_url,
            api_key=api_key,
            temperature=args.temperature,
            timeout=getattr(args, "openai_timeout", getattr(args, "ollama_timeout", 300)),
        )
    if provider == "anthropic":
        model = _effective_model(args, provider)
        base_url = getattr(args, "base_url", None) or provider_env("PICO_ANTHROPIC_API_BASE", ("ANTHROPIC_API_BASE",), DEFAULT_ANTHROPIC_BASE_URL)
        api_key = provider_env(
            "PICO_ANTHROPIC_API_KEY",
            ("ANTHROPIC_API_KEY", "PICO_RIGHT_CODES_API_KEY", "RIGHT_CODES_API_KEY", "PICO_OPENAI_API_KEY", "OPENAI_API_KEY"),
        )
        return AnthropicCompatibleModelClient(
            model=model,
            base_url=base_url,
            api_key=api_key,
            temperature=args.temperature,
            timeout=getattr(args, "openai_timeout", getattr(args, "ollama_timeout", 300)),
        )
    if provider == "deepseek":
        model = _effective_model(args, provider)
        base_url = getattr(args, "base_url", None) or provider_env("PICO_DEEPSEEK_API_BASE", ("DEEPSEEK_API_BASE",), DEFAULT_DEEPSEEK_BASE_URL)
        api_key = provider_env("PICO_DEEPSEEK_API_KEY", ("DEEPSEEK_API_KEY",))
        return AnthropicCompatibleModelClient(
            model=model,
            base_url=base_url,
            api_key=api_key,
            temperature=args.temperature,
            timeout=getattr(args, "openai_timeout", getattr(args, "ollama_timeout", 300)),
        )

    model = _effective_model(args, provider)
    host = getattr(args, "host", DEFAULT_OLLAMA_HOST)
    return OllamaModelClient(
        model=model,
        host=host,
        temperature=args.temperature,
        top_p=args.top_p,
        timeout=args.ollama_timeout,
    )


def build_welcome(agent, model, host):
    width = max(68, min(shutil.get_terminal_size((80, 20)).columns, 84))
    inner = width - 4
    gap = 3
    left_width = (inner - gap) // 2
    right_width = inner - gap - left_width

    def row(text):
        body = middle(text, width - 4)
        return f"| {body.ljust(width - 4)} |"

    def divider(char="-"):
        return "+" + char * (width - 2) + "+"

    def center(text):
        body = middle(text, inner)
        return f"| {body.center(inner)} |"

    def cell(label, value, size):
        body = middle(f"{label:<9} {value}", size)
        return body.ljust(size)

    def pair(left_label, left_value, right_label, right_value):
        left = cell(left_label, left_value, left_width)
        right = cell(right_label, right_value, right_width)
        return f"| {left}{' ' * gap}{right} |"

    line = divider("=")
    rows = [center(text) for text in WELCOME_ART]
    rows.extend(
        [
            center(WELCOME_NAME),
            center(WELCOME_SUBTITLE),
            center(WELCOME_STATUS),
            divider("-"),
            row(""),
            row("WORKSPACE  " + middle(agent.workspace.cwd, inner - 11)),
            pair("MODEL", model, "BRANCH", agent.workspace.branch),
            pair("APPROVAL", agent.approval_policy, "SESSION", agent.session["id"]),
            row(""),
        ]
    )
    return "\n".join([line, *rows, line])


def build_agent(args):
    """根据 CLI 参数装配出一个可运行的 Pico 实例。

    为什么存在：
    命令行参数只是字符串和开关，runtime 需要的是已经装配好的对象图：
    model client、workspace snapshot、session store、secret 配置等。
    这个函数负责把“启动参数”翻译成“agent 运行现场”。

    输入 / 输出：
    - 输入：`argparse` 解析后的 `args`
    - 输出：一个新的 `Pico`，或一个从旧 session 恢复出来的 `Pico`

    在 agent 链路里的位置：
    它是整个程序启动链路里最靠近 runtime 的装配点。`main()` 先调它，
    得到 agent 后，后面无论是 one-shot 还是 REPL 模式，都会落到 `ask()`。
    """
    # 这里是 CLI 到 runtime 的装配点：
    # 先采集工作区快照和加载项目级环境，再整理 secret 名单、模型后端和 session。
    workspace = WorkspaceContext.build(args.cwd)
    load_project_env(workspace.repo_root)
    sandbox_settings = effective_sandbox_settings(args)
    runtime_settings = effective_runtime_settings(args)
    sandbox_config = SandboxConfig(
        image=sandbox_settings["image"],
        cpus=sandbox_settings["cpus"],
        memory_mb=sandbox_settings["memory_mb"],
        pids_limit=sandbox_settings["pids_limit"],
        timeout_seconds=sandbox_settings["timeout_seconds"],
    )
    policy_path = Path(sandbox_settings["policy_file"])
    if not policy_path.is_absolute():
        policy_path = Path(workspace.repo_root) / policy_path
    policy_path = policy_path.resolve()
    workspace_root = Path(workspace.repo_root).resolve()
    try:
        active_policy_path = policy_path.relative_to(workspace_root).as_posix()
    except ValueError:
        active_policy_path = None
    policy_engine = PolicyEngine.from_project(
        policy_path,
        active_policy_path=active_policy_path,
    )
    configured_secret_names = _configured_secret_names(args)
    store = SessionStore(workspace.repo_root + "/.pico/sessions")
    model = _build_model_client(args)
    session_id = args.resume
    if session_id == "latest":
        session_id = store.latest()
    if session_id:
        return Pico.from_session(
            model_client=model,
            workspace=workspace,
            session_store=store,
            session_id=session_id,
            approval_policy=args.approval,
            max_steps=args.max_steps,
            max_new_tokens=args.max_new_tokens,
            secret_env_names=configured_secret_names,
            environment_type=sandbox_settings["environment"],
            sandbox_config=sandbox_config,
            policy_engine=policy_engine,
            **runtime_settings,
        )
    return Pico(
        model_client=model,
        workspace=workspace,
        session_store=store,
        approval_policy=args.approval,
        max_steps=args.max_steps,
        max_new_tokens=args.max_new_tokens,
        secret_env_names=configured_secret_names,
        environment_type=sandbox_settings["environment"],
        sandbox_config=sandbox_config,
        policy_engine=policy_engine,
        **runtime_settings,
    )


def build_arg_parser():
    parser = argparse.ArgumentParser(
        formatter_class=_EffectiveDefaultsHelpFormatter,
        description="Minimal coding agent for DeepSeek, OpenAI-compatible, Anthropic-compatible, or Ollama models.",
        epilog=(
            "Local execution is the default; Docker is used only when explicitly selected. "
            "For run_shell, network defaults to false. Requests with network=true require approval. "
            "Docker reduces host exposure but is not an absolute security boundary."
        ),
    )
    parser.add_argument("prompt", nargs="*", help="Optional one-shot prompt.")
    parser.add_argument("--cwd", default=".", help="Workspace directory.")
    parser.add_argument(
        "--provider",
        choices=PROVIDER_CHOICES,
        default=None,
        help="Model backend to use. Defaults to PICO_PROVIDER or deepseek.",
    )
    parser.add_argument(
        "--model",
        default=None,
        help="Model name override. Defaults to qwen3.5:4b for Ollama, PICO_OPENAI_MODEL for openai, PICO_ANTHROPIC_MODEL for anthropic, and PICO_DEEPSEEK_MODEL for deepseek when set.",
    )
    parser.add_argument("--host", default=DEFAULT_OLLAMA_HOST, help="Ollama server URL.")
    parser.add_argument("--base-url", default=None, help="Provider API base URL for deepseek, openai, or anthropic.")
    parser.add_argument("--ollama-timeout", type=int, default=300, help="Ollama request timeout in seconds.")
    parser.add_argument("--openai-timeout", type=int, default=300, help="OpenAI-compatible request timeout in seconds.")
    parser.add_argument("--resume", default=None, help="Session id to resume or 'latest'.")
    parser.add_argument(
        "--environment",
        default=None,
        help="Execution environment. Defaults to PICO_ENVIRONMENT or local; use docker explicitly for Docker isolation.",
    )
    parser.add_argument(
        "--policy-file",
        default=None,
        help="Project policy path, resolved from the workspace root. Defaults to PICO_POLICY_FILE or .pico/policy.json.",
    )
    parser.add_argument(
        "--sandbox-image",
        default=None,
        help="Docker sandbox image. Defaults to PICO_SANDBOX_IMAGE or pico-sandbox:local.",
    )
    parser.add_argument(
        "--sandbox-cpus",
        type=float,
        default=None,
        help="Docker CPU limit. Defaults to PICO_SANDBOX_CPUS or 2.",
    )
    parser.add_argument(
        "--sandbox-memory-mb",
        type=int,
        default=None,
        help="Docker memory limit in MiB. Defaults to PICO_SANDBOX_MEMORY_MB or 2048.",
    )
    parser.add_argument(
        "--sandbox-pids-limit",
        type=int,
        default=None,
        help="Docker process limit. Defaults to PICO_SANDBOX_PIDS_LIMIT or 128.",
    )
    parser.add_argument(
        "--sandbox-timeout",
        type=int,
        default=None,
        help="Maximum Docker command timeout in seconds. Defaults to PICO_SANDBOX_TIMEOUT or 120.",
    )
    parser.add_argument(
        "--workspace-mode",
        choices=("auto", "direct", "staged"),
        default=None,
        help="Workspace mutation mode. Defaults to PICO_WORKSPACE_MODE or direct during compatibility rollout.",
    )
    parser.add_argument(
        "--workspace-backend",
        choices=("auto", "snapshot", "git-worktree"),
        default=None,
        help="Staged workspace backend. Defaults to PICO_WORKSPACE_BACKEND or auto.",
    )
    parser.add_argument(
        "--execution-mode",
        choices=("command", "task"),
        default=None,
        help="Docker execution lifecycle. Defaults to PICO_EXECUTION_MODE or command.",
    )
    parser.add_argument(
        "--apply-changes",
        choices=("ask", "auto", "never"),
        default=None,
        help="Final ChangeSet application policy. Defaults to PICO_APPLY_CHANGES or ask.",
    )
    parser.add_argument(
        "--max-repair-rounds",
        type=int,
        default=None,
        help="Maximum verifier-driven repair rounds. Defaults to PICO_MAX_REPAIR_ROUNDS or 2.",
    )
    parser.add_argument(
        "--verification-file",
        default=None,
        help="Project verification contract. Defaults to PICO_VERIFICATION_FILE or .pico/verification.json.",
    )
    parser.add_argument(
        "--cache-mode",
        choices=("off", "read", "read-write"),
        default=None,
        help="Dependency cache access. Defaults to PICO_CACHE_MODE or read-write.",
    )
    parser.add_argument("--approval", choices=("ask", "auto", "never"), default="ask", help="Approval policy for risky tools.")
    parser.add_argument(
        "--secret-env-name",
        dest="secret_env_names",
        action="append",
        default=[],
        help="Extra environment variable names to treat as secrets for trace/report redaction.",
    )
    parser.add_argument("--max-steps", type=int, default=6, help="Maximum tool/model iterations per request.")
    parser.add_argument("--max-new-tokens", type=int, default=512, help="Maximum model output tokens per step.")
    parser.add_argument("--temperature", type=float, default=0.2, help="Sampling temperature sent to Ollama.")
    parser.add_argument("--top-p", type=float, default=0.9, help="Top-p sampling value sent to Ollama.")
    return parser


def _run_artifact_command(argv):
    command = argv[0]
    parser = argparse.ArgumentParser(prog=f"pico {command}")
    parser.add_argument("run_id")
    parser.add_argument("--cwd", default=".", help="Project workspace directory.")
    if command == "apply":
        parser.add_argument(
            "--force",
            action="store_true",
            help="Override failed, missing, or not-run verification only.",
        )
    args = parser.parse_args(argv[1:])

    from .apply_service import ApplyConflictError, ApplyError, ApplyService
    from .run_store import RunStore

    project_root = Path(args.cwd).resolve()
    run_store = RunStore(project_root / ".pico" / "runs")
    service = ApplyService(run_store)
    try:
        if command == "apply":
            result = service.apply_run(args.run_id, force=args.force)
        else:
            result = service.discard_run(args.run_id)
    except (ApplyConflictError, ApplyError, OSError, ValueError, RuntimeError) as error:
        print(str(error), file=sys.stderr)
        return 1
    print(f"{args.run_id}: {result.status}")
    return 0


def _run_doctor_command(argv):
    parser = argparse.ArgumentParser(prog="pico doctor")
    parser.add_argument("--cwd", default=".", help="Project workspace directory.")
    parser.add_argument(
        "--environment",
        choices=("local", "docker"),
        default="docker",
    )
    parser.add_argument(
        "--sandbox-image",
        default=os.environ.get("PICO_SANDBOX_IMAGE", DEFAULT_SANDBOX_SETTINGS["image"]),
    )
    parser.add_argument("--json", action="store_true", dest="json_output")
    parser.add_argument("--cleanup-stale", action="store_true")
    args = parser.parse_args(argv[1:])

    from .doctor import Doctor

    report = Doctor(
        project_root=args.cwd,
        image=args.sandbox_image,
    ).run(
        environment=args.environment,
        cleanup_stale=args.cleanup_stale,
    )
    if args.json_output:
        print(json.dumps(report.to_dict(), indent=2, sort_keys=True))
    else:
        print(f"pico doctor: {report.status}")
        for check in report.checks:
            print(f"[{check.status.upper():7}] {check.id}: {check.summary}")
            if check.remediation:
                print(f"          fix: {check.remediation}")
    return 1 if report.status == "fail" else 0


def _run_cache_command(argv):
    parser = argparse.ArgumentParser(prog="pico cache")
    parser.add_argument("action", choices=("list", "prune"))
    parser.add_argument("--json", action="store_true", dest="json_output")
    args = parser.parse_args(argv[1:])

    from .cache import CacheManager

    manager = CacheManager()
    try:
        if args.action == "list":
            payload = {"volumes": [volume.to_dict() for volume in manager.list()]}
        else:
            payload = manager.prune()
    except (OSError, RuntimeError, subprocess.SubprocessError) as error:
        print(str(error), file=sys.stderr)
        return 1
    if args.json_output:
        print(json.dumps(payload, indent=2, sort_keys=True))
    elif args.action == "list":
        volumes = payload["volumes"]
        print("\n".join(value["name"] for value in volumes) or "(no Pico cache volumes)")
    else:
        print(
            f"removed {len(payload['removed'])} cache volumes; "
            f"failed {len(payload['failed'])}"
        )
    return 1 if payload.get("failed") else 0


def _run_report_command(argv):
    parser = argparse.ArgumentParser(prog="pico report")
    parser.add_argument("run_id")
    parser.add_argument("--cwd", default=".", help="Project workspace directory.")
    parser.add_argument("--format", choices=("json", "html"), default="html")
    parser.add_argument("--output")
    parser.add_argument("--open", action="store_true", dest="open_report")
    args = parser.parse_args(argv[1:])

    from .report_html import write_report_html
    from .run_store import RunStore

    run_store = RunStore(Path(args.cwd).resolve() / ".pico" / "runs")
    try:
        if args.format == "json":
            source = run_store.report_path(args.run_id)
            if not source.is_file():
                raise FileNotFoundError(source)
            if args.output:
                output = Path(args.output).resolve()
                output.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source, output)
                print(output)
            else:
                print(source.read_text(encoding="utf-8"), end="")
            return 0
        output = write_report_html(
            run_store,
            args.run_id,
            output_path=Path(args.output).resolve() if args.output else None,
        )
    except (OSError, ValueError, json.JSONDecodeError) as error:
        print(str(error), file=sys.stderr)
        return 1
    print(output)
    if args.open_report:
        webbrowser.open(output.as_uri())
    return 0


def main(argv=None):
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    if raw_argv and raw_argv[0] == "doctor":
        return _run_doctor_command(raw_argv)
    if raw_argv and raw_argv[0] == "cache":
        return _run_cache_command(raw_argv)
    if raw_argv and raw_argv[0] == "report":
        return _run_report_command(raw_argv)
    if raw_argv and raw_argv[0] in {"apply", "discard"}:
        return _run_artifact_command(raw_argv)
    args = build_arg_parser().parse_args(raw_argv)
    agent = build_agent(args)

    model = getattr(agent.model_client, "model", getattr(args, "model", DEFAULT_OLLAMA_MODEL))
    host = getattr(agent.model_client, "host", getattr(agent.model_client, "base_url", getattr(args, "host", DEFAULT_OLLAMA_HOST)))
    print(build_welcome(agent, model=model, host=host))

    if args.prompt:
        # one-shot 模式：只跑一次 ask，不进入 REPL 循环。
        prompt = " ".join(args.prompt).strip()
        if prompt:
            print()
            try:
                print(agent.ask(prompt))
            except RuntimeError as exc:
                print(str(exc), file=sys.stderr)
                return 1
        return 0

    while True:
        # 交互模式：每次读取一条用户输入，交给同一个 agent，
        # 因此 session history 和 working memory 会跨轮延续。
        try:
            user_input = input("\npico> ").strip()
        except (EOFError, KeyboardInterrupt):
            print("")
            return 0

        if not user_input:
            continue
        if user_input in {"/exit", "/quit"}:
            return 0
        if user_input == "/help":
            print(HELP_DETAILS)
            continue
        if user_input == "/memory":
            print(agent.memory_text())
            continue
        if user_input == "/session":
            print(agent.session_path)
            continue
        if user_input == "/reset":
            agent.reset()
            print("session reset")
            continue

        print()
        try:
            print(agent.ask(user_input))
        except RuntimeError as exc:
            print(str(exc), file=sys.stderr)


if __name__ == "__main__":
    raise SystemExit(main())
