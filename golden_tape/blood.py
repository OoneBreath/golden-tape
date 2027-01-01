"""Blood (blood-lang.org): what each package may do, and the addresses an `http.Api` answers.

Blood's compiler refuses access that `package.blood` does not grant. It cannot tell whether a grant
was meant: widening one is a one-word edit that compiles and passes every test. So the grants are
facts here, and a wider one blocks until someone says yes.

The manifest is read with a small parser of Blood's literal syntax; Blood itself is never run.
A manifest that cannot be read is a fact too: what we cannot see must not pass quietly.
"""
from __future__ import annotations

import re
from collections import Counter

ALL = "(all)"                     # no `caps` on a package of this repo: every host service
INHERIT = "(no own limit)"        # no `caps` on a dependency from this repo: its own manifest decides
TEST_FILE = re.compile(r"(_tests|_spec|(^|/)tests)\.blood$")
# set by the system or the shell, not by whoever deploys the app
OS_ENV = {"HOME", "PATH", "TMPDIR", "TEMP", "TMP", "USER", "SHELL", "TERM", "LANG", "PWD", "SYSTEMROOT", "WINDIR",
          "APPDATA", "LOCALAPPDATA", "USERPROFILE", "XDG_CACHE_HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME",
          "XDG_RUNTIME_DIR", "XDG_STATE_HOME", "NO_COLOR", "COLORTERM"}
RE_ENV = re.compile(r"""\bEnv\.var(?:_bytes)?\(\s*"([A-Za-z_][A-Za-z0-9_]*)"\s*\)""")


class Unreadable(ValueError):
    pass


# --- manifest ------------------------------------------------------------------------------
_TOKEN = re.compile(r"""
    (?P<skip>\s+|//[^\n]*|,|;)
  | (?P<raw>b?r(?P<h>\#*)"(?P<rawtext>.*?)"(?P=h))
  | (?P<block>\"\"\"(?P<blocktext>.*?)\"\"\")
  | (?P<str>b?"(?P<text>(?:\\.|[^"\\\n])*)")
  | (?P<num>-?\d[\w.]*)
  | (?P<name>\.?[A-Za-z_][\w]*(?:\.[A-Za-z_]\w*)*)
  | (?P<punct>[{}\[\]():@=])
""", re.X | re.S | re.A)


def _tokens(text: str) -> list[tuple[str, str, int]]:
    out, pos = [], 0
    while pos < len(text):
        m = _TOKEN.match(text, pos)
        if not m:
            raise Unreadable(f"line {text.count(chr(10), 0, pos) + 1}")
        line = text.count("\n", 0, pos) + 1
        pos = m.end()
        kind = m.lastgroup if m.lastgroup not in ("h", "rawtext", "blocktext", "text") else None
        if m.group("skip") is not None:
            continue
        for k, g in (("raw", "rawtext"), ("block", "blocktext"), ("str", "text")):
            if m.group(k) is not None:
                out.append(("str", m.group(g), line))
                break
        else:
            kind = next(k for k in ("num", "name", "punct") if m.group(k) is not None)
            out.append((kind, m.group(kind), line))
    return out


class _Parser:
    """`Name { field: value … }` becomes a dict with the name under "" and the line under "#"."""

    def __init__(self, text: str) -> None:
        self.t, self.i = _tokens(text), 0

    def peek(self) -> str | None:
        return self.t[self.i][1] if self.i < len(self.t) and self.t[self.i][0] == "punct" else None

    def next(self) -> tuple[str, str, int]:
        if self.i >= len(self.t):
            raise Unreadable("ends too early")
        self.i += 1
        return self.t[self.i - 1]

    def expect(self, punct: str) -> None:
        kind, v, line = self.next()
        if (kind, v) != ("punct", punct):
            raise Unreadable(f"line {line}: expected {punct}")

    def value(self):
        kind, v, line = self.next()
        if kind in ("str", "num"):
            return v
        if (kind, v) == ("punct", "["):
            items = []
            while self.peek() != "]":
                items.append(self.value())
            self.i += 1
            return items
        if kind != "name":
            raise Unreadable(f"line {line}: unexpected {v}")
        if self.peek() == "(":                          # .Some(x)
            self.i += 1
            inner = self.value()
            self.expect(")")
            return inner if v.endswith("Some") else {"": v, "#": line, "value": inner}
        if self.peek() != "{":
            return {"true": True, "false": False, ".None": None, "None": None}.get(v, v)
        self.i += 1
        out: dict = {"": v, "#": line}
        while self.peek() != "}":
            kind, name, at = self.next()
            if kind != "name" or name in out:
                raise Unreadable(f"line {at}: {'field twice: ' if name in out else 'unexpected '}{name}")
            self.expect(":")
            out[name] = self.value()
        self.i += 1
        return out["value"] if v.endswith(".Some") and "value" in out else out


