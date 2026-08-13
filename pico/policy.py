from dataclasses import dataclass, field
from enum import Enum
import fnmatch
from functools import lru_cache
import hashlib
import json
from pathlib import Path, PurePosixPath, PureWindowsPath
import re
import shlex
from typing import Any


BUILTIN_POLICY_VERSION = "pico-policy-v1"
SAFE_SHELL_COMMAND_PATTERN = re.compile(
    r"^(?!.*[;&|$`<>(){}\[\]\r\n%!])"
    r"(?:pytest(?:\s|$).*|uv\s+run\s+pytest(?:\s|$).*)$"
)
UNSAFE_SHELL_METACHARACTER_PATTERN = re.compile(r"[;&|$`<>(){}\[\]\r\n%!]")
RUFF_CHECK_MUTATING_OPTIONS = frozenset(
    {
        "--add-ignore",
        "--add-noqa",
        "--diff",
        "--fix",
        "--fix-only",
        "--output-file",
        "--unsafe-fixes",
        "-o",
    }
)
CREDENTIAL_PATH_GLOBS = (
    ".env",
    ".env.*",
    "**/.env",
    "**/.env.*",
    "*.key",
    "**/*.key",
    "*.pem",
    "**/*.pem",
    "*credential*",
    "**/*credential*",
    "*secret*",
    "**/*secret*",
    ".ssh/id_*",
    "**/.ssh/id_*",
    ".netrc",
    "**/.netrc",
    ".npmrc",
    "**/.npmrc",
    ".pypirc",
    "**/.pypirc",
    ".aws/credentials",
    "**/.aws/credentials",
)


class PolicyEffect(str, Enum):
    ALLOW = "allow"
    ASK = "ask"
    DENY = "deny"


