"""Paths, .env loading and config/radar.yaml."""

import os
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]


def load_env(path: Path = ROOT / ".env") -> None:
    """Load KEY=value lines from .env without overriding real environment variables."""
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        value = value.strip().strip('"').strip("'")
        if value:
            os.environ.setdefault(key.strip(), value)


def load_config(path: str | Path | None = None) -> dict:
    path = Path(path or os.environ.get("RADAR_CONFIG") or ROOT / "config" / "radar.yaml")
    with open(path) as f:
        return yaml.safe_load(f)


def db_path() -> Path:
    return Path(os.environ.get("RADAR_DB") or ROOT / "data" / "radar.sqlite")