def parse_manifest(text: str, want: str = "Package") -> dict:
    p = _Parser(text)
    top = p.value()
    if p.i != len(p.t) or not isinstance(top, dict) or top[""] != want:
        raise Unreadable(f"not one {want} {{ … }}")
    return top


def _names(v, what: str) -> list[str]:
    if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
        raise Unreadable(what)
    return sorted({x.lstrip(".") for x in v})


def _texts(v, what: str) -> list[str]:
    """A list of strings; `{ url: … }` or `{ name: … }` counts as its url or name."""
    if not v:
        return []
    if not isinstance(v, list):
        raise Unreadable(what)
    out = []
    for x in v:
        x = (x.get("url") or x.get("name") or "?") if isinstance(x, dict) else x
        if not isinstance(x, str):
            raise Unreadable(what)
        out.append(x)
    return out


def _items(owner: dict, name: str) -> list[dict]:
    v = owner.get(name) or []
    if not isinstance(v, list) or not all(isinstance(x, dict) for x in v):
        raise Unreadable(name)
    return v


def _source(d: dict) -> tuple[str, str]:
    """(where it comes from, which version). The first part is what you decided to trust."""
    s = d.get("source")
    if s is None or (isinstance(s, dict) and s[""].endswith(".Path")):
        return "this repo", ""
    if s in (".Blood", "Source.Blood"):
        return "Blood", ""
    if isinstance(s, dict) and s[""].endswith(".Git") and isinstance(s.get("url"), str):
        if not isinstance(s.get("path") or "", str):
            raise Unreadable("source")
        where = s["url"].rstrip("/").removesuffix(".git") + (f"#{s['path']}" if s.get("path") else "")
        return where, next((f"{k} {s[k]}" for k in ("rev", "tag", "branch") if s.get(k)), "")
    raise Unreadable("source")


def _native(ffi) -> list[str]:
    """C that is compiled or linked in. It is outside everything Blood checks."""
    if not ffi:
        return []
    if not isinstance(ffi, dict):
        raise Unreadable("ffi")
    out = {"libc"} if not ffi.get("symbols") else {f"symbol {s}" for s in _names(ffi["symbols"], "symbols")}
    for key, link in ffi.items():
        if isinstance(link, dict):
            for field, word in (("c_sources", "C file"), ("libs", "library"), ("frameworks", "framework"),
                                ("ld_flags", "linker flag"), ("archives", "archive")):
                out |= {f"{word} {x}" for x in _texts(link.get(field), field)}
        elif key not in ("", "#", "symbols") and isinstance(link, list):
            out |= {f"{key} {x}" for x in _texts(link, key)}
    return sorted(out)


def _access(d: dict, default: list[str]) -> dict:
    """What one package, dependency or grant may do; only what is set, so baselines stay small."""
    out: dict = {"caps": _names(d["caps"], "caps") if d.get("caps") is not None else default}
    if d.get("allow_ffi"):
        out["allow_ffi"] = True
    if d.get("allow_callbacks"):
        out["allow_callbacks"] = _names(d["allow_callbacks"], "allow_callbacks")
    return out


def _add_manifest(path: str, pkg: dict, label: str, facts) -> None:
    def fact(key: str, line: int, **attrs) -> None:
        facts.add("permissions", key, f"{path}:{line}", **attrs)

    if pkg[""] == "Package":
        own = _access(pkg, [ALL])
        if pkg.get("ffi") is not None:
            own["native"] = _native(pkg["ffi"])
        if pkg.get("trust") not in (None, ".User"):
            trust = pkg["trust"][""] if isinstance(pkg["trust"], dict) else pkg["trust"]
            if not isinstance(trust, str):
                raise Unreadable("trust")
            own["trust"] = trust.lstrip(".")
        fact(label, pkg["#"], **own)
        if pkg.get("test_caps"):
            fact(f"{label} (tests)", pkg["#"], caps=_names(pkg["test_caps"], "test_caps"))
        for field, suffix in (("deps", ""), ("test_deps", " (tests)")):
            for d in _items(pkg, field):
                if not isinstance(d.get("name"), str):
                    raise Unreadable(field)
                origin, version = _source(d)
                fact(f"{label} > {d['name']}{suffix}", d["#"], origin=origin,
                     **_access(d, [INHERIT] if origin == "this repo" else []))
                if origin != "this repo":
                    facts.add("packages", f"blood:{d['name']}", f"{path}:{d['#']}",
                              spec=" ".join(x for x in (origin, version) if x), dev=field == "test_deps")
    for g in _items(pkg, "grants"):
        via = g.get("via")
        if not isinstance(via, list) or not via or not all(isinstance(x, str) for x in via):
            raise Unreadable("grants")
        fact(f"{label} > {' > '.join(map(str, via))}", g["#"], origin=_source(g)[0], **_access(g, []))


