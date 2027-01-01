"""Routes and what protects them: Flask and FastAPI (parsed with `ast`), Express (small tokenizer).
Django and Next.js, where the address comes from other files, are in django.py and nextjs.py.

The rule everywhere: when in doubt a route is open. A false alarm costs one recorded intent;
a route wrongly called protected costs the point of the tool.

A router can also be protected where it is mounted, often in another file
(`include_router(r, dependencies=[…])`, `app.use('/admin', requireAuth, r)`). Mounts are resolved
through imports; a router counts as protected only if every mount of it is.
"""
from __future__ import annotations

import ast
import re
from dataclasses import dataclass, field

NONE, HOOK, ROUTER, BODY = "(none)", "(before_request)", "(router)", "(in function)"

# names that mean "this checks who is calling". `auth` but not `author`; nothing optional.
AUTH_NAME = re.compile(
    r"auth(?!or(?!i))|log(?:ged)?_?in_?(?:required|user)|(?:is|ensure|require)_?log(?:ged)?_?in|requires?_|"
    r"(?-i:require[A-Z])|permission|roles?_?(?:required|checker)|admin_required|is_?admin|"
    r"current_?(?:active_?)?(?:user|admin|superuser)|"
    r"(?:verify|check|validate|get)_?(?:\w*_)?(?:token|api_?key|jwt)|(?:verify|check|validate)_?session|"
    r"api_?key|oauth2|jwt|bearer|ensure_?(?:admin|user)|protect|guard", re.I)
# sounds like it, but lets anyone through or is about something else
NOT_AUTH = re.compile(
    r"optional|maybe|csrf|unprotected|unauth|no_?auth|skip_?auth|limit|throttle|request_?form|"
    r"(?:service|repo|repository|client|config|settings|url|schema|logger|store)s?$|"
    r"requires?_?(?:json|body|field|param|method|post|get|http|safe|ssl|https|valid)", re.I)
GENERIC_TAIL = {"required", "any", "verify", "check", "user", "admin"}
DECLARED: set[str] = set()     # `auth_names` from the config of the repository being read


def is_auth(name: str) -> bool:
    """`login_required`, `authController.protect`, `auth.required`; not `auth_ns.doc`, not `get_session`."""
    head, _, tail = name.rpartition(".")
    if tail in DECLARED:
        return True
    if NOT_AUTH.search(tail):
        return False
    return bool(AUTH_NAME.search(tail)) or (tail in GENERIC_TAIL and bool(AUTH_NAME.search(head)))


@dataclass
class Route:
    method: str
    owner: str          # variable the route hangs on: app, bp, router
    url: str
    line: int
    function: str = ""
    auth: list[str] = field(default_factory=list)


@dataclass
class Module:
    routes: list[Route] = field(default_factory=list)
    routers: dict[str, bool] = field(default_factory=dict)   # variable -> protected where it is created
    per_file: set[str] = field(default_factory=set)          # owners whose key needs the file name
    mounts: list[tuple[str, str, bool]] = field(default_factory=list)  # parent var, child expression, guarded
    imports: dict[str, tuple[str, str | None]] = field(default_factory=dict)  # name -> (file, name there)


class Files(set):
    """Paths of the repository, also by file name: large projects ask for them thousands of times."""

    def __init__(self, paths):
        super().__init__(paths)
        self.named: dict[str, list[str]] = {}
        for p in self:
            self.named.setdefault(p.rpartition("/")[2], []).append(p)

    def ending(self, tail: str) -> set[str]:
        return {p for p in self.named.get(tail.rpartition("/")[2], ()) if p == tail or p.endswith("/" + tail)}


# --- Python --------------------------------------------------------------------------------
VERBS = {"get", "post", "put", "patch", "delete"}
RE_REJECT = re.compile(r"\b40[13]\b|HTTP_40[13]_|unauthorized|forbidden", re.I)


