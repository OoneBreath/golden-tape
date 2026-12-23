"""Next.js entry points: route handlers (`app/**/route.ts`), `pages/api/**` and Server Actions.

A Server Action (`'use server'`) is a public POST endpoint, even when the page that uses it asks for a
login. Middleware (`middleware.ts`, `proxy.ts`) is not counted as protection: which paths it covers is
decided while it runs. Pages themselves are not listed.
"""
from __future__ import annotations

import re

from . import routes as R

VERBS = ("GET", "POST", "PUT", "PATCH", "DELETE")
_EXT = r"\.(?:js|mjs|cjs|ts|tsx|jsx)$"
RE_APP = re.compile(r"^(?:(?P<root>(?:(?!app/)[^/]+/)*?))(?:src/)?app/(?P<url>(?:.+/)?)route" + _EXT)
RE_PAGES = re.compile(r"^(?:(?P<root>(?:(?!pages/)[^/]+/)*?))(?:src/)?pages/api/(?P<url>.+)" + _EXT)
RE_USE_SERVER = re.compile(r"""\s*(['"])use server\1""")
_ID = r"[A-Za-z_$][\w$]*"
# a session or user looked up by the caller's own cookie or token
RE_LOOKUP = re.compile(r"^(?:auth|currentUser|unstable_getServerSession|authenticate(?:User|Request)?|(?:validate|verify)Request|"
                       r"(?:get|verify|validate|check|fetch|load|read)\w*(?:Session|User|Auth|Admin))$")
RE_TOKEN = re.compile(r"^(?:getToken|(?:verify|validate|check)\w*(?:Token|Jwt|JWT|Signature))$")
# tokens that arrive by e-mail or belong to a form, not to a signed-in user
RE_OTHER_TOKEN = re.compile(r"reset|invit|unsubscribe|csrf|captcha|turnstile|e?mail|magic|refresh|push|device|share", re.I)
# what a lookup may be given: the request itself, never something the caller typed in (`getUser(params.id)`)
OWN_ARGS = {"req", "request", "res", "response", "context", "ctx", "headers", "cookies", "cookieStore", "await", "auth",
            "authOptions", "authConfig", "options", "nextAuthOptions", "process", "true", "false", "token", "sessionToken",
            "accessToken", "jwt", "session", "secret"}
RE_INPUT = re.compile(r"\.\s*(?:body|query|json|formData|params|searchParams|nextUrl|url)\b")
# throws or redirects by itself when nobody is signed in
RE_ENFORCE = re.compile(r"^(?:(?:require|enforce|assert)(?:Current)?(?:Auth\w*|User(?:Id)?|Session|Admin|Login|LoggedIn|SignedIn)|"
                        r"ensure(?:Auth\w*|Admin|LoggedIn|SignedIn)|protect)$")
# a wrapper around the handler; Auth.js `auth(handler)` only adds req.auth and lets everyone through
RE_WRAPPER = re.compile(r"^with(?:Api|Page|Route|Admin)?(?:Auth|Admin|Authentication|AuthRequired|RequiredAuth)$")
# next-safe-action and similar: `authActionClient.schema(…).action(…)`
RE_CLIENT = re.compile(r"^(?:auth(?!or)|protected|admin)\w*(?:Client|Procedure)$")
RE_REJECT = re.compile(r"\b40[13]\b|unauthori[sz]ed|unauthenticated|forbidden|\bredirect\s*\(|\bnotFound\s*\(|\bthrow\b|"
                       r"sign.?in|log.?in|access.?denied|not.?allowed|\berror\b", re.I)
RE_EXIT = re.compile(r"\s*(?:return\b|throw\b|(?:await\s+)?(?:redirect|permanentRedirect|notFound|unauthorized|forbidden)\s*\()")
RE_BAD_REQUEST = re.compile(r"\b(?:4\d\d|50[0-4])\b")
RE_WRITES = re.compile(r"\.\s*(?:create|update|delete|insert|upsert|remove|save|set|write|execute|send|push|publish|query|run)\w*\s*[(`]")
_CONTINUES = re.compile(r"\s*(?:[.?:=+\-*/%&|^,<>\[(`]|instanceof\b|in\b|as\b|satisfies\b)")


def _ws(s: str, i: int) -> int:
    while i < len(s) and (s[i].isspace() or s[i] == ";"):
        i += 1
    return i