def manifests(files: dict[str, str], facts) -> None:
    read = []
    for path, text in sorted(files.items()):
        want = "Workspace" if path.endswith("workspace.blood") else "Package"
        try:
            m = parse_manifest(text, want)
            if want == "Package" and not isinstance(m.get("name"), str):
                raise Unreadable("no name")
            read.append((path, m, m["name"] if want == "Package" else "workspace"))
        except Unreadable as e:
            facts.add("permissions", f"{path} (unreadable)", path, caps=[ALL], problem=str(e))
    seen = Counter(label for _, _, label in read)
    for path, m, label in read:
        try:
            _add_manifest(path, m, label if seen[label] == 1 else f"{label} [{path}]", facts)
        except Unreadable as e:
            facts.add("permissions", f"{path} (unreadable)", path, caps=[ALL], problem=str(e))


def gained(old: dict | None, new: dict) -> str | None:
    """What `new` may do that `old` could not, in words; None if nothing."""
    if new.get("problem"):
        return f"cannot read this manifest ({new['problem']}), so nobody knows what it allows" \
            if not (old or {}).get("problem") else None
    o = old or {"caps": []}
    a, b = set(o.get("caps", [])), set(new.get("caps", []))
    out = []
    if ALL in b and ALL not in a:
        out.append("every host service (no `caps`)")
    elif INHERIT in b:
        if old and INHERIT not in a:
            out.append("whatever its own manifest allows (`caps` removed here)")
    elif not a & {ALL, INHERIT} and b - a:
        out.append(", ".join(sorted(b - a)))
    if new.get("allow_ffi") and not o.get("allow_ffi"):
        out.append("C code (allow_ffi)")
    calls = set(new.get("allow_callbacks", [])) - set(o.get("allow_callbacks", []))
    if calls:
        out.append(f"callbacks from C ({', '.join(sorted(calls))})")
    had, native = set(o.get("native", [])), sorted(set(new.get("native", [])) - set(o.get("native", [])))
    if any(x.startswith("C file ") for x in had):       # its own C can already do anything: one more file is no news,
        native = [x for x in native if x.startswith(("library ", "archive ", "linker flag "))]   # somebody else's is
    if native:
        out.append("links " + ", ".join(native[:4]) + (f" and {len(native) - 4} more" if len(native) > 4 else ""))
    if new.get("trust") and new.get("trust") != o.get("trust"):
        out.append(f"trust {new['trust']}")
    why = f"may now use: {'; '.join(out)}" if out else None
    if old and old.get("origin") and old["origin"] != new.get("origin"):
        moved = f"now comes from {new.get('origin')} (was {old['origin']})"
        why = f"{moved}; {why}" if why else moved
    return why


# --- package.lock ----------------------------------------------------------------------------
def lock(path: str, text: str, facts) -> None:
    try:
        for d in _items(parse_manifest(text, "Lock"), "deps"):
            if not isinstance(d.get("name"), str):
                raise Unreadable("deps")
            facts.add("locked_packages", f"blood:{d['name']}" + (f" [{path}]" if "/" in path else ""), f"{path}:{d['#']}",
                      **{k: d[k] for k in ("url", "path", "ref", "commit", "hash") if isinstance(d.get(k), str)})
    except Unreadable as e:
        facts.add("locked_packages", f"{path} (unreadable)", path, problem=str(e))


def swapped(old: dict, new: dict) -> str | None:
    """Content that changed under a name that promised it would not. A normal update gives None."""
    if new.get("problem"):
        return None if old.get("problem") else f"cannot read this lock file ({new['problem']})"
    if old.get("url") and (old["url"], old.get("path")) != (new.get("url"), new.get("path")):
        return f"now comes from {new.get('url')} {new.get('path', '')}".rstrip() + f" (was {old['url']} {old.get('path', '')}".rstrip() + ")"
    if old.get("commit") and old["commit"] == new.get("commit"):
        return "same commit, other content" if old.get("hash") != new.get("hash") else None
    if (old.get("ref") or "").startswith("refs/tags/") and old["ref"] == new.get("ref"):
        return f"the tag {old['ref'][10:]} now points to another commit"
    return None