def _name(node: ast.AST | None) -> str:
    try:
        return ast.unparse(node) if node is not None else ""
    except Exception:  # noqa: BLE001 - a name we cannot print is not a name we trust
        return ""


def _lenient(call: ast.Call) -> bool:
    """get_user(required=False), HTTPBearer(auto_error=False): asks who you are, turns nobody away."""
    return any(isinstance(k.value, ast.Constant) and
               ((k.value.value is False and k.arg in ("required", "auto_error", "strict"))
                or (k.value.value is True and k.arg == "optional")) for k in call.keywords)


def _parse(text: str) -> ast.Module:
    try:
        return ast.parse(text)
    except SyntaxError:
        # Python 3.14 allows `except A, B:`; read it on an older Python too
        fixed = re.sub(r"^(\s*except\*?\s+)([\w.]+(?:\s*,\s*[\w.]+)+)\s*:", r"\1(\2):", text, flags=re.M)
        return ast.parse(fixed)


def _dep(node: ast.AST, aliases: dict) -> str | None:
    """The auth dependency inside Depends(f) / Security(f) / Annotated[T, Depends(f)] / an alias of it."""
    if isinstance(node, ast.Call):
        kind = _name(node.func).rsplit(".", 1)[-1]
        if kind in ("Depends", "Security"):
            target = node.args[0] if node.args else next(
                (k.value for k in node.keywords if k.arg == "dependency"), None)
            if isinstance(target, ast.Call):   # Depends(require_role("admin"))
                if _lenient(target):
                    return None
                target = target.func
            name = _name(target)
            if name and name not in aliases.get("", ()) and not NOT_AUTH.search(name) and (kind == "Security" or is_auth(name)):
                return f"{kind}({name})"
        return None
    if isinstance(node, ast.Subscript) and _name(node.value).rsplit(".", 1)[-1] == "Annotated":
        items = node.slice.elts if isinstance(node.slice, ast.Tuple) else []
        return next((d for d in (_dep(i, aliases) for i in items[1:]) if d), None)
    if isinstance(node, (ast.Name, ast.Attribute)):
        return aliases.get(_name(node).rsplit(".", 1)[-1])
    return None


def _deps_kw(call: ast.Call, aliases: dict) -> list[str]:
    for k in call.keywords:
        if k.arg == "dependencies" and isinstance(k.value, (ast.List, ast.Tuple)):
            return [d for d in (_dep(e, aliases) for e in k.value.elts) if d]
    return []


def _str(node: ast.AST | None) -> str | None:
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


def _kw(call: ast.Call, *names: str) -> ast.AST | None:
    return next((k.value for k in call.keywords if k.arg in names), None)


def _rejects(stmt: ast.stmt) -> bool:
    """`return …, 401`, `abort(403)`, `raise HTTPException(401)`."""
    if isinstance(stmt, ast.Return):
        v = stmt.value
        return isinstance(v, ast.Tuple) and any(RE_REJECT.search(_name(e)) for e in v.elts[1:])
    if isinstance(stmt, ast.Raise):
        return bool(RE_REJECT.search(_name(stmt.exc)))
    if isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Call):
        c = stmt.value
        return _name(c.func).rsplit(".", 1)[-1] == "abort" and bool(c.args) and bool(RE_REJECT.search(_name(c.args[0])))
    return False


