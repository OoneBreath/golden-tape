"""A4 intents + explain-back.

intents.md holds decisions a person made about facts the scanner cannot judge on its own,
e.g. "this route is public on purpose: Stripe signs the requests". Format (plain Markdown):

    ## routes
    - POST stripe_bp:/webhook — public on purpose: Stripe signature checked in the function

A value may contain `*` (any text), e.g. `*` under routes when a proxy protects the whole app.
A blocking change whose (category, value) has an intent is downgraded to info.
`explain` describes the app back in plain words and lists what still needs a decision.
"""
from __future__ import annotations

import re
from pathlib import Path

INTENTS = Path(".golden-tape") / "intents.md"
RE_SECTION = re.compile(r"^##\s+([a-z_]+)\s*$")
RE_ITEM = re.compile(r"^\s*[-*]\s+(.+?)\s+(?:—|--)\s+(.+?)\s*$")
CATEGORIES = ("ai_models", "hosts", "endpoints", "env_names", "routes", "packages",
              "public_files", "sensitive_files", "permissions", "locked_packages")


def intents_path(repo: str | Path) -> Path:
    return Path(repo) / INTENTS


def load(repo: str | Path) -> dict[tuple[str, str], str]:
    path = intents_path(repo)
    out: dict[tuple[str, str], str] = {}
    if not path.exists():
        return out
    section = None
    for line in path.read_text(encoding="utf-8").splitlines():
        m = RE_SECTION.match(line)
        if m:
            section = m.group(1)
            continue
        m = RE_ITEM.match(line)
        if m and section:
            out[(section, m.group(1).strip("`"))] = m.group(2)
    return out


def find(intents: dict[tuple[str, str], str], category: str, value: str) -> str | None:
    """Reason for this value: an exact intent first, then one with `*`."""
    exact = intents.get((category, value))
    if exact:
        return exact
    for (cat, pattern), reason in intents.items():
        if cat == category and "*" in pattern and re.fullmatch(
                ".*".join(re.escape(p) for p in pattern.split("*")), value):
            return reason
    return None


def for_route(intents: dict[tuple[str, str], str], route: dict, routes: list[dict]) -> str | None:
    """An intent for `GET bp:/` from before that name was in several files still counts, unless two of them are open."""
    short = route.get("shared_name")
    alone = short and sum(r.get("shared_name") == short and r.get("auth") == ["(none)"] for r in routes) == 1
    return find(intents, "routes", route["value"]) or (find(intents, "routes", short) if alone else None)


def add(repo: str | Path, category: str, value: str, reason: str) -> Path:
    if category not in CATEGORIES:
        raise ValueError(f"unknown category {category!r}; one of: {', '.join(CATEGORIES)}")
    if "—" in value or " -- " in value:
        raise ValueError("value may not contain '—' or ' -- ' (used as the separator)")
    path = intents_path(repo)
    path.parent.mkdir(parents=True, exist_ok=True)
    text = path.read_text(encoding="utf-8") if path.exists() else (
        f"# golden-tape intents — {Path(repo).resolve().name}\n\n"
        "Decisions a person made. Format: `- <value> — <reason>` under `## <category>`.\n")
    lines = text.rstrip("\n").split("\n")
    item = f"- {value} — {reason}"
    header = f"## {category}"
    if header in lines:
        i = lines.index(header) + 1
        while i < len(lines) and not lines[i].startswith("## "):
            i += 1
        while i > 0 and not lines[i - 1].strip():
            i -= 1
        lines.insert(i, item)
    else:
        lines += ["", header, item]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def apply(changes, intents: dict[tuple[str, str], str]):
    """Blocking changes with an intent become info; returns the same list (mutated)."""
    for c in changes:
        reason = find(intents, c.category, c.value)
        if c.level == "block" and reason:
            c.level = "info"
            c.detail = f"intended: {reason}"
    return changes


def needs_decision(result: dict, intents: dict[tuple[str, str], str]) -> list[tuple[str, str, str]]:
    """Facts that look risky and have no intent yet: (category, value, why)."""
    f = result["facts"]
    out = []
    for r in f.get("routes", []):
        if r.get("auth") == ["(none)"] and not for_route(intents, r, f["routes"]):
            out.append(("routes", r["value"], f"no auth seen ({r['locations'][0]})"))
    for s in f.get("sensitive_files", []):
        if not find(intents, "sensitive_files", s["value"]):
            out.append(("sensitive_files", s["value"], "should not be in the repo"))
    for e in f.get("env_names", []):
        if "env-example" not in e.get("source", []) and not find(intents, "env_names", e["value"]):
            out.append(("env_names", e["value"], f"used in code, not in .env.example ({e['locations'][0]})"))
    for p in f.get("permissions", []):
        if "(all)" in p.get("caps", []) and not find(intents, "permissions", p["value"]):
            out.append(("permissions", p["value"], f"cannot be read: {p['problem']}" if p.get("problem") else
                        f"no `caps`, so it may use every host service ({p['locations'][0]})"))
    return out


