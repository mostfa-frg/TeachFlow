"""Fast local-only checks before loading HuggingFace models so offline hosts never hang."""

from __future__ import annotations

import os
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator


def _hub_cache_dir() -> Path:
    explicit = os.getenv("HUGGINGFACE_HUB_CACHE") or os.getenv("HF_HUB_CACHE")
    if explicit:
        return Path(explicit).expanduser()
    home = os.getenv("HF_HOME")
    base = Path(home).expanduser() if home else Path.home() / ".cache" / "huggingface"
    return base / "hub"


def is_locally_cached(model_ref: str) -> bool:
    """Return True when a model ref is a local folder or has a cached config.json snapshot."""
    if not model_ref:
        return False
    if Path(model_ref).expanduser().is_dir():
        return True
    parts = model_ref.split("/")
    if len(parts) != 2 or any(part in {"", ".", ".."} for part in parts):
        return False
    snapshots = _hub_cache_dir() / ("models--" + model_ref.replace("/", "--")) / "snapshots"
    if not snapshots.is_dir():
        return False
    try:
        return any(
            (entry / "config.json").is_file()
            for entry in snapshots.iterdir()
            if entry.is_dir()
        )
    except OSError:
        return False


@contextmanager
def offline_hub(offline: bool) -> Iterator[None]:
    """Force HuggingFace libraries offline for the duration of a local-only load."""
    if not offline:
        yield
        return
    keys = ("HF_HUB_OFFLINE", "TRANSFORMERS_OFFLINE", "HF_HUB_DISABLE_TELEMETRY")
    previous = {key: os.environ.get(key) for key in keys}
    os.environ["HF_HUB_OFFLINE"] = "1"
    os.environ["TRANSFORMERS_OFFLINE"] = "1"
    os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"
    try:
        yield
    finally:
        for key, value in previous.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


__all__ = ["is_locally_cached", "offline_hub"]