# --- code ----------------------------------------------------------------------------------
_CODE = re.compile(r'//[^\n]*|"""(?:.*?)"""|b?r(#*)"(?:.*?)"\1|"(?:\\.|[^"\\\n])*"', re.S)
RE_SERVICE = re.compile(r"^\s*(?:pub\s+|priv\s+)?service\s+([\w.]+)", re.M)
RE_API_ROUTE = re.compile(r'@http\.(get|post|put|patch|delete|head|options)\(\s*(?:path:\s*)?"([^"]*)"')
# b.add(.Get, "/x", ID), b.add_stream(…), b.add_with_plan(…), and tables of other frameworks: out.add(.Get, "/x", "name")
RE_ADD_ROUTE = re.compile(r'\.add\w*\(\s*(?:http\.)?(?:Method)?\.(Get|Post|Put|Patch|Delete|Head|Options)\s*,\s*"([^"]*)"'
                          r'(?:\s*,\s*("[^"\n]*"|[\w.]+))?')
RE_PREFIX = re.compile(r'\.(push_prefix|pop_prefix)\(\s*(?:"([^"]*)")?')
RE_CONST = re.compile(r'^\s*(?:pub\s+|priv\s+)?const\s+(\w+)\s*(?::[^=\n]*)?=\s*"([^"$]*)"', re.M)
RE_FN = re.compile(r"\bfn\s+([\w.]+)")
# a helper that reads the environment: Config.env("X"), env_text("X"), configured("X")
RE_ENV_HELPER = re.compile(r'\b(?:[\w.]*env(?:_\w+)?|env\.(?:get|var)|configured)\(\s*"([A-Z][A-Z0-9]*_[A-Z0-9_]+)"\s*[,)]')


def _without_comments(text: str) -> str:
    return _CODE.sub(lambda m: " " * len(m.group()) if m.group().startswith("//") else m.group(), text)


def _close(text: str, at: int) -> int:
    """Where the bracket that opens at `at` closes; brackets inside strings do not count."""
    depth = 0
    for m in re.compile(r'"(?:\\.|[^"\\\n])*"|[(){}\[\]]').finditer(text, at):
        if m.group() in "({[":
            depth += 1
        elif m.group() in ")}]":
            depth -= 1
            if not depth:
                return m.start()
    return len(text)


REFUSES = re.compile(r"refus|unauth|forbid|reject|den(?:y|ied)|\b40[13]\b", re.I)