def _body_guard(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    """Only the FIRST statement counts: `if not <check>:` that rejects at once. A later check, or one
    that applies to some inputs only (`if x and not …`), does not protect the route."""
    body = fn.body
    if body and isinstance(body[0], ast.Expr) and _str(body[0].value) is not None:
        body = body[1:]
    return bool(body) and isinstance(body[0], ast.If) and isinstance(body[0].test, ast.UnaryOp) \
        and isinstance(body[0].test.op, ast.Not) and _rejects(body[0].body[0])


def _hook_guard(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    """A before_request hook protects only if it can turn the caller away."""
    for n in ast.walk(fn):
        if isinstance(n, ast.stmt) and _rejects(n):
            return True
        if isinstance(n, ast.Return) and isinstance(n.value, ast.Call):
            called = _name(n.value.func).rsplit(".", 1)[-1]
            if called == "unauthorized" or (called == "redirect" and "login" in _name(n.value)):
                return True
        if isinstance(n, ast.Call) and _name(n.func).rsplit(".", 1)[-1] == "abort" and n.args \
                and _name(n.args[0]) == "404":
            return True
    return False


def _py_lenient(tree: ast.Module) -> set[str]:
    """Names of schemes created so that they never reject."""
    return {t.id for n in tree.body if isinstance(n, ast.Assign) and isinstance(n.value, ast.Call)
            and _lenient(n.value) for t in n.targets if isinstance(t, ast.Name)}


def _py_aliases(tree: ast.Module, lenient: set[str]) -> dict[str, str]:
    out = {}
    for n in tree.body:
        target = value = None
        if isinstance(n, ast.Assign) and len(n.targets) == 1:
            target, value = n.targets[0], n.value
        elif isinstance(n, ast.AnnAssign):
            target, value = n.target, n.value
        elif hasattr(ast, "TypeAlias") and isinstance(n, ast.TypeAlias):
            target, value = n.name, n.value
        if isinstance(target, ast.Name) and isinstance(value, ast.Subscript):
            out[target.id] = _dep(value, {"": lenient}) or ""
    return out


def _py_target(path: str, level: int, module: str, files: Files) -> str | None:
    """File a Python import points at; None when unknown or ambiguous."""
    tail = module.replace(".", "/")
    if level:
        base = path.split("/")[:-level]
        cands = ["/".join(base + ([tail] if tail else []))]
        hits = {c for b in cands for c in (f"{b}.py", f"{b}/__init__.py".lstrip("/")) if c in files}
    else:
        ends = (f"{tail}.py", f"{tail}/__init__.py")
        hits = {e for e in ends if e in files} or files.ending(ends[0]) | files.ending(ends[1])
    return hits.pop() if len(hits) == 1 else None


def _python(path: str, tree: ast.Module, aliases: dict, files: set[str]) -> Module:
    mod = Module()
    prefixes: dict[str, str] = {}
    hooks: set[str] = set()
    nodes = list(ast.walk(tree))
    for n in nodes:
        if isinstance(n, ast.ImportFrom):
            src = _py_target(path, n.level, n.module or "", files)
            for a in n.names:
                sub = _py_target(path, n.level, ".".join(filter(None, [n.module, a.name])), files)
                if sub:
                    mod.imports[a.asname or a.name] = (sub, None)
                elif src:
                    mod.imports[a.asname or a.name] = (src, a.name)
        elif isinstance(n, ast.Import):
            for a in n.names:
                target = _py_target(path, 0, a.name, files)
                if target:
                    mod.imports[a.asname or a.name] = (target, None)
        elif isinstance(n, (ast.Assign, ast.AnnAssign)) and isinstance(n.value, ast.Call):
            targets = n.targets if isinstance(n, ast.Assign) else [n.target]
            kind = _name(n.value.func).rsplit(".", 1)[-1]
            if kind in ("FastAPI", "APIRouter"):
                for t in targets:
                    var = _name(t)
                    mod.routers[var] = bool(_deps_kw(n.value, aliases))
                    prefixes[var] = _str(_kw(n.value, "prefix")) or ""
                    if kind == "APIRouter":
                        mod.per_file.add(var)
        elif isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "include_router":
            child = n.args[0] if n.args else _kw(n, "router")
            mod.mounts.append((_name(n.func.value), _name(child), bool(_deps_kw(n, aliases))))
        elif isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for d in n.decorator_list:
                if isinstance(d, ast.Attribute) and d.attr in ("before_request", "before_app_request") \
                        and _hook_guard(n):
                    hooks.add(_name(d.value))

    for fn in (n for n in nodes if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))):
        decs = fn.decorator_list
        found = []
        for i, d in enumerate(decs):
            if not (isinstance(d, ast.Call) and isinstance(d.func, ast.Attribute)):
                continue
            verb = d.func.attr
            if verb not in VERBS | {"route", "api_route", "websocket"}:
                continue
            url = _str(d.args[0] if d.args else _kw(d, "path", "rule"))
            if url is None or not (url.startswith("/") or (url == "" and _name(d.func.value) in mod.routers)):
                continue
            found.append((i, d, verb, url))
        if not found:
            continue
        a = fn.args
        params = [_dep(x, aliases) for arg in a.posonlyargs + a.args + a.kwonlyargs for x in [arg.annotation] if x]
        params += [_dep(x, aliases) for x in a.defaults + a.kw_defaults if x]
        for i, d, verb, url in found:
            owner = _name(d.func.value)
            # decorators run bottom-up: one written ABOVE the route decorator never sees the request
            names = [_name(x.func if isinstance(x, ast.Call) else x) for j, x in enumerate(decs)
                     if j > i and all(j != k for k, *_ in found)]
            auth = [f"@{x}" for x in names if is_auth(x)] + _deps_kw(d, aliases) + [p for p in params if p]
            if not auth and owner in hooks:
                auth = [HOOK]
            if not auth and _body_guard(fn):
                auth = [BODY]
            if verb == "websocket":
                methods = ["WS"]
            elif verb in VERBS:
                methods = [verb.upper()]
            else:
                m = _kw(d, "methods")
                methods = [s.upper() for s in map(_str, getattr(m, "elts", [])) if s] or ["GET"]
            for meth in methods:
                mod.routes.append(Route(meth, owner, prefixes.get(owner, "") + url, d.lineno, fn.name, sorted(set(auth))))
    return mod


