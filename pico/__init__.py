from .docker_environment import (
    DockerEnvironment,
    DockerEnvironmentError,
    SandboxConfig,
)
from .docker_session import (
    CleanupResult,
    HealthResult,
    SessionMetadata,
    TaskContainerSession,
)
from .doctor import Doctor, DoctorCheck, DoctorReport
from .cache import CacheManager, CacheVolume
from .report_html import build_report_html, write_report_html
from .environment import LocalEnvironment, ProcessResult, WorkspaceEnvironment
from .capabilities import Capability, CapabilityGrant, CapabilityRequest
from .change_set import ChangeEntry, ChangeSet, FileState
from .model_protocol import CompletionResult
from .process_protocol import ProcessRequest
from .policy import (
    PolicyDecision,
    PolicyEffect,
    PolicyEngine,
    PolicyRequest,
    PolicyRule,
    RiskLevel,
)
from .providers.clients import AnthropicCompatibleModelClient, FakeModelClient, OllamaModelClient, OpenAICompatibleModelClient
from .runtime import Pico, SessionStore
from .run_context import RunContext
from .verification import (
    VerificationCommand,
    VerificationCommandResult,
    VerificationContract,
    VerificationResult,
    discover_verification_contract,
    load_verification_contract,
)
from .workspace import WorkspaceContext

_CLI_EXPORTS = {
    "build_agent",
    "build_arg_parser",
    "build_welcome",
    "effective_sandbox_settings",
    "effective_runtime_settings",
    "main",
}


def __getattr__(name):
    if name in _CLI_EXPORTS:
        from . import cli

        value = getattr(cli, name)
        globals()[name] = value
        return value
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = [
    "AnthropicCompatibleModelClient",
    "CompletionResult",
    "ChangeEntry",
    "ChangeSet",
    "CleanupResult",
    "Capability",
    "CapabilityGrant",
    "CapabilityRequest",
    "CacheManager",
    "CacheVolume",
    "DockerEnvironment",
    "DockerEnvironmentError",
    "Doctor",
    "DoctorCheck",
    "DoctorReport",
    "FakeModelClient",
    "FileState",
    "LocalEnvironment",
    "HealthResult",
    "Pico",
    "PolicyDecision",
    "PolicyEffect",
    "PolicyEngine",
    "PolicyRequest",
    "PolicyRule",
    "ProcessResult",
    "ProcessRequest",
    "RiskLevel",
    "RunContext",
    "SandboxConfig",
    "SessionMetadata",
    "TaskContainerSession",
    "build_agent",
    "build_arg_parser",
    "build_report_html",
    "build_welcome",
    "effective_sandbox_settings",
    "main",
    "OllamaModelClient",
    "OpenAICompatibleModelClient",
    "SessionStore",
    "WorkspaceContext",
    "WorkspaceEnvironment",
    "write_report_html",
    "VerificationCommand",
    "VerificationCommandResult",
    "VerificationContract",
    "VerificationResult",
    "discover_verification_contract",
    "load_verification_contract",
]