def _statement_end(s: str, i: int) -> int:
    """End of a simple statement: `;`, or a line break where the next line does not continue it."""
    while i < len(s):
        j = R._js_skip(s, i)
        if j > i:
            i = j
            continue
        if s[i] in R._OPEN:
            i = R._js_close(s, i) + 1
            continue
        if s[i] == ";" or s[i] in R._CLOSE:
            return i
        if s[i] == "\n":
            before = s[:i].rstrip()
            if before and before[-1] not in "=(,+-*/%&|^?:<.[{" and not before.endswith("=>") \
                    and not _CONTINUES.match(s, i):
                return i
        i += 1
    return len(s)


def _params_end(s: str, i: int) -> int:
    """From the `(` of the parameters: index of the body `{`, or of the token after `=>`; -1 if unclear."""
    i = R._js_close(s, i) + 1
    angle = 0
    k = i
    while k < len(s):
        if s.startswith("=>", k):
            return _ws(s, k + 2)
        c = s[k]
        if c == "<":
            angle += 1
        elif c == ">":
            angle -= 1
        elif c == "{":
            before = s[i:k].rstrip()
            if angle > 0 or (before and before[-1] in ":|&,"):
                k = R._js_close(s, k)      # part of the return type
            else:
                return k
        elif c == "(":
            k = R._js_close(s, k)
        elif c in ";)}":
            return -1
        k += 1
    return -1


def _body(expr: str) -> str | None:
    """The `{…}` of a function expression or declaration, without the braces; None if it is not one."""
    m = re.match(rf"(?:async\s+)?(?:function\b\s*\*?\s*(?:{_ID})?\s*)?(?:<[^()]*>\s*)?(?=\()", expr)
    if m and (m.end() or expr.startswith("(")):
        at = _params_end(expr, m.end())
    else:
        m = re.match(rf"(?:async\s+)?{_ID}\s*=>\s*", expr)
        at = m.end() if m else -1
    if at < 0 or at >= len(expr) or expr[at] != "{":
        return None
    return expr[at + 1:R._js_close(expr, at)]


def _split(s: str, op: str) -> list[str]:
    out, start, i = [], 0, 0
    while i < len(s):
        j = R._js_skip(s, i)
        if j > i:
            i = j
        elif s[i] in R._OPEN:
            i = R._js_close(s, i) + 1
        elif s.startswith(op, i):
            out.append(s[start:i].strip())
            i += len(op)
            start = i
        else:
            i += 1
    return out + [s[start:].strip()]


def _denies(cond: str, who: set[str]) -> bool:
    """True when the condition holds for every caller who is not signed in. `a || b` needs one such part."""
    for part in _split(cond, "||"):
        while part.startswith("(") and R._js_close(part, 0) == len(part) - 1:
            part = part[1:-1].strip()
        m = re.fullmatch(rf"!\s*({_ID})(?:\s*\??\.\s*{_ID})*", part)
        if m and m.group(1) in who:
            return True
        m = re.fullmatch(rf"!\s*(?:{_ID}\s*\.\s*)?auth(?:\s*\??\.\s*{_ID})*", part)   # Auth.js: !req.auth
        if m and "." in part and "req.auth" in who:
            return True
        m = re.fullmatch(rf"({_ID})(?:\s*\??\.\s*{_ID})*\s*(!==?|===?)\s*(.+)", part, re.S)
        if m and m.group(1) in who:
            other = m.group(3)
            if m.group(2)[0] == "!" and re.fullmatch(r"""(['"])[^'"]+\1|true""", other):
                return True
            if m.group(2)[0] == "=" and other in ("null", "undefined"):
                return True
        # a shared secret: header !== `Bearer ${<a secret from the environment>}`
        m = re.fullmatch(r".+?!==\s*(.+)|(.+?)\s*!==.+", part, re.S)
        if m and "&&" not in part and "NEXT_PUBLIC" not in part and re.search(r"\bprocess\.env\.\w*(?:SECRET|TOKEN|KEY|PASSWORD)\w*", part):
            return True
        if len(_split(part, "||")) > 1 and _denies(part, who):
            return True
    return False


def _exits(block: str) -> bool:
    """The block always leaves the function (its last statement does)."""
    last, i = "", _ws(block, 0)
    while i < len(block):
        end = _statement_end(block, i)
        last = block[i:end]
        i = _ws(block, max(end, i) + (0 if end > i else 1))
    return bool(RE_EXIT.match(last))


def _call_name(expr: str) -> str:
    expr = re.sub(r"^\(?\s*await\s+", "", expr.strip())
    m = re.match(rf"((?:{_ID}\s*(?:\([^()]*\))?\s*\??\.\s*)*{_ID})\s*(?:<[^()]*>)?\s*\(", expr)
    return re.sub(r"\([^()]*\)|\s|\?", "", m.group(1)) if m else ""