# --- Express -------------------------------------------------------------------------------
JS_EXT = (".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx")
RE_EXPRESS = re.compile(r"""(?:require\(\s*|from\s+)['"]express['"]""")
RE_JS_ROUTER = re.compile(r"\b([A-Za-z_$][\w$]*)\s*(?::\s*[\w.]+\s*)?=\s*(?:express\s*\(\s*\)|(?:express\.)?Router\s*\()")
RE_JS_IMPORT = re.compile(r"""\bimport\s+(?:([A-Za-z_$][\w$]*)\s*,?\s*)?(?:\{([^}]*)\}\s*)?from\s+['"](\.[^'"]*)['"]"""
                          r"""|\b(?:const|let|var)\s+(?:([A-Za-z_$][\w$]*)|\{([^}]*)\})\s*=\s*require\(\s*['"](\.[^'"]*)['"]\s*\)""")
RE_JS_CALL = re.compile(r"(?<![\w$.])([A-Za-z_$][\w$]*)\s*\.\s*(get|post|put|patch|delete|all|use|route)\s*(?:<[^()]*?>)?\s*\(")
RE_JS_CHAIN = re.compile(r"\s*\.\s*(get|post|put|patch|delete|all)\s*\(")
RE_JS_REJECT_FIRST = re.compile(
    r"^(?:async\s+)?(?:function\b[^{]*|\(?[^{]*?\)?\s*=>\s*)\{\s*if\s*\(\s*![^&]*?\)\s*\{?\s*(?:return\s+)?"
    r"[\w$]+\s*\.\s*(?:status|sendStatus)\(\s*40[13]\b")
RE_JS_LENIENT = re.compile(r"\b(?:credentialsRequired|required)\s*:\s*false\b|\boptional\s*:\s*true\b")
_OPEN, _CLOSE = "([{", ")]}"


