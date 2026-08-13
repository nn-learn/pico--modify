import json
import subprocess

from pico.cache import CacheManager
from pico.cli import main


def test_cache_manager_lists_only_pico_cache_prefix(tmp_path):
    def runner(command, **kwargs):
        return subprocess.CompletedProcess(
            command,
            0,
            "pico-cache-b-uv\nunrelated\npico-cache-a-pip\n",
            "",
        )

    volumes = CacheManager(runner=runner).list()

    assert [volume.name for volume in volumes] == [
        "pico-cache-a-pip",
        "pico-cache-b-uv",
    ]


def test_cache_prune_never_removes_non_pico_volume():
    calls = []

    def runner(command, **kwargs):
        calls.append(command)
        if command[:3] == ["docker", "volume", "ls"]:
            return subprocess.CompletedProcess(
                command,
                0,
                "pico-cache-a-uv\nuser-volume\n",
                "",
            )
        return subprocess.CompletedProcess(command, 0, "", "")

    result = CacheManager(runner=runner).prune()

    assert result == {"removed": ["pico-cache-a-uv"], "failed": []}
    assert ["docker", "volume", "rm", "user-volume"] not in calls


def test_cache_cli_json_uses_manager_without_model_initialization(monkeypatch, capsys):
    monkeypatch.setattr(
        "pico.cache.CacheManager.list",
        lambda self: (),
    )

    exit_code = main(["cache", "list", "--json"])

    assert exit_code == 0
    assert json.loads(capsys.readouterr().out) == {"volumes": []}