def _lookup(name: str, expr: str, who: set[str]) -> bool:
    tail = name.rpartition(".")[2]
    if R.NOT_AUTH.search(tail):
        return False
    if RE_TOKEN.match(tail):
        return not RE_OTHER_TOKEN.search(tail)
    if not RE_LOOKUP.match(tail):
        return False
    at = expr.index("(", expr.index(tail))
    args = re.sub(r"""(['"`])[^'"`]*\1""", "", expr[at + 1:R._js_close(expr, at)])
    return not RE_INPUT.search(args) and set(re.findall(rf"(?<![\w$.]){_ID}(?!\s*:)", args)) <= OWN_ARGS | who


def _enforces(name: str) -> bool:
    tail = name.rpartition(".")[2]
    return tail in R.DECLARED or bool(RE_ENFORCE.match(tail)) and not R.NOT_AUTH.search(tail)


def _after_try(body: str, i: int) -> bool:
    """A refusal by `throw` holds only if the catch leaves the function too, or nothing follows it."""
    i = _ws(body, i)
    leaves = True
    while m := re.match(r"(catch|finally)\s*(?:\([^)]*\)\s*)?\{", body[i:]):
        end = R._js_close(body, i + m.end() - 1)
        if m.group(1) == "catch":
            leaves = _exits(body[i + m.end():end])
        i = _ws(body, end + 1)
    return leaves or i >= len(body)


def guarded(body: str, wrapped_by_auth: bool = False) -> bool:
    """Does the function turn strangers away before it does anything else?

    Allowed before the check: plain declarations, and early exits with an error status."""
    who: set[str] = {"req.auth"} if wrapped_by_auth else set()
    i = _ws(body, 0)
    while i < len(body):
        m = RE_USE_SERVER.match(body, i)
        if m:
            i = _ws(body, m.end())
            continue
        if re.match(r"try\s*\{", body[i:]):
            at = body.index("{", i)
            close = R._js_close(body, at)
            inner = body[at + 1:close]
            return _after_try(body, close + 1) and (_guarded_with(inner, who) if who else guarded(inner, wrapped_by_auth))
        m = re.match(r"if\s*\(", body[i:])
        if m:
            at = i + m.end() - 1
            close = R._js_close(body, at)
            cond = body[at + 1:close].strip()
            k = close + 1
            while k < len(body) and body[k].isspace():
                k += 1
            if k < len(body) and body[k] == "{":
                end = R._js_close(body, k)
                then, i = body[k + 1:end], end + 1
            else:
                end = _statement_end(body, k)
                then, i = body[k:end], end
            if not _exits(then):
                return False
            if _denies(cond, who):
                last = then.strip().rstrip(";").strip()
                return bool(RE_REJECT.search(then)) or last in ("return", "return null", "return false", "return undefined")
            if not RE_BAD_REQUEST.search(then) or re.match(r"\s*else\b", body[i:]):
                return False
            i = _ws(body, i)
            continue
        end = _statement_end(body, i)
        st = body[i:end].strip()
        m = re.match(r"(?:const|let|var)\s+", st)
        if not m:
            return _enforces(_call_name(st))
        parts = _split(re.sub(r"=>", "\0\0", st[m.end():]), "=")
        if len(parts) == 1 and end > i:       # `let user;`
            i = _ws(body, end)
            continue
        if len(parts) < 2 or RE_WRITES.search(st):
            return False
        left, right = parts[0], "=".join(parts[1:]).replace("\0\0", "=>")
        name = _call_name(right)
        if _enforces(name):
            return True
        names = set(re.findall(_ID, re.sub(rf"{_ID}\s*:", "", left.split(":")[0] if left[0] not in "{[" else left)))
        root = re.match(rf"\(?\s*({_ID})\s*\??\.", right)
        if _lookup(name, right, who) or (root and root.group(1) in who and "||" not in right and not re.search(r"\?(?!\.)", right)):
            who |= names
        else:
            who -= names
        if end <= i:
            return False
        i = _ws(body, end)
    return False


def _guarded_with(body: str, who: set[str]) -> bool:
    # a session read before `try {`: hand it over as if it were declared inside
    return guarded("".join(f"const {w} = auth();\n" for w in sorted(who) if w != "req.auth") + body, "req.auth" in who)


# --- one file ------------------------------------------------------------------------------
def _declared(s: str, name: str) -> str | None:
    """Source of `function name…` or of the value in `const name = …`."""
    m = re.search(rf"(?:^|[\s;}}])((?:async\s+)?function\s*\*?\s+{re.escape(name)}\s*[(<])", s)
    if m:
        return s[m.start(1):]
    m = re.search(rf"\b(?:const|let|var)\s+{re.escape(name)}\b\s*(?::[^=]+)?=(?!=|>)\s*", s)
    return s[m.end():_statement_end(s, m.end())] if m else None


