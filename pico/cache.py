"""Management of Pico-owned Docker dependency cache volumes."""

import subprocess
from dataclasses import dataclass


CACHE_VOLUME_PREFIX = "pico-cache-"


@dataclass(frozen=True)
class CacheVolume:
    name: str

    def __post_init__(self):
        if not self.name.startswith(CACHE_VOLUME_PREFIX):
            raise ValueError("cache volume must use the Pico cache prefix")

    def to_dict(self):
        return {"name": self.name}


class CacheManager:
    def __init__(self, runner=None, timeout_seconds=10):
        self.runner = runner or subprocess.run
        self.timeout_seconds = int(timeout_seconds)

    def list(self):
        result = self._run(
            [
                "docker",
                "volume",
                "ls",
                "--filter",
                f"name={CACHE_VOLUME_PREFIX}",
                "--format",
                "{{.Name}}",
            ]
        )
        if result.returncode != 0:
            raise RuntimeError(result.stderr.strip() or "could not list cache volumes")
        names = sorted(
            {
                name.strip()
                for name in result.stdout.splitlines()
                if name.strip().startswith(CACHE_VOLUME_PREFIX)
            }
        )
        return tuple(CacheVolume(name) for name in names)

    def prune(self):
        removed = []
        failed = []
        for volume in self.list():
            result = self._run(["docker", "volume", "rm", volume.name])
            if result.returncode == 0:
                removed.append(volume.name)
            else:
                failed.append(volume.name)
        return {"removed": removed, "failed": failed}

    def _run(self, command):
        return self.runner(
            command,
            capture_output=True,
            text=True,
            timeout=self.timeout_seconds,
            shell=False,
        )