class Logins:
    """Does a handler turn strangers away before it does anything else?

    Only what is certain counts: the first thing the handler does is a call such as `auth.require(req, …)`, and its
    failure leaves the handler (`?`, `match (try …)`, `else { return … }`). A login in a layer around the handlers, or
    further down, is not followed: the address then counts as open.
    """
    GUARD = re.compile(r"(?:[\w.]*auth[\w.]*\.(?:require|authenticate)\w*|(?:[\w.]*\.)?require_(?:auth|login|user|session|admin|role|scope|any_scope|(?:api|write|read|access|admin)_(?:key|token))\w*)$", re.I)

    def __init__(self, texts: dict[str, str], auth_names=()) -> None:
        self.texts, self.names = texts, set(auth_names)
        self.functions: dict[str, list[tuple[str, int]]] = {}
        for path, text in texts.items():
            for m in RE_FN.finditer(text):
                self.functions.setdefault(m.group(1).rpartition(".")[2], []).append((path, m.end()))

    def _guard(self, name: str) -> bool:
        return bool(self.GUARD.match(name)) or name.rpartition(".")[2] in self.names

    def _first(self, path: str, at: int, depth: int) -> bool:
        """`at` is where the first statement starts."""
        text = self.texts[path]
        m = re.compile(r"\s*(?:\.Reply\(\s*)?(?:let\s+(?P<ok>\.Ok\([^)]*\)|[\w.]+(?:\s*:\s*[\w.<>]+)?)\s*=\s*)?(?P<match>match\s*)?\(?\s*"
                       r"(?P<try>try\s*(?P<block>\{)?\s*)?(?P<name>[A-Za-z_][\w.]*)(?:<[\w., <>]*>)?\(").match(text, at)
        if not m:
            return False
        end = _close(text, m.end() - 1) + 1
        after = text[end:end + 400]
        if self._guard(m.group("name")):
            if m.group("block"):                          # try { guard(…)? } catch { … => return … }
                close = _close(text, m.start("block"))
                c = re.match(r"\}\s*catch\s*\{", text[close:])
                return bool(c and after.startswith("?")
                            and re.search(r"=>\s*(return|fail)\b", text[close:_close(text, close + c.end() - 1)]))
            if m.group("try"):
                if m.group("match"):                      # match (try guard(…)) { .Ok(u) => …, .Err(e) => … }
                    if not re.match(r"\s*\)?\s*\{", after):
                        return False
                    no = re.search(r"\.Err\([^)]*\)\s*=>\s*(.*?)(?=,?\s*\.Ok\(|\n|$)", text[end:_close(text, text.find("{", end))], re.S)
                    # `require` has failed for a reason; `authenticate` may fail and the page be shown to a guest
                    return bool(no) and ("authenticate" not in m.group("name").lower() or bool(REFUSES.search(no.group(1))))
                return (m.group("ok") or "").startswith(".Ok") and bool(re.match(r"\s*else\s*\{\s*(return|fail)\b", after))
            if c := re.match(r"\s*catch\s*\{", after):    # guard(…) catch { e => fail … }
                return bool(re.search(r"=>\s*(return|fail)\b", text[end:_close(text, end + c.end() - 1)]))
            return after.startswith("?") and not re.match(r"\?\s*\?\?|\?\?", after)
        if m.group("match") or m.group("ok") or m.group("try") or depth >= 3:
            return False
        return self.function(m.group("name"), path, depth + 1)

    def function(self, name: str, near: str, depth: int = 0) -> bool:
        found = self.functions.get(name.rpartition(".")[2], [])
        found = [f for f in found if f[0] == near] or [f for f in found if f[0].rpartition("/")[0] == near.rpartition("/")[0]] or found
        if len(found) != 1:
            return False                                  # two with that name: no guessing
        path, at = found[0]
        text = self.texts[path]
        at = text.find("(", at)
        at = _close(text, at) if at >= 0 else len(text)
        while (brace := text.find("{", at)) >= 0:         # past `needs { … }`, `fails { … }` to the body
            if "\n}" in text[at:brace] or RE_FN.search(text, at, brace):
                return False                              # a declaration without a body
            if not re.search(r"\b(?:needs|fails|from|ensures)\s*$", text[at:brace]):
                return self._first(path, brace + 1, depth)
            at = _close(text, brace) + 1
        return False

    def route(self, path: str, ident: str) -> bool:
        """The arm of `match` that answers the route with this id or name."""
        arms = list(re.finditer(r'(?:^|[|,{\s])' + re.escape(ident) + r'\s*(?:\|[^=\n]*)?=>', self.texts[path], re.M))
        return len(arms) == 1 and self._first(path, arms[0].end(), 0)


def code(files: dict[str, str], facts, auth_names=()) -> None:
    texts = {p: _without_comments(t) for p, t in files.items() if not TEST_FILE.search(p)}
    logins = Logins(texts, auth_names)
    for path, text in texts.items():
        def where(m) -> str:
            return f"{path}:{text.count(chr(10), 0, m.start()) + 1}"

        for rx in (RE_ENV, RE_ENV_HELPER):
            for m in rx.finditer(text):
                if m.group(1).upper() not in OS_ENV:
                    facts.add("env_names", m.group(1), where(m), source={"code"})
        for m in RE_API_ROUTE.finditer(text):
            owner = [s.group(1) for s in RE_SERVICE.finditer(text, 0, m.start())]
            fn = RE_FN.search(text, m.end())
            facts.add("routes", f"{m.group(1).upper()} {owner[-1] if owner else path}:{m.group(2)}", where(m),
                      function=fn.group(1) if fn else "", auth=["(none)"])
        consts = dict(RE_CONST.findall(text))
        prefix: list[str] = []
        for m in sorted([*RE_ADD_ROUTE.finditer(text), *RE_PREFIX.finditer(text)], key=lambda m: m.start()):
            if m.re is RE_PREFIX:
                if m.group(1) == "push_prefix":
                    prefix.append(m.group(2) or "")
                elif prefix:
                    prefix.pop()
                continue
            url = re.sub(r"\$\{?(\w+)\}?", lambda v: consts.get(v.group(1), v.group()), m.group(2))
            safe = bool(m.group(3)) and logins.route(path, m.group(3))
            facts.add("routes", f"{m.group(1).upper()} {path}:{''.join(prefix)}{url}", where(m),
                      function="", auth=["(in function)" if safe else "(none)"])
