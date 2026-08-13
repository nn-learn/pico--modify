import pytest

from pico.process_protocol import ProcessRequest


def test_process_request_normalizes_argv_and_serializes():
    request = ProcessRequest(
        argv=("python", "-m", "pytest", "-q"),
        cwd="tests",
        env={"PYTHONUTF8": "1"},
        inherit_env=("PATH",),
        timeout_seconds=45,
        network=False,
    )

    assert request.argv == ("python", "-m", "pytest", "-q")
    assert request.to_dict() == {
        "argv": ["python", "-m", "pytest", "-q"],
        "cwd": "tests",
        "env": {"PYTHONUTF8": "1"},
        "inherit_env": ["PATH"],
        "timeout_seconds": 45,
        "network": False,
        "stdin": None,
    }


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"argv": ()}, "argv must not be empty"),
        ({"argv": ("python\x00",)}, "argv must not contain NUL"),
        ({"argv": ("pytest",), "cwd": "../outside"}, "cwd must stay inside"),
        ({"argv": ("pytest",), "timeout_seconds": 0}, "timeout_seconds"),
        ({"argv": ("pytest",), "network": "false"}, "network must be a boolean"),
    ],
)
def test_process_request_rejects_ambiguous_or_unsafe_values(kwargs, message):
    with pytest.raises(ValueError, match=message):
        ProcessRequest(**kwargs)
