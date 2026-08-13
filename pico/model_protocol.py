"""Normalized model completion contract used by the agent runtime."""

from dataclasses import dataclass, field
from typing import Any, Mapping


@dataclass(frozen=True)
class CompletionResult:
    text: str
    input_tokens: int = 0
    output_tokens: int = 0
    cached_tokens: int = 0
    latency_ms: int = 0
    finish_reason: str = ""
    request_id: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_metadata(self):
        metadata = dict(self.metadata)
        values = {
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "cached_tokens": self.cached_tokens,
            "latency_ms": self.latency_ms,
            "finish_reason": self.finish_reason,
            "request_id": self.request_id,
        }
        for key, value in values.items():
            if value not in (0, "") or key not in metadata:
                metadata[key] = value
        return metadata


def normalize_completion(value, metadata: Mapping[str, Any] | None = None, latency_ms: int | None = None):
    fallback_metadata = dict(metadata or {})
    measured_latency = max(0, int(latency_ms or 0))

    if isinstance(value, CompletionResult):
        merged_metadata = dict(fallback_metadata)
        merged_metadata.update(value.metadata)
        return CompletionResult(
            text=value.text,
            input_tokens=value.input_tokens,
            output_tokens=value.output_tokens,
            cached_tokens=value.cached_tokens,
            latency_ms=value.latency_ms or measured_latency,
            finish_reason=value.finish_reason,
            request_id=value.request_id,
            metadata=merged_metadata,
        )

    return CompletionResult(
        text=str(value or ""),
        latency_ms=measured_latency,
        metadata=fallback_metadata,
    )