class Repo:
    """Finds a function another file exports: `import { withTeam } from '@/lib/auth'`."""

    def __init__(self, texts: dict[str, str], files: R.Files):
        self.texts, self.files = texts, files
        self.blank: dict[str, str] = {}
        self.known: dict[tuple[str, str], tuple[str, str, str] | None] = {}

    def text(self, path: str) -> str:
        if path not in self.blank:
            self.blank[path] = R._js_blank(self.texts[path])
        return self.blank[path]

    def file(self, path: str, spec: str) -> str | None:
        if spec.startswith("."):
            return R._js_target(path, spec, self.files)
        if not re.match(r"[@~]/|src/", spec):
            return None
        tail = re.sub(r"^[@~]/", "", spec)
        hits = {f for e in R.JS_EXT for t in (tail + e, f"{tail}/index{e}") for f in self.files.ending(t)}
        if len(hits) > 1:                       # several apps in one repository: the one next to us
            root = re.split(r"(?:^|/)(?:src|app|pages|lib)/", path)[0]
            hits = {f for f in hits if f.startswith(root + "/" if root else "")
                    and f.removeprefix(root).lstrip("/") in (tail_of(f, tail), "src/" + tail_of(f, tail))}
        return hits.pop() if len(hits) == 1 else None

    def find(self, path: str, s: str, name: str, depth: int = 0) -> tuple[str, str, str] | None:
        """(file, its text, source of the function) for a name used in `path`."""
        if (path, name) not in self.known:
            self.known[path, name] = None        # a circle of re-exports ends here
            self.known[path, name] = self._find(path, s, name, depth)
        return self.known[path, name]

    def _find(self, path: str, s: str, name: str, depth: int) -> tuple[str, str, str] | None:
        src = _declared(s, name)
        if src:
            return path, s, src
        if depth > 3:
            return None
        for m in re.finditer(r"""\b(?:import|export)\s+([^;'"]*?)\s*from\s+['"]([^'"]+)['"]""", s):
            names, there = m.group(1), None
            if names.strip() == "*":
                there = name
            for item in re.sub(r"^[^{]*\{|\}[^}]*$", "", names).split(",") if "{" in names else []:
                bits = item.strip().split(" as ")
                if bits[-1].strip() == name:
                    there = bits[0].strip()
            if there and (target := self.file(path, m.group(2))):
                hit = self.find(target, self.text(target), there, depth + 1)
                if hit:
                    return hit
        return None


def tail_of(f: str, tail: str) -> str:
    return f[f.rindex(tail):]


def _returned(src: str) -> str | None:
    """What a wrapper gives back: `return async (…) => {…}` or `(handler) => async (…) => {…}`."""
    body = _body(src)
    if body is None:
        m = re.match(r"(?:async\s+)?(?:<[^()]*>\s*)?(?=\()", src)
        at = _params_end(src, m.end()) if m else -1
        return src[at:] if at > 0 else None
    i = _ws(body, 0)
    while i < len(body):
        end = _statement_end(body, i)
        m = re.match(r"return\s+", body[i:end])
        if m:
            return body[i + m.end():end]
        if re.match(r"(?:if|for|while|switch|try)\b", body[i:]):
            return None                          # gives back different things: not followed
        i = _ws(body, max(end, i + 1))
    return None


def _auth_of(s: str, expr: str | None, path: str, repo: Repo, depth: int = 0) -> list[str]:
    if not expr or depth > 4:
        return []
    body = _body(expr)
    if body is not None:
        return [R.BODY] if guarded(body) else []
    m = re.fullmatch(rf"({_ID})\s*;?", expr.strip())
    if m:
        return _auth_of(s, _declared(s, m.group(1)), path, repo, depth + 1)
    name = _call_name(expr)
    tail = name.rpartition(".")[2]
    if not name:
        return []
    root = re.match(_ID, name)
    if root and "." in expr and (RE_CLIENT.match(root[0]) or root[0] in R.DECLARED) and re.search(r"\.\s*(?:action|query|mutation)\s*\(", expr):
        return [root[0]]
    at = expr.index("(")
    call = expr[:R._js_close(expr, at)]
    if R.RE_JS_LENIENT.search(call):
        return []
    if tail in R.DECLARED or RE_WRAPPER.match(tail):
        return [tail]
    for a in R._js_args(call[at + 1:]):
        body = _body(a)
        if body is None and re.fullmatch(_ID, a):
            src = _declared(s, a)
            body = _body(src) if src else None
        if body is not None and guarded(body, wrapped_by_auth=tail == "auth"):
            return [R.BODY]
    hit = repo.find(path, s, name) if "." not in name else None
    if hit:
        where, text, src = hit
        inner = _returned(src)
        if inner and _auth_of(text, inner, where, repo, depth + 1):
            return [name]
    return []