def explain(result: dict, intents: dict[tuple[str, str], str]) -> str:
    f = result["facts"]
    name, commit = result["repo"], (result.get("commit") or "-")[:8]
    L = [f"{name} @ {commit}: what this app depends on", ""]

    models = f.get("ai_models", [])
    if models:
        L.append(f"AI models ({len(models)}):")
        for m in models:
            note = find(intents, "ai_models", m["value"])
            L.append(f"  {m['value']}  used in {len(m['locations'])} place(s): {', '.join(m['locations'][:3])}"
                     + (f"  — {note}" if note else ""))
    else:
        L.append("AI models: none")

    called = sorted({e["value"].split("/", 1)[0] for e in f.get("endpoints", []) if not e.get("test_only")})
    L.append(f"\nCalls {len(called)} external host(s) from code: {', '.join(called) or '-'}")
    other = [h["value"] for h in f.get("hosts", []) if h.get("kind") == "external" and h["value"] not in called]
    if other:
        L.append(f"  + {len(other)} more mentioned in templates, docs or tests (links, not calls)")

    envs = f.get("env_names", [])
    documented = [e for e in envs if "env-example" in e.get("source", [])]
    L.append(f"\nEnvironment: {len(envs)} variable name(s), {len(documented)} documented in .env.example")

    routes = f.get("routes", [])
    if routes:
        by = {"decorator": 0, "hook": 0, "body": 0, "public-intended": 0, "public-unexplained": 0}
        for r in routes:
            if r["auth"][0] in ("(before_request)", "(router)", "(admin login)", "(LoginRequiredMiddleware)", "(default permission)"):
                by["hook"] += 1
            elif r["auth"] == ["(in function)"]:
                by["body"] += 1
            elif r["auth"] != ["(none)"]:
                by["decorator"] += 1
            elif for_route(intents, r, routes):
                by["public-intended"] += 1
            else:
                by["public-unexplained"] += 1
        L.append(f"\nRoutes: {len(routes)}: {by['decorator']} behind a login decorator, wrapper or dependency, {by['hook']} behind a "
                 f"router-wide or app-wide check, {by['body']} checked in the function, {by['public-intended']} public on purpose, "
                 f"{by['public-unexplained']} public and unexplained")
        for (cat, pattern), reason in intents.items():
            n = sum(r["auth"] == ["(none)"] and for_route({(cat, pattern): reason}, r, routes) is not None
                    for r in routes)
            if n:
                L.append(f"  on purpose: {pattern}{f' ({n} routes)' if '*' in pattern else ''} — {reason}")

    pk = f.get("packages", [])
    eco: dict[str, int] = {}
    for p in pk:
        eco[p["value"].split(":")[0]] = eco.get(p["value"].split(":")[0], 0) + 1
    L.append(f"\nPackages: {len(pk)} ({', '.join(f'{k} {v}' for k, v in sorted(eco.items())) or '-'})")
    perms = f.get("permissions", [])
    if perms:
        L.append("\nBlood permissions (dependencies from this repo without a limit of their own are left out):")
        for p in perms:
            if p.get("caps") == ["(no own limit)"] and not p.get("allow_ffi"):
                continue
            extra = [w for w, on in (("C code", p.get("allow_ffi")), (f"links {len(p.get('native', []))} C symbol(s), file(s) or "
                     "librar(ies)", p.get("native")), (f"trust {p.get('trust')}", p.get("trust"))) if on]
            L.append(f"  {p['value']}: {', '.join(p.get('caps', []) + extra) or 'nothing'}"
                     + (f"  from {p['origin']}" if p.get("origin") not in (None, "this repo") else ""))
        L.append("")
    L.append(f"Public files: {len(f.get('public_files', []))}")
    sens = f.get("sensitive_files", [])
    L.append(f"Sensitive files in the repo: {', '.join(s['value'] for s in sens) if sens else 'none'}")

    bad = [u["value"] for u in f.get("unparsed_files", [])]
    if bad:
        L.append(f"Could not read routes in {len(bad)} Python file(s) (syntax not valid for this Python): "
                 + ", ".join(bad[:5]))

    todo = needs_decision(result, intents)
    L.append("")
    if todo:
        L.append(f"NEEDS A DECISION ({len(todo)}): add an intent if it is on purpose, fix it if not")
        for cat, val, why in todo:
            L.append(f"  {cat:<15} {val} — {why}")
        L.append(f"  golden-tape intent <repo> <category> \"<value>\" \"<reason>\"")
    else:
        L.append("Nothing needs a decision.")
    return "\n".join(L)