def _js_skip(s: str, i: int) -> int:
    """If a string, template, comment or regex literal starts at i, the index just after it; else i."""
    c = s[i]
    if c in "'\"`":
        j = i + 1
        while j < len(s) and s[j] != c:
            if s[j] == "\\":
                j += 1
            elif c == "`" and s.startswith("${", j):
                j = _js_close(s, j + 1)
            elif c != "`" and s[j] == "\n":
                return j
            j += 1
        return min(j + 1, len(s))
    if s.startswith("//", i):
        j = s.find("\n", i)
        return len(s) if j < 0 else j
    if s.startswith("/*", i):
        j = s.find("*/", i + 2)
        return len(s) if j < 0 else j + 2
    if c == "/":
        before = s[max(0, i - 40):i].rstrip()
        if not before or before[-1] in "(,=:[!&|?{};+" or re.search(r"\b(return|typeof|case)$", before):
            j, cls = i + 1, False
            while j < len(s) and s[j] != "\n":
                if s[j] == "\\":
                    j += 1
                elif s[j] == "[":
                    cls = True
                elif s[j] == "]":
                    cls = False
                elif s[j] == "/" and not cls:
                    return j + 1
                j += 1
    return i


def _js_close(s: str, i: int) -> int:
    """Index of the bracket that closes the one at i (or the end of the text)."""
    depth = 0
    while i < len(s):
        j = _js_skip(s, i)
        if j > i:
            i = j
            continue
        if s[i] in _OPEN:
            depth += 1
        elif s[i] in _CLOSE:
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return len(s)


def _js_args(s: str) -> list[str]:
    out, start, depth, i = [], 0, 0, 0
    while i < len(s):
        j = _js_skip(s, i)
        if j > i:
            i = j
            continue
        if s[i] in _OPEN:
            depth += 1
        elif s[i] in _CLOSE:
            depth -= 1
        elif s[i] == "," and depth == 0:
            out.append(s[start:i].strip())
            start = i + 1
        i += 1
    out.append(s[start:].strip())
    return [a for a in out if a]


def _js_blank(s: str) -> str:
    """Comments replaced by spaces (offsets and line numbers stay)."""
    out, i = [], 0
    while i < len(s):
        j = _js_skip(s, i)
        if j > i:
            piece = s[i:j]
            out.append(re.sub(r"[^\n]", " ", piece) if piece[:2] in ("//", "/*") else piece)
            i = j
        else:
            out.append(s[i])
            i += 1
    return "".join(out)


def _js_is_function(arg: str) -> bool:
    return bool(re.match(r"(?:async\s+)?(?:function\b|\([^)]*\)\s*(?::[^=]+)?=>|[\w$]+\s*=>)", arg))


def _js_auth(args: list[str]) -> list[str]:
    out = []
    for a in args:
        if a.startswith("["):
            out += _js_auth(_js_args(a[1:-1]))
            continue
        if _js_is_function(a) or a.startswith("require("):
            continue
        m = re.match(r"[\w$.]+", a)
        if m and is_auth(m.group(0)) and not RE_JS_LENIENT.search(a):
            out.append(m.group(0))
    return out


def _js_path(arg: str) -> str | None:
    m = re.fullmatch(r"""(['"`])(.*)\1""", arg, re.S)
    return m.group(2) if m else None


def _js_target(path: str, spec: str, files: set[str]) -> str | None:
    parts = path.split("/")[:-1]
    for p in spec.split("/"):
        if p == "..":
            if not parts:
                return None
            parts.pop()
        elif p not in (".", ""):
            parts.append(p)
    base = "/".join(parts)
    stem = re.sub(r"\.[cm]?jsx?$", "", base)
    for c in [base] + [stem + e for e in JS_EXT] + [f"{base}/index{e}" for e in JS_EXT]:
        if c in files:
            return c
    return None


