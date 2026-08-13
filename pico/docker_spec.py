"""Shared Docker isolation, labels, and dependency-cache mount specifications."""

import hashlib
import time
from pathlib import Path


CACHE_TARGETS = {
    "uv": "/home/pico/.cache/uv",
    "pip": "/home/pico/.cache/pip",
    "npm": "/home/pico/.npm",
    "maven": "/home/pico/.m2/repository",
}


def stable_id(value, length=16):
    return hashlib.sha256(str(value).encode("utf-8")).hexdigest()[:length]


def managed_labels(run_id, project_root, *, resource_kind, ttl_seconds=86400):
    return {
        "pico.managed": "true",
        "pico.run_id": str(run_id or "adhoc"),
        "pico.project_id": stable_id(Path(project_root).resolve()),
        "pico.resource_kind": str(resource_kind),
        "pico.expires_at": str(int(time.time()) + int(ttl_seconds)),
    }


def label_arguments(labels):
    arguments = []
    for key, value in sorted(dict(labels).items()):
        arguments.extend(["--label", f"{key}={value}"])
    return arguments


def cache_volume_specs(image_identity, cache_mode):
    if cache_mode == "off":
        return ()
    if cache_mode not in {"read", "read-write"}:
        raise ValueError("cache_mode must be off, read, or read-write")
    image_key = stable_id(image_identity, 20)
    read_only = cache_mode == "read"
    return tuple(
        {
            "tool": tool,
            "name": f"pico-cache-{image_key}-{tool}",
            "target": target,
            "read_only": read_only,
        }
        for tool, target in CACHE_TARGETS.items()
    )


def cache_mount_arguments(image_identity, cache_mode):
    arguments = []
    for spec in cache_volume_specs(image_identity, cache_mode):
        mount = (
            f"type=volume,source={spec['name']},target={spec['target']}"
            + (",readonly" if spec["read_only"] else "")
        )
        arguments.extend(["--mount", mount])
    return arguments


def isolation_arguments(config, *, network, labels):
    return [
        "--network",
        "bridge" if network else "none",
        "--read-only",
        "--user",
        "1000:1000",
        "--cpus",
        str(config.cpus),
        "--memory",
        f"{config.memory_mb}m",
        "--pids-limit",
        str(config.pids_limit),
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges",
        "--tmpfs",
        "/tmp:rw,nosuid,nodev,noexec,size=256m",
        "--tmpfs",
        "/home/pico:rw,nosuid,nodev,size=256m",
        *label_arguments(labels),
    ]