class RiskLevel(str, Enum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"


class PolicyConfigError(ValueError):
    pass


@dataclass(frozen=True)
class PolicyMatcher:
    tool: str | None = None
    operation: str | None = None
    path_globs: tuple[str, ...] = ()
    environment: str | None = None
    network_requested: bool | None = None
    command_regex: str | None = None
    capability: str | None = None
    executable: str | None = None
    argv_prefix: tuple[str, ...] = ()
    subject: str | None = None
    _compiled_command: re.Pattern[str] | None = field(default=None, init=False, repr=False, compare=False)

    def __post_init__(self):
        if self.command_regex is not None:
            object.__setattr__(self, "_compiled_command", re.compile(self.command_regex))

    def matches(self, request):
        if self.tool is not None and request.tool_name != self.tool:
            return False
        if self.operation is not None and request.operation != self.operation:
            return False
        if self.environment is not None and request.environment != self.environment:
            return False
        if self.network_requested is not None and request.network_requested != self.network_requested:
            return False
        if self.capability is not None and self.capability not in request.capabilities:
            return False
        if self.executable is not None and str(request.executable or "").casefold() != self.executable.casefold():
            return False
        if self.argv_prefix and tuple(request.argv[: len(self.argv_prefix)]) != self.argv_prefix:
            return False
        if self.subject is not None and request.subject != self.subject:
            return False
        if self.path_globs and not any(
            _workspace_glob_matches(path, pattern)
            for path in request.paths
            for pattern in self.path_globs
        ):
            return False
        if self._compiled_command is not None and not self._compiled_command.search(request.command or ""):
            return False
        return True


@dataclass(frozen=True)
class PolicyRequest:
    request_id: str
    tool_name: str
    operation: str
    command: str | None
    paths: tuple[str, ...]
    environment: str
    network_requested: bool
    read_only: bool
    metadata: dict[str, Any]
    capability: str = ""
    capabilities: tuple[str, ...] = ()
    executable: str | None = None
    argv: tuple[str, ...] = ()
    subject: str = "agent"


@dataclass(frozen=True)
class PolicyRule:
    rule_id: str
    effect: PolicyEffect
    risk_level: RiskLevel
    reason: str
    priority: int
    mandatory: bool
    match: PolicyMatcher


@dataclass(frozen=True)
class PolicyDecision:
    decision_id: str
    effect: PolicyEffect
    rule_id: str
    risk_level: RiskLevel
    reason: str
    overridable: bool
    metadata: dict[str, Any]


@dataclass(frozen=True)
class LoadedPolicy:
    source_path: str
    fingerprint: str
    rules: tuple[PolicyRule, ...]


def load_project_policy(path) -> LoadedPolicy:
    source_path = str(path)
    policy_path = Path(path)
    if not policy_path.exists():
        payload = {"version": 1, "rules": []}
    else:
        try:
            payload = json.loads(policy_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as error:
            raise PolicyConfigError(f"{source_path}: invalid JSON: {error}") from error

    version = _validate_policy_payload(payload, source_path)
    rules = tuple(
        _parse_project_rule(value, source_path, version=version)
        for value in payload["rules"]
    )
    rule_ids = [rule.rule_id for rule in rules]
    if len(rule_ids) != len(set(rule_ids)):
        raise PolicyConfigError(f"{source_path}: duplicate rule id")

    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return LoadedPolicy(source_path, hashlib.sha256(canonical).hexdigest(), rules)


def _validate_policy_payload(payload: Any, source_path: str) -> int:
    if not isinstance(payload, dict):
        raise PolicyConfigError(f"{source_path}: policy must be an object")
    if set(payload) != {"version", "rules"}:
        raise PolicyConfigError(f"{source_path}: policy fields must be version and rules")
    if not isinstance(payload["version"], int) or isinstance(payload["version"], bool) or payload["version"] not in {1, 2}:
        raise PolicyConfigError(f"{source_path}: version must be 1 or 2")
    if not isinstance(payload["rules"], list):
        raise PolicyConfigError(f"{source_path}: rules must be a list")
    return payload["version"]


def _parse_project_rule(value: Any, source_path: str, *, version: int) -> PolicyRule:
    if not isinstance(value, dict):
        raise PolicyConfigError(f"{source_path}: rule must be an object")
    allowed_fields = {"id", "effect", "risk_level", "priority", "match", "reason"}
    unknown_fields = set(value) - allowed_fields
    if unknown_fields:
        raise PolicyConfigError(f"{source_path}: unknown rule field {sorted(unknown_fields)[0]}")
    missing_fields = {"id", "effect", "match"} - set(value)
    if missing_fields:
        raise PolicyConfigError(f"{source_path}: missing rule field {sorted(missing_fields)[0]}")

    rule_id = value["id"]
    if not isinstance(rule_id, str) or not rule_id:
        raise PolicyConfigError(f"{source_path}: rule id must be a non-empty string")
    effect = _parse_enum(PolicyEffect, value["effect"], source_path, "effect")
    risk_level = _parse_enum(
        RiskLevel,
        value.get(
            "risk_level",
            {
                PolicyEffect.ALLOW: RiskLevel.LOW,
                PolicyEffect.ASK: RiskLevel.HIGH,
                PolicyEffect.DENY: RiskLevel.CRITICAL,
            }[effect],
        ),
        source_path,
        "risk_level",
    )
    priority = value.get("priority", 0)
    if not isinstance(priority, int) or isinstance(priority, bool):
        raise PolicyConfigError(f"{source_path}: priority must be an integer")
    reason = value.get("reason", rule_id)
    if not isinstance(reason, str):
        raise PolicyConfigError(f"{source_path}: reason must be a string")

    return PolicyRule(
        rule_id=rule_id,
        effect=effect,
        risk_level=risk_level,
        reason=reason,
        priority=priority,
        mandatory=False,
        match=_parse_matcher(value["match"], source_path, version=version),
    )


def _parse_enum(enum_type, value: Any, source_path: str, field_name: str):
    if not isinstance(value, str):
        raise PolicyConfigError(f"{source_path}: {field_name} must be a valid enum value")
    try:
        return enum_type(value)
    except ValueError as error:
        raise PolicyConfigError(f"{source_path}: {field_name} must be a valid enum value") from error


def _parse_matcher(value: Any, source_path: str, *, version: int) -> PolicyMatcher:
    if not isinstance(value, dict):
        raise PolicyConfigError(f"{source_path}: match must be an object")
    allowed_fields = {"tool", "operation", "path_glob", "environment", "network_requested", "command_regex"}
    if version >= 2:
        allowed_fields.update({"capability", "executable", "argv_prefix", "subject"})
    unknown_fields = set(value) - allowed_fields
    if unknown_fields:
        raise PolicyConfigError(f"{source_path}: unknown match field {sorted(unknown_fields)[0]}")
    for field_name in (
        "tool",
        "operation",
        "environment",
        "command_regex",
        "capability",
        "executable",
        "subject",
    ):
        if field_name in value and not isinstance(value[field_name], str):
            raise PolicyConfigError(f"{source_path}: match {field_name} must be a string")
    if "network_requested" in value and not isinstance(value["network_requested"], bool):
        raise PolicyConfigError(f"{source_path}: match network_requested must be a boolean")

    path_glob = value.get("path_glob")
    if path_glob is None:
        path_globs = ()
    elif isinstance(path_glob, str):
        path_globs = (path_glob,)
    elif isinstance(path_glob, list) and all(isinstance(path, str) for path in path_glob):
        path_globs = tuple(path_glob)
    else:
        raise PolicyConfigError(f"{source_path}: match path_glob must be a string or list of strings")
    for pattern in path_globs:
        _validate_path_glob(pattern, source_path)
    argv_prefix = value.get("argv_prefix", ())
    if not isinstance(argv_prefix, list) or not all(
        isinstance(item, str) and item for item in argv_prefix
    ):
        if "argv_prefix" in value:
            raise PolicyConfigError(
                f"{source_path}: match argv_prefix must be a list of non-empty strings"
            )
        argv_prefix = ()
    try:
        return PolicyMatcher(
            tool=value.get("tool"),
            operation=value.get("operation"),
            path_globs=path_globs,
            environment=value.get("environment"),
            network_requested=value.get("network_requested"),
            command_regex=value.get("command_regex"),
            capability=value.get("capability"),
            executable=value.get("executable"),
            argv_prefix=tuple(argv_prefix),
            subject=value.get("subject"),
        )
    except re.error as error:
        raise PolicyConfigError(f"{source_path}: invalid command_regex: {error}") from error


def _validate_path_glob(pattern: str, source_path: str) -> None:
    error = None
    windows_path = PureWindowsPath(pattern)
    if not pattern:
        error = "must not be empty"
    elif "\x00" in pattern:
        error = "must not contain NUL"
    elif PurePosixPath(pattern).is_absolute() or windows_path.root or windows_path.drive:
        error = "must be workspace-relative"
    elif ".." in re.split(r"[\\/]", pattern):
        error = "must not contain '..' traversal"
    elif not _has_valid_glob_brackets(pattern):
        error = "has malformed bracket syntax"
    if error is not None:
        raise PolicyConfigError(f"{source_path}: invalid match path_glob {pattern!r}: {error}")


def _has_valid_glob_brackets(pattern: str) -> bool:
    index = 0
    while index < len(pattern):
        character = pattern[index]
        if character == "]":
            return False
        if character != "[":
            index += 1
            continue
        class_index = index + 1
        if class_index < len(pattern) and pattern[class_index] in {"!", "^"}:
            class_index += 1
        if class_index < len(pattern) and pattern[class_index] == "]":
            class_index += 1
        closing_index = pattern.find("]", class_index)
        if closing_index == -1:
            return False
        index = closing_index + 1
    return True


@lru_cache(maxsize=256)
def _compiled_segment_glob(pattern: str) -> re.Pattern[str]:
    return re.compile(fnmatch.translate(pattern))


@lru_cache(maxsize=1024)
def _workspace_glob_matches(path: str, pattern: str) -> bool:
    windows_pattern = PureWindowsPath(pattern)
    if PurePosixPath(pattern).is_absolute() or windows_pattern.root or windows_pattern.drive:
        return False
    path_parts = tuple(part for part in str(path).replace("\\", "/").split("/") if part)
    pattern_parts = tuple(part for part in str(pattern).replace("\\", "/").split("/") if part)

    @lru_cache(maxsize=None)
    def matches(path_index: int, pattern_index: int) -> bool:
        if pattern_index == len(pattern_parts):
            return path_index == len(path_parts)
        current_pattern = pattern_parts[pattern_index]
        if current_pattern == "**":
            return matches(path_index, pattern_index + 1) or (
                path_index < len(path_parts) and matches(path_index + 1, pattern_index)
            )
        return (
            path_index < len(path_parts)
            and _compiled_segment_glob(current_pattern).fullmatch(path_parts[path_index]) is not None
            and matches(path_index + 1, pattern_index + 1)
        )

    return matches(0, 0)


def build_policy_request(
    *,
    request_id,
    tool_name,
    args,
    environment,
    read_only,
    paths=(),
    capabilities=(),
    subject="agent",
):
    operation_by_tool = {
        "list_files": "read",
        "read_file": "read",
        "search": "read",
        "run_shell": "execute",
        "run_process": "execute",
        "write_file": "write",
        "patch_file": "write",
        "delegate": "read",
    }
    normalized_tool_name = str(tool_name)
    argv = tuple(str(value) for value in args.get("argv", ()))
    normalized_capabilities = tuple(str(value) for value in capabilities)
    command = str(args.get("command", "")).strip()
    if not command and argv:
        command = shlex.join(argv)
    return PolicyRequest(
        request_id=str(request_id),
        tool_name=normalized_tool_name,
        operation=operation_by_tool.get(normalized_tool_name, "execute"),
        command=command or None,
        paths=tuple(str(path).replace("\\", "/") for path in paths),
        environment=str(environment),
        network_requested=args.get("network", False) is True,
        read_only=bool(read_only),
        metadata={"capabilities": list(normalized_capabilities)},
        capability=normalized_capabilities[0] if normalized_capabilities else "",
        capabilities=normalized_capabilities,
        executable=argv[0] if argv else None,
        argv=argv,
        subject=str(subject),
    )


def _raw_root_recursive_remove(command: str) -> bool:
    command_markers = (
        (re.compile(r"(?i)(?<![\w.-])rm(?:\.exe)?(?![\w.-])"), r"(?i)(?:--recursive|-[A-Za-z]*r[A-Za-z]*)"),
        (re.compile(r"(?i)(?<![\w.-])remove-item(?![\w.-])"), r"(?i)-recurse(?![\w-])"),
        (re.compile(r"(?i)(?<![\w.-])(?:del|erase|rd|rmdir)(?:\.exe)?(?![\w.-])"), r"(?i)/[A-Za-z]*s[A-Za-z]*"),
    )
    root_pattern = re.compile(
        r'''(?i)(?<![\w./:\\-])["']?(?:/+(?:\./+)*(?:\*|\*\.\*)?|'''
        r'''[A-Za-z]:[\\/](?:\*|\*\.\*)?)["']?(?![\w./:\\*-])'''
    )
    for command_marker, recursive_pattern in command_markers:
        for match in command_marker.finditer(command):
            tail = command[match.end() : match.end() + 512]
            if re.search(recursive_pattern, tail) and root_pattern.search(tail):
                return True
    return False


def _raw_system_destroy(command: str) -> bool:
    catastrophic_markers = (
        r"(?i)(?<![\w.-])mkfs(?:\.[A-Za-z0-9_-]+)?(?![\w.-])",
        r"(?i)(?<![\w.-])newfs(?:_[A-Za-z0-9_-]+)?(?![\w.-])",
        r"(?i)(?<![\w.-])diskpart(?:\.exe)?(?![\w.-])",
        r"(?i)(?<![\w.-])format\.com(?![\w.-])",
        r"(?i)(?<![\w.-])format(?=\s+['\"]?[A-Za-z]:)",
        r"(?i)(?<![\w.-])(?:format-volume|clear-disk|initialize-disk)(?![\w.-])",
        r"(?i)(?<![\w.-])shutdown(?:\.exe)?(?![\w.-])",
        r"(?i)(?<![\w.-])reboot(?:\.exe)?(?![\w.-])",
        r"(?i)(?<![\w.-])(?:restart-computer|stop-computer)(?![\w.-])",
        r"(?i)(?<![\w.-])(?:poweroff|halt)(?:\.exe)?(?![\w.-])",
        r"(?i)(?<![\w.-])systemctl(?:\.exe)?(?![\w.-])(?:\s+--[\w-]+(?:=\S+)?)*\s+poweroff(?![\w.-])",
        r":\(\)\s*\{\s*:\|:&\s*\};:",
    )
    if any(re.search(pattern, command) for pattern in catastrophic_markers):
        return True
    encoded_command = re.search(
        r"(?is)(?<![\w.-])(?:powershell|pwsh)(?:\.exe)?(?![\w.-])"
        r"[\s\S]{0,512}?(?<!\w)-(?:encodedcommand|enc)(?!\w)",
        command,
    )
    return encoded_command is not None or _raw_root_recursive_remove(command)


def _raw_docker_escape(command: str) -> bool:
    docker_invocation = re.search(
        r"(?i)(?<![\w.-])(?:docker|docker-compose)(?:\.exe)?(?![\w.-])",
        command,
    )
    if docker_invocation is None:
        return False
    normalized = command.replace("\\", "/")
    docker_markers = (
        r"(?i)(?<![\w-])--privileged(?:=(?:true|1))?(?![\w-])",
        r'''(?i)(?<![\w-])--net(?:work)?(?:=|\s+)["']?host["']?(?![\w-])''',
        r"(?i)(?:/var/run|/run)/docker\.sock(?![\w.-])",
        r"(?i)//\./pipe/docker_engine(?![\w.-])",
        r'''(?i)(?<![\w-])(?:-v|--volume)(?:=|\s+)["']?'''
        r'''(?:/+(?:\./+)*|[A-Za-z]:/)["']?:''',
        r'''(?is)(?<![\w-])--mount(?:=|\s+)[\s\S]{0,512}?'''
        r'''(?:source|src)\s*=\s*["']?(?:/+(?:\./+)*|[A-Za-z]:/)'''
        r'''["']?(?=,|\s|$)''',
    )
    return any(re.search(pattern, normalized) for pattern in docker_markers)


def _split_shell_segments(command: str) -> tuple[list[str], list[str]]:
    segments = []
    substitutions = []
    current = []
    quote = None
    index = 0
    while index < len(command):
        character = command[index]
        if quote == "'":
            current.append(character)
            if character == quote:
                quote = None
            index += 1
            continue
        if character in {'"', "'"}:
            current.append(character)
            if quote is None:
                quote = character
            elif quote == character:
                quote = None
            index += 1
            continue
        if character == "$" and index + 1 < len(command) and command[index + 1] == "(":
            payload, end_index = _extract_command_substitution(command, index)
            if payload is not None:
                substitutions.append(payload)
                current.append(" ")
                index = end_index
                continue
        if character == "`":
            end_index = command.find("`", index + 1)
            if end_index != -1:
                substitutions.append(command[index + 1 : end_index])
                current.append(" ")
                index = end_index + 1
                continue
        if quote is None and (character in ";&|" or character in "\r\n"):
            segment = "".join(current).strip()
            if segment:
                segments.append(segment)
            current = []
            index += 1
            if character in "&|" and index < len(command) and command[index] == character:
                index += 1
            if character == "\r" and index < len(command) and command[index] == "\n":
                index += 1
            continue
        current.append(character)
        index += 1
    segment = "".join(current).strip()
    if segment:
        segments.append(segment)
    return segments, substitutions


def _extract_command_substitution(command: str, start_index: int) -> tuple[str | None, int]:
    depth = 1
    quote = None
    index = start_index + 2
    while index < len(command):
        character = command[index]
        if quote == "'":
            if character == quote:
                quote = None
            index += 1
            continue
        if character in {'"', "'"}:
            if quote is None:
                quote = character
            elif quote == character:
                quote = None
            index += 1
            continue
        if quote is None and character == "(":
            depth += 1
        elif quote is None and character == ")":
            depth -= 1
            if depth == 0:
                return command[start_index + 2 : index], index + 1
        index += 1
    return None, start_index + 1


def _tokenize_shell_segment(segment: str) -> tuple[str, ...]:
    tokens = []
    current = []
    quote = None
    for character in segment:
        if quote is not None:
            if character == quote:
                quote = None
            else:
                current.append(character)
            continue
        if character in {'"', "'"}:
            quote = character
        elif character.isspace():
            if current:
                tokens.append("".join(current))
                current = []
        else:
            current.append(character)
    if current:
        tokens.append("".join(current))
    return tuple(tokens)


def _executable_name(token: str) -> str:
    name = str(token).replace("\\", "/").rsplit("/", 1)[-1].lower()
    return name[:-4] if name.endswith(".exe") else name


def _wrapper_payload(tokens: tuple[str, ...]) -> str | None:
    if not tokens:
        return None
    executable = _executable_name(tokens[0])
    if executable in {"powershell", "pwsh"}:
        options = {"-command", "-c"}
    elif executable == "cmd":
        options = {"/c", "/k"}
    elif executable in {"sh", "bash", "zsh"}:
        options = {"-c"}
    else:
        return None
    for index, token in enumerate(tokens[1:], start=1):
        if token.lower() in options and index + 1 < len(tokens):
            return " ".join(tokens[index + 1 :])
    return None


def _executable_token_groups(command: str, depth: int = 0) -> tuple[tuple[str, ...], ...]:
    if depth >= 8:
        return ()
    segments, substitutions = _split_shell_segments(command)
    groups = []
    for segment in segments:
        tokens = _tokenize_shell_segment(segment)
        if not tokens:
            continue
        payload = _wrapper_payload(tokens)
        if payload is None:
            groups.append(tokens)
        else:
            groups.extend(_executable_token_groups(payload, depth + 1))
    for substitution in substitutions:
        groups.extend(_executable_token_groups(substitution, depth + 1))
    return tuple(groups)


def _subcommand_after_global_options(
    tokens: tuple[str, ...],
    *,
    value_options: frozenset[str],
) -> tuple[str | None, tuple[str, ...]]:
    index = 1
    while index < len(tokens):
        token = tokens[index]
        lowered = token.lower()
        if lowered == "--":
            index += 1
            break
        if lowered in value_options:
            index += 2
            continue
        if any(lowered.startswith(option + "=") for option in value_options if option.startswith("--")):
            index += 1
            continue
        if lowered.startswith("-"):
            if lowered.startswith("-c") and lowered != "-c":
                index += 1
                continue
            index += 1
            continue
        return lowered, tokens[index + 1 :]
    if index < len(tokens):
        return tokens[index].lower(), tokens[index + 1 :]
    return None, ()


def _git_subcommand(tokens: tuple[str, ...]) -> tuple[str | None, tuple[str, ...]]:
    return _subcommand_after_global_options(
        tokens,
        value_options=frozenset(
            {
                "-c",
                "-C".lower(),
                "--config-env",
                "--exec-path",
                "--git-dir",
                "--namespace",
                "--work-tree",
            }
        ),
    )


def _docker_subcommand(tokens: tuple[str, ...]) -> tuple[str | None, tuple[str, ...]]:
    return _subcommand_after_global_options(
        tokens,
        value_options=frozenset(
            {
                "--config",
                "--context",
                "--host",
                "-h",
                "--log-level",
            }
        ),
    )


def _is_recursive_option(token: str) -> bool:
    lowered = token.lower()
    return lowered in {"--recursive", "-recurse"} or (
        lowered.startswith("-") and not lowered.startswith("--") and "r" in lowered[1:]
    )


def _is_force_option(token: str) -> bool:
    lowered = token.lower()
    return lowered == "--force" or (
        lowered.startswith("-") and not lowered.startswith("--") and "f" in lowered[1:]
    )


def _is_root_path(token: str) -> bool:
    normalized = str(token).strip().replace("\\", "/").lower()
    if normalized.endswith("*.*"):
        normalized = normalized[:-3]
    elif normalized.endswith("*"):
        normalized = normalized[:-1]
    return re.fullmatch(r"/(?:\./)*", normalized) is not None or re.fullmatch(
        r"[a-z]:/", normalized
    ) is not None


def _deletion_categories(executable: str, arguments: tuple[str, ...]) -> set[str]:
    categories = set()
    if executable == "rm":
        recursive = any(_is_recursive_option(token) for token in arguments)
        targets = [token for token in arguments if not token.startswith("-")]
    elif executable == "remove-item":
        recursive = any(token.lower() == "-recurse" for token in arguments)
        targets = [token for token in arguments if not token.startswith("-")]
    elif executable in {"del", "erase", "rd", "rmdir"}:
        recursive = any(token.lower().startswith("/") and "s" in token.lower()[1:] for token in arguments)
        targets = [token for token in arguments if not token.startswith("/")]
    else:
        return categories
    if recursive:
        categories.add("cleanup")
        if any(_is_root_path(token) for token in targets):
            categories.add("system_destroy")
    return categories


def _docker_source_is_escape(source: str) -> bool:
    normalized = str(source).strip().replace("\\", "/").lower()
    return (
        normalized in {"/", "/var/run/docker.sock", "/run/docker.sock", "//./pipe/docker_engine"}
        or re.fullmatch(r"[a-z]:/", normalized) is not None
    )


def _docker_volume_is_escape(value: str) -> bool:
    normalized = str(value).replace("\\", "/").lower()
    if any(
        socket in normalized
        for socket in ("/var/run/docker.sock", "/run/docker.sock", "//./pipe/docker_engine")
    ):
        return True
    return normalized.startswith("/:") or re.match(r"^[a-z]:/:", normalized) is not None


def _docker_mount_is_escape(value: str) -> bool:
    fields = {}
    for mount_field in str(value).split(","):
        key, separator, field_value = mount_field.partition("=")
        if separator:
            fields[key.strip().lower()] = field_value.strip()
    source = fields.get("source", fields.get("src", ""))
    return bool(source) and _docker_source_is_escape(source)


def _docker_run_is_escape(arguments: tuple[str, ...]) -> bool:
    value_options = {
        "--add-host",
        "--cpus",
        "--entrypoint",
        "--env",
        "-e",
        "--hostname",
        "--label",
        "-l",
        "--memory",
        "--name",
        "--publish",
        "-p",
        "--user",
        "-u",
        "--workdir",
        "-w",
    }
    index = 0
    while index < len(arguments):
        token = arguments[index]
        lowered = token.lower()
        if lowered == "--" or not lowered.startswith("-"):
            break
        if lowered == "--privileged" or lowered in {"--privileged=true", "--privileged=1"}:
            return True
        if lowered in {"--network", "--net"} and index + 1 < len(arguments):
            if arguments[index + 1].lower() == "host":
                return True
            index += 2
            continue
        if lowered in {"--network=host", "--net=host"}:
            return True
        if lowered in {"-v", "--volume"} and index + 1 < len(arguments):
            if _docker_volume_is_escape(arguments[index + 1]):
                return True
            index += 2
            continue
        if lowered.startswith("--volume=") and _docker_volume_is_escape(token.partition("=")[2]):
            return True
        if lowered == "--mount" and index + 1 < len(arguments):
            if _docker_mount_is_escape(arguments[index + 1]):
                return True
            index += 2
            continue
        if lowered.startswith("--mount=") and _docker_mount_is_escape(token.partition("=")[2]):
            return True
        if lowered in value_options and index + 1 < len(arguments):
            index += 2
            continue
        index += 1
    return False


def _classify_token_group(tokens: tuple[str, ...]) -> set[str]:
    if not tokens:
        return set()
    categories = set()
    executable = _executable_name(tokens[0])
    arguments = tokens[1:]

    if executable in {
        "curl",
        "wget",
        "invoke-webrequest",
        "iwr",
        "invoke-restmethod",
        "irm",
        "scp",
        "rsync",
    }:
        categories.add("remote")

    if executable == "git":
        subcommand, subcommand_arguments = _git_subcommand(tokens)
        if subcommand in {"clone", "pull", "fetch", "push"}:
            categories.add("remote")
        if subcommand == "clean" and any(_is_force_option(token) for token in subcommand_arguments):
            categories.add("cleanup")

    if executable in {"pip", "pip3"} and arguments[:1] == ("install",):
        categories.add("package_install")
    elif executable in {"python", "python3"} and arguments[:3] == ("-m", "pip", "install"):
        categories.add("package_install")
    elif executable == "uv" and (
        arguments[:1] == ("add",) or arguments[:2] == ("pip", "install")
    ):
        categories.add("package_install")
    elif executable == "npm" and arguments[:1] in {("install",), ("i",)}:
        categories.add("package_install")
    elif executable == "yarn" and arguments[:1] == ("add",):
        categories.add("package_install")
    elif executable == "pnpm" and arguments[:1] in {("add",), ("install",)}:
        categories.add("package_install")

    if executable == "alembic" and arguments[:1] == ("upgrade",):
        categories.add("migration")
    elif executable in {"python", "python3"}:
        if arguments[:3] == ("-m", "alembic", "upgrade"):
            categories.add("migration")
        elif len(arguments) >= 2 and _executable_name(arguments[0]) == "manage.py" and arguments[1] == "migrate":
            categories.add("migration")
    elif executable == "manage.py" and arguments[:1] == ("migrate",):
        categories.add("migration")
    elif executable == "prisma" and arguments[:1] == ("migrate",):
        categories.add("migration")
    elif executable == "rails" and arguments[:1] == ("db:migrate",):
        categories.add("migration")
    elif executable == "bundle" and arguments[:3] == ("exec", "rails", "db:migrate"):
        categories.add("migration")

    categories.update(_deletion_categories(executable, arguments))

    if executable == "docker":
        subcommand, subcommand_arguments = _docker_subcommand(tokens)
        if subcommand in {"run", "create"} and _docker_run_is_escape(subcommand_arguments):
            categories.add("docker_escape")

    if executable == "mkfs" or executable.startswith("mkfs.") or executable in {
        "newfs",
        "diskpart",
        "format-volume",
        "clear-disk",
        "initialize-disk",
    }:
        categories.add("system_destroy")
    elif executable == "format" and arguments and re.fullmatch(r"[A-Za-z]:", arguments[0]):
        categories.add("system_destroy")
    elif executable == "shutdown" and not any(token.lower() in {"/a", "-c"} for token in arguments):
        categories.add("system_destroy")
    elif executable == "reboot":
        categories.add("system_destroy")
    elif re.fullmatch(r":\(\)\s*\{\s*:\|:&\s*\};:", " ".join(tokens)):
        categories.add("system_destroy")
    return categories


@lru_cache(maxsize=256)
def _builtin_command_categories(command: str) -> frozenset[str]:
    categories = set()
    if _raw_system_destroy(command):
        categories.add("system_destroy")
    if _raw_docker_escape(command):
        categories.add("docker_escape")
    for tokens in _executable_token_groups(command):
        categories.update(_classify_token_group(tokens))
    return frozenset(categories)


BUILTIN_COMMAND_RULE_CATEGORIES = {
    "builtin.remote.command": "remote",
    "builtin.package.install": "package_install",
    "builtin.database.migration": "migration",
    "builtin.broad.cleanup": "cleanup",
    "builtin.system.destroy": "system_destroy",
    "builtin.docker.escape": "docker_escape",
}


def _is_strict_safe_shell_command(command: str) -> bool:
    command = str(command)
    if SAFE_SHELL_COMMAND_PATTERN.fullmatch(command) is not None:
        return True
    if UNSAFE_SHELL_METACHARACTER_PATTERN.search(command):
        return False
    tokens = _tokenize_shell_segment(command)
    if len(tokens) >= 3 and _executable_name(tokens[0]) == "uv" and tokens[1].lower() == "run":
        if not _is_trusted_bare_executable(tokens[0], "uv"):
            return False
        tokens = tokens[2:]
    if len(tokens) < 2 or not _is_trusted_bare_executable(tokens[0], "ruff"):
        return False
    if any(_shell_token_references_outside_workspace(token) for token in tokens):
        return False

    subcommand = tokens[1].lower()
    arguments = tokens[2:]
    option_names = {
        token.lower().partition("=")[0]
        for token in arguments
        if token.startswith("-")
    }
    if subcommand == "check":
        return not option_names.intersection(RUFF_CHECK_MUTATING_OPTIONS)
    if subcommand == "format":
        return "--check" in option_names
    return False


def _is_strict_safe_process(request: PolicyRequest) -> bool:
    tokens = list(request.argv)
    if not tokens:
        return False
    executable = _executable_name(tokens[0])
    if executable in {"python", "python3"} and len(tokens) >= 3 and tokens[1:3] == ["-m", "pytest"]:
        tokens = ["pytest", *tokens[3:]]
    return _is_strict_safe_shell_command(shlex.join(tokens))


def _is_trusted_bare_executable(token: str, executable: str) -> bool:
    return str(token).lower() in {executable, f"{executable}.exe"}


def _shell_token_references_outside_workspace(token: str) -> bool:
    candidates = [str(token)]
    if "=" in token:
        candidates.append(token.partition("=")[2])
    for candidate in candidates:
        candidate = candidate.strip()
        if not candidate:
            continue
        normalized = candidate.replace("\\", "/")
        windows_path = PureWindowsPath(candidate)
        if (
            candidate.startswith("~")
            or PurePosixPath(normalized).is_absolute()
            or bool(windows_path.drive)
            or bool(windows_path.root)
            or ".." in PurePosixPath(normalized).parts
        ):
            return True
    return False


def _credential_write_matches(request: PolicyRequest) -> bool:
    if request.operation != "write":
        return False
    return any(
        _workspace_glob_matches(path.lower(), pattern)
        for path in request.paths
        for pattern in CREDENTIAL_PATH_GLOBS
    )


def _builtin_rule_matches(rule: PolicyRule, request: PolicyRequest) -> bool:
    if rule.rule_id == "builtin.credential.write":
        return _credential_write_matches(request)
    if rule.rule_id == "builtin.safe.tests":
        return (
            request.tool_name == "run_shell"
            and bool(request.command)
            and _is_strict_safe_shell_command(request.command)
        )
    if rule.rule_id == "builtin.safe.process":
        return request.tool_name == "run_process" and _is_strict_safe_process(request)
    if not rule.match.matches(request):
        return False
    if rule.rule_id == "builtin.shell.catch-all":
        return (
            request.tool_name == "run_shell"
            and bool(request.command)
            and not _is_strict_safe_shell_command(request.command)
        )
    category = BUILTIN_COMMAND_RULE_CATEGORIES.get(rule.rule_id)
    if category is None:
        return True
    if request.tool_name not in {"run_shell", "run_process"} or not request.command:
        return False
    return category in _builtin_command_categories(request.command)


def build_builtin_rules(active_policy_path):
    rules = [
        _builtin_rule(
            "builtin.network.request",
            PolicyEffect.ASK,
            "Network requests require approval",
            network_requested=True,
        ),
        _builtin_rule(
            "builtin.remote.command",
            PolicyEffect.ASK,
            "Remote-capable commands require approval",
        ),
        _builtin_rule(
            "builtin.package.install",
            PolicyEffect.ASK,
            "Package installation requires approval",
        ),
        _builtin_rule(
            "builtin.database.migration",
            PolicyEffect.ASK,
            "Database migrations require approval",
        ),
        _builtin_rule(
            "builtin.broad.cleanup",
            PolicyEffect.ASK,
            "Broad recursive deletion or cleanup requires approval",
        ),
        _builtin_rule(
            "builtin.system.destroy",
            PolicyEffect.DENY,
            "Destructive system command denied",
        ),
        _builtin_rule(
            "builtin.docker.escape",
            PolicyEffect.DENY,
            "Docker host escape configuration denied",
        ),
        _builtin_rule(
            "builtin.credential.write",
            PolicyEffect.ASK,
            "Writing credential-like files requires approval",
        ),
        _builtin_rule(
            "builtin.shell.catch-all",
            PolicyEffect.ASK,
            "Unrecognized shell commands require approval",
        ),
        _builtin_rule(
            "builtin.safe.tests",
            PolicyEffect.ALLOW,
            "Safe test and lint command",
            tool="run_shell",
        ),
        _builtin_rule(
            "builtin.safe.process",
            PolicyEffect.ALLOW,
            "Safe structured test or lint process",
            tool="run_process",
        ),
    ]
    if active_policy_path is not None:
        normalized_active_path = str(active_policy_path).replace("\\", "/")
        rules.append(
            _builtin_rule(
                "builtin.active-policy.write",
                PolicyEffect.ASK,
                "Writing the active policy requires approval",
                operation="write",
                path_globs=(normalized_active_path,),
            )
        )
    return tuple(rules)


def _builtin_rule(rule_id, effect, reason, **matcher_fields) -> PolicyRule:
    return PolicyRule(
        rule_id=rule_id,
        effect=effect,
        risk_level={
            PolicyEffect.ALLOW: RiskLevel.LOW,
            PolicyEffect.ASK: RiskLevel.HIGH,
            PolicyEffect.DENY: RiskLevel.CRITICAL,
        }[effect],
        reason=reason,
        priority=0,
        mandatory=True,
        match=PolicyMatcher(**matcher_fields),
    )


class PolicyEngine:
    def __init__(
        self,
        *,
        builtin_rules=(),
        project_rules=(),
        builtin_version=None,
        project_policy_path=None,
        project_policy_fingerprint=None,
    ):
        self.builtin_rules = tuple(builtin_rules)
        self.project_rules = tuple(project_rules)
        self.builtin_version = builtin_version
        self.project_policy_path = project_policy_path
        self.project_policy_fingerprint = project_policy_fingerprint

    @classmethod
    def from_project(cls, policy_path, *, active_policy_path=None):
        loaded = load_project_policy(policy_path)
        if active_policy_path is None:
            active_policy_path = policy_path
        return cls(
            builtin_rules=build_builtin_rules(active_policy_path),
            project_rules=loaded.rules,
            builtin_version=BUILTIN_POLICY_VERSION,
            project_policy_path=loaded.source_path,
            project_policy_fingerprint=loaded.fingerprint,
        )

    def describe(self):
        return {
            "builtin_version": self.builtin_version,
            "project_policy_path": self.project_policy_path,
            "project_policy_fingerprint": self.project_policy_fingerprint,
        }

    def evaluate(self, request: PolicyRequest, *, legacy_risky: bool = False) -> PolicyDecision:
        if request.read_only and request.operation in {"write", "execute"}:
            return PolicyDecision(
                decision_id=f"{request.request_id}:builtin.read-only",
                effect=PolicyEffect.DENY,
                rule_id="builtin.read-only",
                risk_level=RiskLevel.CRITICAL,
                reason="Read-only agents cannot mutate the workspace or execute shell commands",
                overridable=False,
                metadata={"source": "builtin", "mandatory": True},
            )
        candidates = []
        for rule in self.builtin_rules:
            if _builtin_rule_matches(rule, request):
                candidates.append((self._builtin_band(rule), rule))
        for rule in self.project_rules:
            if rule.match.matches(request):
                candidates.append((self._project_band(rule), rule))

        if candidates:
            _, winning_rule = min(candidates, key=lambda candidate: (-candidate[0], -candidate[1].priority, candidate[1].rule_id))
            return self._decision(request, winning_rule)

        fallback = PolicyRule(
            rule_id="legacy.risky" if legacy_risky else "legacy.safe",
            effect=PolicyEffect.ASK if legacy_risky else PolicyEffect.ALLOW,
            risk_level=RiskLevel.HIGH if legacy_risky else RiskLevel.LOW,
            reason="Legacy risky fallback" if legacy_risky else "Legacy safe fallback",
            priority=0,
            mandatory=False,
            match=PolicyMatcher(),
        )
        return self._decision(request, fallback)

    @staticmethod
    def _builtin_band(rule: PolicyRule) -> int:
        if rule.mandatory and rule.effect == PolicyEffect.DENY:
            return 600
        if rule.mandatory and rule.effect == PolicyEffect.ASK:
            return 400
        return 100

    @staticmethod
    def _project_band(rule: PolicyRule) -> int:
        if rule.effect == PolicyEffect.DENY:
            return 500
        if rule.effect == PolicyEffect.ASK:
            return 300
        return 200

    @staticmethod
    def _decision(request: PolicyRequest, rule: PolicyRule) -> PolicyDecision:
        return PolicyDecision(
            decision_id=f"{request.request_id}:{rule.rule_id}",
            effect=rule.effect,
            rule_id=rule.rule_id,
            risk_level=rule.risk_level,
            reason=rule.reason,
            overridable=rule.effect == PolicyEffect.ASK,
            metadata={"source": "builtin", "mandatory": True} if rule.mandatory else {},
        )
