"""A2 check: diff the current scan against the accepted baseline and gate on hard categories.

Only a few changes block (exit 1), so approval never becomes a reflex:
  - a new AI model
  - a new external host
  - a new route with no auth, or a route that lost its auth
  - a new sensitive file (secrets, keys, databases, backups)
  - a new env name used in code but not documented in .env.example
  - a Blood package, dependency or grant that may do more than before
  - a Blood package whose content changed although its version did not
Everything else is reported as info. Line numbers are ignored: moving code is not a change.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from . import blood, config
from .scan import scan

BASELINE = Path(".golden-tape") / "facts.json"
NO_AUTH = ["(none)"]


@dataclass
class Change:
    level: str      # "block" | "info"
    category: str
    what: str       # "added" | "removed" | "changed"
    value: str
    detail: str = ""
    where: list[str] = field(default_factory=list)

    def line(self) -> str:
        mark = "BLOCK" if self.level == "block" else "info "
        loc = f"  ({', '.join(self.where[:3])}{' …' if len(self.where) > 3 else ''})" if self.where else ""
        det = f" — {self.detail}" if self.detail else ""
        return f"  {mark} {self.category:<15} {self.what:<8} {self.value}{det}{loc}"


def _index(result: dict) -> dict[str, dict[str, dict]]:
    return {cat: {e["value"]: e for e in items} for cat, items in result.get("facts", {}).items()}


def _attrs(entry: dict) -> dict:
    return {k: v for k, v in entry.items() if k not in ("value", "locations", "shared_name")}


def _block_on_added(cat: str, e: dict, cur: dict) -> str | None:
    if cat == "ai_models":
        return "new AI model: is it on the provider's list, and is it the one you meant?"
    if cat == "hosts" and e.get("kind") == "external":
        return "new external host the app depends on"
    if cat == "routes" and e.get("auth") == NO_AUTH:
        return "new route without auth"
    if cat == "sensitive_files":
        return "file that should not be in the repo"
    if cat == "env_names" and "env-example" not in e.get("source", []):
        return "used in code but not in .env.example: deploy will miss it"
    if cat == "locked_packages" and e.get("problem"):
        return f"cannot read this lock file ({e['problem']})"
    if cat == "permissions":
        return blood.gained(None, e)
    return None


def _align(oa: dict, nb: dict) -> tuple[dict, dict[str, str]]:
    """Old routes under the names the new scan gives them, plus why an open one cannot be matched.

    A route carries its file in its name only while another file has the same one (`shared_name`), so names change when
    such a file comes or goes, and when a baseline was written before 0.7.2."""
    oa, doubt = dict(oa), {}
    split: dict[str, list[str]] = {}
    for v, e in nb.items():
        if e.get("shared_name") in oa and v not in oa:
            split.setdefault(e["shared_name"], []).append(v)
        elif v not in oa:                              # the other files are gone: it has its short name back
            for o, was in list(oa.items()):
                if was.get("shared_name") == v and o not in nb and any(
                        re.split(r"[:#]", o.partition(" ")[2])[0] == w.rpartition(":")[0] for w in e.get("locations", [])):
                    oa[v] = oa.pop(o)
                    break
    for name, values in split.items():
        was = oa.pop(name)
        same = [v for v in values if nb[v].get("auth") == NO_AUTH and nb[v].get("function") == was.get("function")]
        for v in values:
            if was.get("auth") == NO_AUTH and nb[v].get("auth") == NO_AUTH and same != [v]:
                doubt[v] = f"open, and {name} is in several files: the baseline does not show that this one was open"
            else:                                      # it had a login, so every file had one
                oa[v] = was
    return oa, doubt


def diff(old: dict, new: dict) -> list[Change]:
    a, b = _index(old), _index(new)
    a["routes"], doubt = _align(a.get("routes", {}), b.get("routes", {}))
    changes: list[Change] = []
    for cat in sorted(set(a) | set(b)):
        oa, nb = a.get(cat, {}), b.get(cat, {})
        for v in sorted(set(nb) - set(oa)):
            reason = cat == "routes" and doubt.get(v) or _block_on_added(cat, nb[v], nb)
            changes.append(Change("block" if reason else "info", cat, "added", v, reason or "",
                                  nb[v].get("locations", [])))
        for v in sorted(set(oa) - set(nb)):
            changes.append(Change("info", cat, "removed", v))
        for v in sorted(set(oa) & set(nb)):
            ao, an = _attrs(oa[v]), _attrs(nb[v])
            if ao == an:
                continue
            if cat == "routes" and an.get("auth") == NO_AUTH and ao.get("auth") != NO_AUTH:
                changes.append(Change("block", cat, "changed", v,
                                      f"auth removed (was {', '.join(ao.get('auth', []))})",
                                      nb[v].get("locations", [])))
            elif cat == "permissions" and blood.gained(ao, an):
                changes.append(Change("block", cat, "changed", v, blood.gained(ao, an), nb[v].get("locations", [])))
            elif cat == "locked_packages" and blood.swapped(ao, an):
                changes.append(Change("block", cat, "changed", v, blood.swapped(ao, an), nb[v].get("locations", [])))
            elif cat == "env_names" and set(ao.get("source", [])) != set(an.get("source", [])):
                if "env-example" in ao.get("source", []) and "env-example" not in an.get("source", []):
                    changes.append(Change("block", cat, "changed", v,
                                          "removed from .env.example but still used in code",
                                          nb[v].get("locations", [])))
            else:
                det = "; ".join(f"{k}: {ao.get(k)} → {an.get(k)}" for k in sorted(set(ao) | set(an))
                                if ao.get(k) != an.get(k))
                changes.append(Change("info", cat, "changed", v, det))
    return changes


def baseline_path(repo: str | Path, baseline: str | Path | None = None) -> Path:
    return Path(baseline) if baseline else Path(repo) / BASELINE


def write_baseline(path: Path, result: dict) -> None:
    """Only what `diff` compares: no timestamps, commit or line numbers, so a committed baseline
    changes in git only when a fact changes."""
    path.parent.mkdir(parents=True, exist_ok=True)
    slim = {"golden_tape": result["golden_tape"], "facts": {
        cat: [{k: v for k, v in e.items() if k != "locations"} for e in items]
        for cat, items in result["facts"].items()}}
    path.write_text(json.dumps(slim, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def check(repo: str | Path, baseline: str | Path | None = None, rev: str | None = None):
    """Returns (status, changes, current_scan). status: 'new-baseline' | 'ok' | 'blocked'."""
    path = baseline_path(repo, baseline)
    current = scan(repo, rev)
    if not path.exists():
        return "new-baseline", [], current
    old = json.loads(path.read_text(encoding="utf-8"))
    changes = diff(old, current)
    off = config.load(repo)["gates_off"]
    for c in changes:
        if c.level == "block" and c.category in off:
            c.level, c.detail = "info", f"{c.detail} (gate off in config.json)"
    status = "blocked" if any(c.level == "block" for c in changes) else "ok"
    return status, changes, current
