from pico.model_protocol import CompletionResult, normalize_completion


def test_normalize_completion_wraps_legacy_text_and_metadata():
    result = normalize_completion(
        "<final>ok</final>",
        metadata={"input_tokens": 3, "provider": "fake"},
        latency_ms=25,
    )

    assert result.text == "<final>ok</final>"
    assert result.latency_ms == 25
    assert result.to_metadata()["input_tokens"] == 3
    assert result.to_metadata()["provider"] == "fake"


def test_normalize_completion_preserves_structured_result_fields():
    completion = CompletionResult(
        text="<final>done</final>",
        output_tokens=7,
        latency_ms=12,
        finish_reason="stop",
        metadata={"provider": "structured"},
    )

    result = normalize_completion(
        completion,
        metadata={"request_id": "req-1", "provider": "fallback"},
        latency_ms=99,
    )

    assert result.text == "<final>done</final>"
    assert result.output_tokens == 7
    assert result.latency_ms == 12
    assert result.finish_reason == "stop"
    assert result.to_metadata()["request_id"] == "req-1"
    assert result.to_metadata()["provider"] == "structured"
