import json
import sys

import pytest

from pico.process_protocol import ProcessRequest
from pico.verification import (
    VerificationCommand,
    VerificationContract,
    discover_verification_contract,
    load_verification_contract,
)


def test_verification_contract_round_trips_structured_commands():
    contract = VerificationContract(
        source="repository",
        expected_paths=("pico/**",),
        forbidden_paths=(".pico/**",),
        commands=(
            VerificationCommand(
                id="pytest",
                request=ProcessRequest(argv=("python", "-m", "pytest", "-q")),
            ),
        ),
        required_artifacts=("report.json",),
        max_repair_rounds=2,
    )

    restored = VerificationContract.from_dict(contract.to_dict())

    assert restored == contract
    assert restored.commands[0].request.network is False


def test_verification_contract_rejects_unbounded_repair():
    try:
        VerificationContract(source="model", max_repair_rounds=11)
    except ValueError as error:
        assert "max_repair_rounds" in str(error)
    else:
        raise AssertionError("unbounded repair budget was accepted")


def test_repository_verification_config_loads_structured_offline_command(tmp_path):
    config = tmp_path / ".pico" / "verification.json"
    config.parent.mkdir()
    config.write_text(
        json.dumps(
            {
                "version": 1,
                "commands": [
                    {
                        "id": "pytest",
                        "argv": [sys.executable, "-m", "pytest", "-q"],
                        "timeout": 45,
                    }
                ],
                "max_repair_rounds": 4,
            }
        ),
        encoding="utf-8",
    )

    contract = load_verification_contract(
        tmp_path,
        max_repair_rounds=2,
        environment_type="local",
    )

    assert contract.source == "repository:.pico/verification.json"
    assert contract.commands[0].request.argv[0] == sys.executable
    assert contract.commands[0].request.timeout_seconds == 45
    assert contract.commands[0].request.network is False
    assert contract.max_repair_rounds == 2


def test_repository_verification_config_rejects_network(tmp_path):
    config = tmp_path / ".pico" / "verification.json"
    config.parent.mkdir()
    config.write_text(
        json.dumps(
            {
                "version": 1,
                "commands": [
                    {"id": "unsafe", "argv": ["python", "download.py"], "network": True}
                ],
            }
        ),
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="offline"):
        load_verification_contract(tmp_path)


def test_deterministic_python_probe_uses_structured_pytest(tmp_path):
    (tmp_path / "pyproject.toml").write_text("[project]\nname='demo'\n", encoding="utf-8")
    (tmp_path / "tests").mkdir()

    contract = discover_verification_contract(tmp_path, environment_type="local")

    assert contract.source == "detected:python"
    assert contract.commands[0].request.argv == (
        sys.executable,
        "-m",
        "pytest",
        "-q",
    )
    assert contract.commands[0].request.network is False