def _express(path: str, text: str, files: set[str]) -> Module | None:
    if not RE_EXPRESS.search(text):
        return None
    s = _js_blank(text)
    mod = Module()
    for m in RE_JS_ROUTER.finditer(s):
        mod.routers[m.group(1)] = False
    for m in RE_JS_IMPORT.finditer(s):
        default, named, spec = (m.group(1), m.group(2), m.group(3)) if m.group(3) else (m.group(4), m.group(5), m.group(6))
        target = _js_target(path, spec, files)
        if not target:
            continue
        if default:
            mod.imports[default] = (target, None)
        for item in (named or "").split(","):
            bits = re.split(r"\s+as\s+|\s*:\s*", item.strip().removeprefix("type "))
            if bits[0]:
                mod.imports[bits[-1]] = (target, bits[0])
    known = set(mod.routers) | {"app", "router"}
    gates: list[tuple[str, str]] = []     # (router, path prefix) guarded from here on

    def gated(owner: str, url: str) -> bool:
        return any(o == owner and (p == "/" or url == p or url.startswith(p.rstrip("/") + "/")) for o, p in gates)

    # skip matches inside strings: collect the spans of string literals once
    spans, i = [], 0
    while i < len(s):
        j = _js_skip(s, i)
        if j > i:
            spans.append((i, j))
            i = j
        else:
            i += 1

    def add(verb: str, owner: str, url: str, args: list[str], pos: int, extra: list[str]) -> None:
        auth = _js_auth(args[:-1]) + extra
        if not auth and gated(owner, url):
            auth = [ROUTER]
        if not auth and args and RE_JS_REJECT_FIRST.match(args[-1]):
            auth = [BODY]
        last = args[-1] if args else ""
        fn = "" if _js_is_function(last) else (re.match(r"[\w$.]*", last) or [""])[0]
        mod.routes.append(Route("ANY" if verb == "all" else verb.upper(), owner, url,
                                s.count("\n", 0, pos) + 1, fn, sorted(set(auth))))

    k = 0
    for m in RE_JS_CALL.finditer(s):
        while k < len(spans) and spans[k][1] <= m.start():
            k += 1
        if k < len(spans) and spans[k][0] <= m.start():
            continue
        owner, verb = m.groups()
        if owner not in known:
            continue
        end = _js_close(s, m.end() - 1)
        args = _js_args(s[m.end():end])
        url = _js_path(args[0]) if args else None
        if verb == "use":
            rest = args[1:] if url is not None else args
            guard = _js_auth(rest)
            last = rest[-1] if rest else ""
            req = re.match(r"""require\(\s*['"](\.[^'"]*)['"]\s*\)$""", last)
            if req:
                target = _js_target(path, req.group(1), files)
                if target:
                    mod.imports[last] = (target, None)
            is_router = last in mod.routers or last in mod.imports and not is_auth(last)
            if is_router:
                mod.mounts.append((owner, last, bool(_js_auth(rest[:-1])) or gated(owner, url or "/")))
            elif guard:
                gates.append((owner, url or "/"))
        elif url is None or not (url.startswith("/") or url == "*"):
            continue
        elif verb == "route":
            extra: list[str] = []
            pos = end + 1
            while c := RE_JS_CHAIN.match(s, pos):
                stop = _js_close(s, c.end() - 1)
                cargs = _js_args(s[c.end():stop])
                if c.group(1) == "all" and cargs and len(_js_auth(cargs)) == len(cargs):
                    extra = extra + _js_auth(cargs)      # .all(requireAuth) covers what follows
                else:
                    add(c.group(1), owner, url, cargs, c.start(1), extra)
                pos = stop + 1
        elif len(args) >= 2:
            if verb == "all" and len(_js_auth(args[1:])) == len(args) - 1:
                star = url.rstrip("*").rstrip("/") or "/"
                gates.append((owner, star))              # app.all('/admin/*', requireAuth)
            else:
                add(verb, owner, url, args[1:], m.start(), [])
    for r in mod.routes:
        mod.per_file.add(r.owner)
    return mod


# --- both ----------------------------------------------------------------------------------
def _resolve(mods: dict[str, Module], path: str, expr: str, depth: int = 0) -> tuple[str, str] | None:
    """(file, variable) of the router an expression names, through imports and re-exports."""
    mod = mods.get(path)
    if mod is None or depth > 5:
        return None
    if expr in mod.routers:
        return path, expr
    if expr in mod.imports:
        target, name = mod.imports[expr]
        if name is None:             # a module: JavaScript's default export
            only = list(mods[target].routers) if target in mods else []
            return (target, only[0]) if len(only) == 1 else None
        return _resolve(mods, target, name, depth + 1)
    head, _, attr = expr.rpartition(".")
    if head in mod.imports and mod.imports[head][1] is None:
        return _resolve(mods, mod.imports[head][0], attr, depth + 1)
    return None


