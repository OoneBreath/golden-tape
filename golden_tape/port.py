"""`port OLD NEW`: a program was rewritten, by hand or by an agent, often in another language. Does the
new one still answer the same addresses and need the same things, and what does it do that the old did not?

Compared are facts, not code, so the two languages do not matter. This does not show that both programs
compute the same results: that is what tests are for.

  LOST   the old program has it, the new one does not            counts as a problem
  LOOK   probably fine, but only a person can tell               counts as a problem
  NEW    only the new program has it                             counts for hosts, models and open addresses

An intent in the new program (`golden-tape intent NEW routes "GET /old" "dropped on purpose"`) settles a line.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from . import intents as it
from . import blood
from .check import NO_AUTH
from .scan import CODE_EXT, RE_TEST_PATH, Source, scan

RE_PARAM = re.compile(r"\(\?P<\w+>[^)]*\)|<[^>/]+>|\{[^}/]*\}|\[\[?[^\]/]+\]\]?|(?<=/):\w+(?:\([^)]*\))?[?*+]?|(?<=/)\*\w*")
RE_BLUEPRINT = re.compile(r"""^(\w+)\s*=\s*(?:\w+\.)?Blueprint\([^\n]*?url_prefix\s*=\s*["']([^"']*)["']""", re.M)
RE_MOUNT = re.compile(r"""\b(?:register_blueprint|include_router)\(\s*([\w.]+)[^()]*?\b(?:url_)?prefix\s*=\s*["']([^"']*)["']""")
RE_USE = re.compile(r"""\.use\(\s*["'`](/[^"'`]*)["'`]\s*,(?:[^()\n]*,)?\s*(\w+)\s*\)""")
RE_LITERAL = re.compile(r"""["'`](/[^"'`\s]*)["'`]""")


@dataclass
class Finding:
    level: str          # lost | look | new | info
    category: str
    value: str
    detail: str = ""

    @property
    def problem(self) -> bool:
        return self.level in ("lost", "look", "new")

    def line(self) -> str:
        return f"  {self.level.upper():<5} {self.category:<10} {self.value}" + (f" — {self.detail}" if self.detail else "")


def _plain(path: str) -> str:
    """`/u/<int:id>/`, `/u/:id` and `/u/{id}` are the same address."""
    path = re.sub(r"^\^|\$$", "", path)
    return "/" + "/".join(s for s in RE_PARAM.sub("{}", path).split("/") if s)


def _texts(root: str, rev: str | None) -> dict[str, str]:
    src, out = Source(Path(root).resolve(), rev), {}
    for p in src.files():
        if p.endswith(tuple(CODE_EXT)) and not RE_TEST_PATH.search(p):
            data = src.read(p)
            if data:
                out[p] = data.decode("utf-8", errors="replace")
    return out


def _prefixes(texts: dict[str, str]) -> dict[str, set[str]]:
    """Router variable (or the module it lives in) -> where it is mounted."""
    out: dict[str, set[str]] = {}
    for text in texts.values():
        for m in RE_MOUNT.finditer(text):
            out.setdefault(m.group(1), set()).add(m.group(2))
            head, _, tail = m.group(1).rpartition(".")
            if head:
                out.setdefault(head.rpartition(".")[2], set()).add(m.group(2))
                out.setdefault(tail, set()).add(m.group(2))
        for m in RE_USE.finditer(text):
            out.setdefault(m.group(2), set()).add(m.group(1))
    for text in texts.values():
        for m in RE_BLUEPRINT.finditer(text):
            if m.group(1) not in out:                  # the prefix given when mounting wins
                out[m.group(1)] = {m.group(2)}
    return out


@dataclass
class Route:
    method: str
    path: str
    open: bool
    value: str
    where: str
    used: bool = False

    @property
    def name(self) -> str:
        return f"{self.method} {self.path}"


def _routes(result: dict, texts: dict[str, str]) -> list[Route]:
    prefixes, out = _prefixes(texts), []
    for r in result["facts"].get("routes", []):
        method, _, rest = r["value"].partition(" ")
        owner, path = ("", rest) if rest.startswith("/") else rest.partition(":")[::2]
        found = prefixes.get(owner) or prefixes.get(Path(owner).stem if "/" in owner or "." in owner else "", set())
        prefix = next(iter(found)) if len(found) == 1 else ""     # mounted twice: say nothing about the start
        where = (r.get("locations") or [""])[0]
        if not RE_TEST_PATH.search(where.rpartition(":")[0]):
            out.append(Route(method, _plain(f"{prefix}/{path}"), r.get("auth") == NO_AUTH, r["value"], where))
    return out


def _same_method(a: str, b: str) -> bool:
    return a == b or "ANY" in (a, b) or "ALL" in (a, b)


def _ends_alike(a: str, b: str) -> bool:
    short, long = sorted((a, b), key=len)
    # "/" or "/{}" ends half of all addresses: that says nothing
    return bool(re.search(r"[^/{}]", short)) and long.endswith(short)


def _compare_routes(old: list[Route], new: list[Route], new_texts: dict[str, str]) -> tuple[list[Finding], int]:
    out: list[Finding] = []
    pairs: list[tuple[Route, Route, bool]] = []
    left = []
    for o in old:
        n = next((n for n in new if not n.used and n.path == o.path and _same_method(o.method, n.method)), None)
        if n:
            n.used = n.method not in ("ANY", "ALL")
            pairs.append((o, n, True))
        else:
            left.append(o)
    literals: dict[str, str] | None = None
    for o in left:
        near = [n for n in new if not n.used and _same_method(o.method, n.method) and _ends_alike(o.path, n.path)]
        if len(near) == 1:
            near[0].used = True
            pairs.append((o, near[0], False))
            continue
        if literals is None:
            literals = {}
            for p, text in new_texts.items():
                for m in RE_LITERAL.finditer(text):
                    literals.setdefault(_plain(m.group(1)), f"{p}:{text.count(chr(10), 0, m.start()) + 1}")
        if o.path != "/" and o.path in literals:
            out.append(Finding("look", "routes", o.name, f"the address is written in {literals[o.path]}, "
                               "but golden-tape cannot tell that it is answered there"))
        else:
            out.append(Finding("lost", "routes", o.name, f"was in {o.where}"))
    for o, n, exact in pairs:
        if not o.open and n.open:
            blind = n.where.rpartition(":")[0].endswith(".blood")
            out.append(Finding("look" if blind else "lost", "login", o.name,
                               f"the old one asked for a login; {'logins in Blood cannot be seen, check' if blind else 'the new one does not:'}"
                               f" {n.where}"))
        if not exact:
            out.append(Finding("info", "routes", o.name, f"probably {n.name} in {n.where}: same ending, another start"))
    matched = {id(n) for _, n, _ in pairs}
    for n in new:
        if id(n) not in matched:
            out.append(Finding("new" if n.open else "info", "routes", n.name,
                               f"not in the old program{', open to anyone' if n.open else ''}: {n.where}"))
    return out, len(pairs)


def compare(old: str, new: str, rev: str | None = None) -> tuple[list[Finding], list[str]]:
    """(findings, one line per category that says how much is still there)."""
    a, b = scan(old, rev), scan(new)
    old_texts, new_texts = _texts(old, rev), _texts(new, None)
    old_routes, new_routes = _routes(a, old_texts), _routes(b, new_texts)
    out, kept = _compare_routes(old_routes, new_routes, new_texts)
    intents = it.load(new)
    summary = [f"routes {kept} of {len(old_routes)}"]

    def values(r: dict, cat: str) -> dict[str, str]:
        found = {}
        for e in r["facts"].get(cat, []):
            where = [w for w in e.get("locations", []) if not RE_TEST_PATH.search(w.rpartition(":")[0])]
            if where and not (cat == "env_names" and ("code" not in e.get("source", ["code"])
                                                      or e["value"].upper() in blood.OS_ENV)
                              or cat == "hosts" and re.match(r"(localhost|127\.|0\.0\.0\.0|\[?::1)", e["value"])):
                found[e["value"]] = where[0]
        return found

    for cat, lost, added in (("env_names", "the new program never reads it", "the old program did not need it"),
                             ("hosts", "the new program never calls it", "the old program never called it"),
                             ("ai_models", "the new program never uses it", "the old program never used it")):
        x, y = values(a, cat), values(b, cat)
        if x or y:
            summary.append(f"{cat} {len(set(x) & set(y))} of {len(x)}")
        out += [Finding("lost", cat, v, f"{lost}; was in {x[v]}") for v in sorted(set(x) - set(y))]
        out += [Finding("info" if cat == "env_names" else "new", cat, v, f"{added}: {y[v]}") for v in sorted(set(y) - set(x))]
    for p in b["facts"].get("permissions", []):
        if "(all)" in p.get("caps", []) and "(tests)" not in p["value"]:
            out.append(Finding("look", "permissions", p["value"], p.get("problem") or
                               f"no `caps`, so it may use every host service: {p['locations'][0]}"))
    for f in out:
        reason = it.find(intents, "routes" if f.category == "login" else f.category, f.value)
        if f.problem and reason:
            f.level, f.detail = "info", f"intended: {reason}"
    order = {"lost": 0, "look": 1, "new": 2, "info": 3}
    return sorted(out, key=lambda f: (order[f.level], f.category, f.value)), summary