def _exports(s: str) -> dict[str, tuple[str | None, int]]:
    """exported name -> (its source, position). `*` stands for `export * from`."""
    out: dict[str, tuple[str | None, int]] = {}
    for m in re.finditer(rf"\bexport\s+(?:(default)\s+)?((?:async\s+)?function\s*\*?\s*({_ID})?\s*[(<])", s):
        out[m.group(1) or m.group(3) or ""] = (s[m.start(2):], m.start())
    for m in re.finditer(rf"\bexport\s+(?:const|let|var)\s+({_ID})\b\s*(?::[^=]+)?=(?!=|>)\s*", s):
        out[m.group(1)] = (s[m.end():_statement_end(s, m.end())], m.start())
    for m in re.finditer(r"\bexport\s+(?:const|let|var)\s+\{([^}]*)\}\s*=", s):
        for item in m.group(1).split(","):
            name = item.split(":")[-1].strip()
            if name:
                out[name] = (None, m.start())
    for m in re.finditer(r"\bexport\s+default\s+(?!(?:async\s+)?function\b)", s):
        out["default"] = (s[m.end():_statement_end(s, m.end())], m.start())
    for m in re.finditer(r"\bmodule\.exports\s*=\s*", s):
        out["default"] = (s[m.end():_statement_end(s, m.end())], m.start())
    for m in re.finditer(r"""\bexport\s*(?:\{([^}]*)\}|\*)\s*(from\b)?""", s):
        if m.group(1) is None:
            out["*"] = (None, m.start())
            continue
        for item in m.group(1).split(","):
            bits = item.strip().split(" as ")
            if bits[0].strip() and not bits[0].strip().startswith("type "):
                out[bits[-1].strip()] = (None if m.group(2) else _declared(s, bits[0].strip()), m.start())
    return out


def _url(raw: str) -> str:
    parts = [p for p in raw.split("/") if p and not re.fullmatch(r"\(\w[^)]*\)", p) and not p.startswith("@")]
    return "/" + "/".join(parts)


def read(path: str, text: str, repo: Repo) -> R.Module | None:
    app, pages = RE_APP.match(path), RE_PAGES.match(path)
    if not (app or pages or "use server" in text):
        return None
    s = R._js_blank(text)
    mod = R.Module()

    def add(method: str, owner: str, url: str, pos: int, fn: str, auth: list[str]) -> None:
        mod.routes.append(R.Route(method, owner, url, s.count("\n", 0, pos) + 1, fn, auth))

    exports = _exports(s)
    where = app or pages
    owner = (where.group("root").rstrip("/") or "next") if where else ""
    if app:
        url = _url(app.group("url"))
        hits = [v for v in VERBS if v in exports]
        for v in hits:
            add(v, owner, url, exports[v][1], v, _auth_of(s, exports[v][0], path, repo))
        if "*" in exports:
            add("ANY", owner, url, exports["*"][1], "", [])
    elif pages and "default" in exports:
        src, pos = exports["default"]
        add("ANY", owner, _url("api/" + re.sub(r"(?:^|/)index$", "", pages.group("url"))), pos, "", _auth_of(s, src, path, repo))

    if RE_USE_SERVER.match(s):                  # the whole file: every export is an endpoint
        for name, (src, pos) in exports.items():
            add("ACTION", path, name, pos, name, _auth_of(s, src, path, repo))
    else:
        for m in re.finditer(r"""\{\s*(['"])use server\1""", s):
            body = s[m.start() + 1:R._js_close(s, m.start())]
            names = re.findall(rf"function\s*\*?\s+({_ID})\s*[(<]|(?:const|let|var)\s+({_ID})\s*=\s*async\b"
                               rf"|(?<![\w$])({_ID})\s*=\s*\{{\s*async\b", s[max(0, m.start() - 300):m.start()])
            line = s.count("\n", 0, m.start()) + 1
            name = next((n for n in names[-1] if n), "") if names else ""
            add("ACTION", path, name or f"(inline {sum(r.method == 'ACTION' for r in mod.routes) + 1})", m.start(), name,
                [R.BODY] if guarded(body) else [])
            mod.routes[-1].line = line
    return mod if mod.routes else None