def extract(texts: dict[str, str], auth_names: list[str] | tuple = ()) -> tuple[list[dict], list[str]]:
    """({value, auth, function, where} per route, Python files that could not be parsed)."""
    DECLARED.clear()
    DECLARED.update(auth_names)
    files = Files(texts)
    trees, failed = {}, []
    for path, text in texts.items():
        if path.endswith(".py"):
            try:
                trees[path] = _parse(text)
            except (SyntaxError, ValueError, RecursionError):
                failed.append(path)
    lenient = set().union(*map(_py_lenient, trees.values()))
    aliases: dict = {}
    for tree in trees.values():
        for name, dep in _py_aliases(tree, lenient).items():
            # the same alias name defined twice, once without auth: trust neither
            aliases[name] = dep if aliases.get(name, dep) == dep else ""
    aliases = {k: v for k, v in aliases.items() if v} | {"": lenient}   # "": names that never reject
    mods = {p: _python(p, t, aliases, files) for p, t in trees.items()}
    from . import django, nextjs      # they use the helpers above
    extra = django.read(trees, mods, files)
    repo = nextjs.Repo(texts, files)
    for path, text in texts.items():
        if path.endswith(JS_EXT):
            mod = _express(path, text, files)
            if mod:
                mods[path] = mod
            mod = nextjs.read(path, text, repo)
            if mod:
                extra[path] = mod

    mounts: dict[tuple[str, str], list[tuple[tuple[str, str], bool]]] = {}
    for path, mod in mods.items():
        for parent, child, guarded in mod.mounts:
            target = _resolve(mods, path, child)
            if target:
                mounts.setdefault(target, []).append((_resolve(mods, path, parent) or (path, parent), guarded))

    def protected(node: tuple[str, str], seen: frozenset = frozenset()) -> bool:
        if node in seen:
            return False
        path, var = node
        if path in mods and mods[path].routers.get(var):
            return True
        up = mounts.get(node, [])
        return bool(up) and all(g or protected(parent, seen | {node}) for parent, g in up)

    # Every file may call its blueprint `bp`. Where several files then have the same address, each gets an entry of its
    # own, named after the file: merged into one, a file that is open would hide that another one lost its login.
    shared: dict[str, set[str]] = {}
    for path, mod in mods.items():
        for r in mod.routes:
            if r.owner not in mod.per_file:
                shared.setdefault(f"{r.method} {r.owner}:{r.url}", set()).add(path)
    owners: dict[str, str] = {}

    merged: dict[str, dict] = {}
    for path, mod in [*mods.items(), *extra.items()]:
        for r in mod.routes:
            auth = r.auth or ([ROUTER] if protected((path, r.owner)) else [NONE])
            owner = path if r.owner in mod.per_file else r.owner
            name = key = f"{r.method} {owner}:{r.url}"
            if len(shared.get(name, ())) > 1 and path in mods:
                key = f"{r.method} {path}:{r.url}"
                if owners.setdefault(key, owner) != owner:      # two blueprints in one file
                    key = f"{r.method} {path}#{owner}:{r.url}"
            old = merged.get(key)
            if old:   # same key twice: the weakest protection is the truth
                old["where"].append(f"{path}:{r.line}")
                if NONE in (old["auth"][0], auth[0]):
                    old["auth"], old["function"] = [NONE], r.function if auth[0] == NONE else old["function"]
                continue
            merged[key] = {"value": key, "auth": auth, "function": r.function, "where": [f"{path}:{r.line}"]}
            if key != name:
                merged[key]["shared_name"] = name
    return list(merged.values()), sorted(failed)
