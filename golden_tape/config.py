"""Per-repo settings: .golden-tape/config.json (optional, meant to be committed with the baseline).

    {
      "ignore_paths": ["docs/*", "examples/*"],   globs on repo-relative paths; * also matches /
      "gates_off": ["env_names"],                 categories that are reported but never block
      "ignore_hosts": ["internal.example.net"],   hosts `live` does not probe
      "auth_names": ["withWorkspace"]             your own login checks, when their name does not say so
      "approval": "person"                        only a person may accept what blocks (see person.py)
    }

An unknown key or a wrong type is an error: a typo must not silently switch a check off or on.
"""
from __future__ import annotations

import json
from pathlib import Path

CONFIG = Path(".golden-tape") / "config.json"
GATES = ("ai_models", "hosts", "routes", "sensitive_files", "env_names", "permissions", "locked_packages")
KEYS = ("ignore_paths", "gates_off", "ignore_hosts", "auth_names")


class ConfigError(ValueError):
    pass


def load(repo: str | Path) -> dict:
    path = Path(repo) / CONFIG
    out: dict = {k: [] for k in KEYS} | {"approval": ""}
    if not path.exists():
        return out
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        raise ConfigError(f"{path}: not valid JSON ({e})") from None
    if not isinstance(data, dict):
        raise ConfigError(f"{path}: must be a JSON object")
    had = "approval" in data
    if "approval" in data and data.pop("approval") != "person":
        raise ConfigError(f'{path}: approval can only be "person"; leave it out otherwise')
    elif had:
        out["approval"] = "person"
    for k, v in data.items():
        if k not in KEYS:
            raise ConfigError(f"{path}: unknown key {k!r}; allowed: {', '.join(KEYS)}")
        if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
            raise ConfigError(f"{path}: {k} must be a list of strings")
        out[k] = v
    bad = sorted(set(out["gates_off"]) - set(GATES))
    if bad:
        raise ConfigError(f"{path}: unknown gate {', '.join(bad)}; allowed: {', '.join(GATES)}")
    return out
