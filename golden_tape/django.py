"""Django and Django REST framework: every address in every `urlpatterns`, and what protects its view.

Addresses are followed from the project's urls.py through `include()` and DRF routers. An `include` of a
package that is not in the repository becomes one open entry (`/accounts/*`).
"""
from __future__ import annotations

import ast
import re

from . import routes as R

ADMIN, MIDDLEWARE, DEFAULT = "(admin login)", "(LoginRequiredMiddleware)", "(default permission)"
PATHS = {"path", "re_path", "url"}
DECORATORS = {"login_required", "permission_required", "user_passes_test", "staff_member_required",
              "superuser_required", "active_login_required"}
MIXINS = {"LoginRequiredMixin", "PermissionRequiredMixin", "UserPassesTestMixin", "StaffuserRequiredMixin",
          "SuperuserRequiredMixin", "GroupRequiredMixin", "MultiplePermissionsRequiredMixin"}
# DRF permissions that turn anonymous callers away for every method (not …OrReadOnly)
PERMISSIONS = {"IsAuthenticated", "IsAdminUser", "DjangoModelPermissions", "DjangoObjectPermissions", "HasAPIKey",
               "TokenHasScope", "TokenHasReadWriteScope"}
RE_DRF = re.compile(r"(?:APIView|ViewSet|ViewSetMixin)$|^(?:List|Create|Retrieve|Update|Destroy)\w*APIView$")


class Project:
    def __init__(self, trees: dict[str, ast.Module], mods: dict[str, R.Module], files: R.Files):
        self.trees, self.mods, self.files = trees, mods, files
        self.defs: dict[str, dict[str, ast.AST]] = {}
        self.stars: dict[str, list[str]] = {}
        self.registers = {}
        for path, tree in trees.items():
            d: dict[str, ast.AST] = {}
            nodes = list(ast.walk(tree))
            self.registers[path] = self._registers(nodes)
            for n in nodes:
                if isinstance(n, ast.ImportFrom) and any(a.name == "*" for a in n.names):
                    target = R._py_target(path, n.level, n.module or "", files)
                    if target:
                        self.stars.setdefault(path, []).append(target)
            for n in _top(tree.body):
                if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    d[n.name] = n
                elif isinstance(n, ast.Assign) and len(n.targets) == 1 and isinstance(n.targets[0], ast.Name):
                    d[n.targets[0].id] = n.value
            self.defs[path] = d
        self.used: set[tuple[str, str]] = set()
        self.included: set[str] = set()
        self._settings()

    # --- names -----------------------------------------------------------------------------
    def find(self, path: str, name: str, depth: int = 0) -> tuple[str, ast.AST] | None:
        """Where a (dotted) name used in `path` is defined, through imports."""
        if depth > 6 or path not in self.defs:
            return None
        head, _, rest = name.partition(".")
        if not rest and head in self.defs[path]:
            return path, self.defs[path][head]
        imports = self.mods[path].imports if path in self.mods else {}
        if head in imports:
            target, there = imports[head]
            if rest:
                return self.find(target, f"{there}.{rest}" if there else rest, depth + 1)
            return self.find(target, there, depth + 1) if there else None
        dotted = name.rpartition(".")
        if rest and name.split(".")[0] in {k.split(".")[0] for k in imports} and dotted[0] in imports:
            return self.find(imports[dotted[0]][0], dotted[2], depth + 1)     # import shop.views
        for star in self.stars.get(path, []) if not rest else []:
            hit = self.find(star, name, depth + 1)
            if hit:
                return hit
        return None

    # --- settings --------------------------------------------------------------------------
    def _settings(self) -> None:
        drf, login = [], []
        for path, d in self.defs.items():
            conf = d.get("REST_FRAMEWORK")
            if isinstance(conf, ast.Dict):
                for k, v in zip(conf.keys, conf.values):
                    if R._str(k) == "DEFAULT_PERMISSION_CLASSES":
                        drf.append(self.permissions(path, v))
            mw = d.get("MIDDLEWARE")
            if isinstance(mw, (ast.List, ast.Tuple)):
                login.append(any((R._str(e) or "").endswith(".LoginRequiredMiddleware") for e in mw.elts))
        # several settings files: only what all of them agree on
        self.drf_default = bool(drf) and all(drf)
        self.login_middleware = bool(login) and all(login)

    # --- DRF permissions -------------------------------------------------------------------
    def permissions(self, path: str, node: ast.AST | None) -> list[str]:
        """Names that keep anonymous callers out; [] when none does. All classes in the list must pass."""
        if isinstance(node, (ast.List, ast.Tuple)):
            return [x for e in node.elts for x in self.permissions(path, e)]
        if isinstance(node, ast.BinOp):
            left, right = self.permissions(path, node.left), self.permissions(path, node.right)
            if isinstance(node.op, ast.BitAnd):
                return left or right
            return left + right if isinstance(node.op, ast.BitOr) and left and right else []
        name = R._str(node) or (R._name(node.func) if isinstance(node, ast.Call) else R._name(node))
        tail = name.rpartition(".")[2]
        if tail in PERMISSIONS or tail in R.DECLARED:
            return [tail]
        hit = self.find(path, name) if name and R._str(node) is None else None
        if hit is None and R._str(node):
            module, _, cls = name.rpartition(".")
            target = R._py_target("", 0, module, self.files)
            hit = self.find(target, cls) if target else None
        if hit and isinstance(hit[1], ast.ClassDef):
            own = next((f for f in hit[1].body if isinstance(f, ast.FunctionDef) and f.name == "has_permission"), None)
            if own is None:
                return [tail] if any(self.permissions(hit[0], b) for b in hit[1].bases) else []
            return [tail] if _requires_user(own) else []
        if hit and isinstance(hit[1], (ast.List, ast.Tuple, ast.BinOp)):
            return self.permissions(*hit)
        return []

    # --- views -----------------------------------------------------------------------------
    def _decorated(self, node: ast.AST) -> tuple[list[str], bool]:
        auth, public = [], False
        for d in getattr(node, "decorator_list", []):
            call = d.func if isinstance(d, ast.Call) else d
            name = R._name(call).rpartition(".")[2]
            if name == "method_decorator" and isinstance(d, ast.Call) and d.args:
                if R._str(R._kw(d, "name")) == "dispatch":
                    items = d.args[0].elts if isinstance(d.args[0], (ast.List, ast.Tuple)) else [d.args[0]]
                    auth += [f"@{n}" for n in map(_decorator_name, items) if _is_login(n)]
                    public |= "login_not_required" in map(_decorator_name, items)
            elif name == "login_not_required":
                public = True
            elif _is_login(name):
                auth.append(f"@{name}")
        return auth, public

    def class_info(self, path: str, node: ast.ClassDef, depth: int = 0) -> tuple[list[str] | None, bool, bool]:
        """(auth or None when the class says nothing, is it a DRF view, marked public)."""
        auth, public = self._decorated(node)
        drf, decided = False, None
        for st in node.body:
            names = [t.id for t in st.targets if isinstance(t, ast.Name)] if isinstance(st, ast.Assign) else \
                [st.target.id] if isinstance(st, ast.AnnAssign) and isinstance(st.target, ast.Name) else []
            if "permission_classes" in names:
                decided = self.permissions(path, st.value)
            if isinstance(st, ast.FunctionDef):
                if st.name in ("get_permissions", "check_permissions"):
                    decided = []           # decided while it runs
                    break
                if st.name == "dispatch":
                    got, _ = self._decorated_method(st)
                    auth += got or ([R.BODY] if _view_guard(st) else [])
        view_seen = False
        for b in node.bases:
            name = _base(b)
            tail = name.rpartition(".")[2]
            hit = self.find(path, name) if depth < 8 else None
            if hit and isinstance(hit[1], ast.ClassDef) and hit[1] is not node:
                a, d, p = self.class_info(hit[0], hit[1], depth + 1)
                drf |= d
                public |= p
                if d and decided is None:
                    decided = a
                elif a and not d and not view_seen:
                    auth += a
                view_seen |= tail.endswith("View")
            else:
                drf |= bool(RE_DRF.search(tail))
                if (tail in MIXINS or tail in R.DECLARED) and not view_seen:     # after the view class it never runs
                    auth.append(tail)
                view_seen |= tail.endswith("View")
        if drf:
            if decided and self._dynamic(path, node):
                decided = []
            return (auth or decided) if (auth or decided is not None) else None, True, public
        return auth or None, False, public

    def _dynamic(self, path: str, node: ast.ClassDef, depth: int = 0) -> bool:
        """get_permissions() anywhere in the family: permission_classes may not be what decides."""
        if any(isinstance(s, ast.FunctionDef) and s.name in ("get_permissions", "check_permissions") for s in node.body):
            return True
        hits = [self.find(path, _base(b)) for b in node.bases] if depth < 8 else []
        return any(h and isinstance(h[1], ast.ClassDef) and h[1] is not node and self._dynamic(*h, depth + 1) for h in hits)

    def _decorated_method(self, fn: ast.FunctionDef) -> tuple[list[str], bool]:
        out = []
        for d in fn.decorator_list:
            if isinstance(d, ast.Call) and R._name(d.func).rpartition(".")[2] == "method_decorator" and d.args:
                n = _decorator_name(d.args[0])
                if _is_login(n):
                    out.append(f"@{n}")
        return out, False

    def view(self, path: str, node: ast.AST) -> tuple[list[str], str]:
        """(auth, name) of the view expression in path(…)."""
        outer: list[str] = []
        while isinstance(node, ast.Call) and not (isinstance(node.func, ast.Attribute) and node.func.attr == "as_view"):
            name = _decorator_name(node.func)          # login_required(view), cache_page(60)(view)
            if _is_login(name):
                outer.append(f"@{name}")
            if not node.args:
                break
            node = node.args[0]
        if isinstance(node, ast.Call) and not isinstance(node.func, ast.Attribute):
            return outer or self._final(None, False, False), R._name(node.func)    # LatestFeed()
        if isinstance(node, ast.Call):                 # X.as_view(…)
            name = R._name(node.func.value)
            hit = self.find(path, name)
            kw = R._kw(node, "permission_classes")
            if hit and isinstance(hit[1], ast.ClassDef):
                auth, drf, public = self.class_info(*hit)
                if kw is not None:
                    auth = self.permissions(path, kw)
                return outer or self._final(auth, drf, public), name
            return outer or self._final(None, bool(RE_DRF.search(name)), name.endswith("LoginView")), name
        name = R._name(node)
        hit = self.find(path, name)
        if not hit or not isinstance(hit[1], (ast.FunctionDef, ast.AsyncFunctionDef)):
            if hit and isinstance(hit[1], ast.Call) and hit[1] is not node:   # view = login_required(X.as_view())
                auth, _ = self.view(hit[0], hit[1])
                return outer or auth, name
            return outer or self._final(None, False, False), name
        where, fn = hit
        auth, public = self._decorated(fn)
        decs = {R._name(d.func if isinstance(d, ast.Call) else d).rpartition(".")[2]: d for d in fn.decorator_list}
        drf = "api_view" in decs
        if drf and not auth:
            pc = decs.get("permission_classes")
            got = self.permissions(where, pc.args[0]) if isinstance(pc, ast.Call) and pc.args else None
            return outer or self._final(got, True, public) or ([R.BODY] if _view_guard(fn) else []), name
        if not auth and _view_guard(fn):
            auth = [R.BODY]
        return outer or self._final(auth or None, drf, public), name

    def _final(self, auth: list[str] | None, drf: bool, public: bool) -> list[str]:
        if auth is not None:
            return auth
        if drf:                                        # DRF views opt out of LoginRequiredMiddleware
            return [DEFAULT] if self.drf_default else []
        return [MIDDLEWARE] if self.login_middleware and not public else []

    # --- DRF routers -----------------------------------------------------------------------
    @staticmethod
    def _registers(nodes: list[ast.AST]) -> dict[str, list[ast.Call]]:
        out: dict[str, list[ast.Call]] = {}
        for n in nodes:
            if isinstance(n, ast.Assign) and isinstance(n.value, ast.Call):
                kind = R._name(n.value.func).rpartition(".")[2]
                if kind.endswith("Router") and kind != "APIRouter":
                    for t in n.targets:
                        out.setdefault(R._name(t), [])
        for n in nodes if out else ():
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "register" \
                    and len(n.args) + len(n.keywords) >= 2:
                var = R._name(n.func.value)
                if var in out:
                    out[var].append(n)
        return out

    def router(self, path: str, expr: str) -> tuple[str, str] | None:
        if expr in self.registers.get(path, {}):
            return path, expr
        imports = self.mods[path].imports if path in self.mods else {}
        head, _, rest = expr.partition(".")
        if head in imports:
            target, name = imports[head]
            want = name if name and not rest else rest
            return self.router(target, want) if want and target != path else None
        return None

    def emit_router(self, where: tuple[str, str], prefix: str, add) -> None:
        path, var = where
        self.used.add(where)
        for call in self.registers[path][var]:
            raw = R._str(call.args[0] if call.args else R._kw(call, "prefix"))
            node = call.args[1] if len(call.args) > 1 else R._kw(call, "viewset")
            if node is None:
                continue
            base = f"{prefix}{_regex(raw or '')}/" if raw != "" else prefix
            name = R._name(node)
            hit = self.find(path, name)
            if not (hit and isinstance(hit[1], ast.ClassDef)):
                add(base, path, call.lineno, name, self._final(None, True, False))
                continue
            auth, _, public = self.class_info(*hit)
            add(base, path, call.lineno, name, self._final(auth, True, public))
            for fn in hit[1].body:                     # @action(permission_classes=[AllowAny])
                for d in getattr(fn, "decorator_list", []) if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)) else []:
                    if isinstance(d, ast.Call) and R._name(d.func).rpartition(".")[2] == "action":
                        kw = R._kw(d, "permission_classes")
                        got = self.permissions(hit[0], kw) if kw is not None else auth
                        detail = isinstance(R._kw(d, "detail"), ast.Constant) and R._kw(d, "detail").value is True
                        sub = R._str(R._kw(d, "url_path")) or fn.name
                        add(f"{base}{'<pk>/' if detail else ''}{sub}/", hit[0], fn.lineno, f"{name}.{fn.name}",
                            self._final(got, True, public))

    # --- urlpatterns -----------------------------------------------------------------------
    def patterns(self, path: str, node: ast.AST | None, prefix: str, add, seen: frozenset) -> None:
        if isinstance(node, (ast.List, ast.Tuple)):
            for e in node.elts:
                self.patterns(path, e.value if isinstance(e, ast.Starred) else e, prefix, add, seen)
        elif isinstance(node, ast.BinOp):
            self.patterns(path, node.left, prefix, add, seen)
            self.patterns(path, node.right, prefix, add, seen)
        elif isinstance(node, ast.IfExp):
            self.patterns(path, node.body, prefix, add, seen)
            self.patterns(path, node.orelse, prefix, add, seen)
        elif isinstance(node, (ast.ListComp, ast.GeneratorExp)):
            add(prefix + "(built in a loop)", path, node.lineno, "", [])
        elif isinstance(node, (ast.Name, ast.Attribute)):
            name = R._name(node)
            if name.endswith(".urls"):
                router = self.router(path, name[:-5])
                if router:
                    self.emit_router(router, prefix, add)
                    return
            hit = self.find(path, name)
            if hit and isinstance(hit[1], (ast.List, ast.Tuple, ast.BinOp)) and id(hit[1]) not in seen:
                self.patterns(hit[0], hit[1], prefix, add, seen | {id(hit[1])})
        elif isinstance(node, ast.Call):
            name = R._name(node.func).rpartition(".")[2]
            if name in PATHS and node.args:
                raw = R._str(node.args[0])
                if raw is None and isinstance(node.args[0], ast.Call) and node.args[0].args:   # _("about/")
                    raw = R._str(node.args[0].args[0])
                if raw is None:
                    raw = "(computed)"
                part = raw if name == "path" else _regex(raw)
                target = node.args[1] if len(node.args) > 1 else R._kw(node, "view")
                if target is not None:
                    self.target(path, target, prefix + part, node.lineno, add, seen)
            elif name in ("i18n_patterns", "format_suffix_patterns", "decorator_include"):
                for a in node.args:
                    self.patterns(path, a, prefix, add, seen)

    def target(self, path: str, node: ast.AST, url: str, line: int, add, seen: frozenset) -> None:
        text = R._name(node)
        if re.search(r"(?:^|\.)\w*(?:site|admin)\w*\.urls$", text) and not self.router(path, text[:-5]):
            add(url, path, line, text, [ADMIN])
        elif isinstance(node, ast.Call) and R._name(node.func).rpartition(".")[2] == "include" and node.args:
            arg = node.args[0]
            if isinstance(arg, ast.Tuple) and arg.elts:
                arg = arg.elts[0]
            module = R._str(arg)
            target = R._py_target("", 0, module, self.files) if module else None
            if module is None and isinstance(arg, (ast.Name, ast.Attribute)) and path in self.mods:
                hit = self.mods[path].imports.get(R._name(arg))     # include(shop.urls)
                target = hit[0] if hit and hit[1] is None else None
            if target:
                self.included.add(target)
                if target not in seen:
                    self.module(target, url, add, seen | {target})
            elif module:
                add(url + "*", path, line, f"include({module})", [])
            else:
                count = add.count
                self.patterns(path, arg, url, add, seen)
                if add.count == count:
                    add(url + "*", path, line, text, [])
        elif text.endswith(".urls") and self.router(path, text[:-5]):
            self.emit_router(self.router(path, text[:-5]), url, add)
        else:
            auth, name = self.view(path, node)
            add(url, path, line, name, auth)

    def module(self, path: str, prefix: str, add, seen: frozenset) -> None:
        for n in _top(self.trees[path].body):
            if isinstance(n, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
                targets = n.targets if isinstance(n, ast.Assign) else [n.target]
                if any(R._name(t) == "urlpatterns" for t in targets) and n.value is not None:
                    self.patterns(path, n.value, prefix, add, seen)
            elif isinstance(n, ast.Expr) and isinstance(n.value, ast.Call) \
                    and R._name(n.value.func) in ("urlpatterns.append", "urlpatterns.extend"):
                for a in n.value.args:
                    self.patterns(path, a, prefix, add, seen)


def _top(body: list) -> list:
    """Module-level statements, also those under `if`/`try`."""
    out = []
    for n in body:
        out.append(n)
        for part in ("body", "orelse", "finalbody") if isinstance(n, (ast.If, ast.Try, ast.With)) else ():
            out += _top(getattr(n, part, []))
        for h in getattr(n, "handlers", []) if isinstance(n, ast.Try) else []:
            out += _top(h.body)
    return out


def _base(node: ast.AST) -> str:
    """`GenericAPIView` also when written `GenericAPIView[User]`."""
    return R._name(node.value if isinstance(node, ast.Subscript) else node)


def _decorator_name(node: ast.AST) -> str:
    return R._name(node.func if isinstance(node, ast.Call) else node).rpartition(".")[2]


def _is_login(name: str) -> bool:
    return name in DECORATORS or (R.is_auth(name) and name != "login_not_required")


def _regex(p: str) -> str:
    return re.sub(r"\(\?P<(\w+)>(?:[^()]|\([^()]*\))*\)", r"<\1>", p.lstrip("^").removesuffix("$").removesuffix(r"\Z"))


def _requires_user(fn: ast.FunctionDef) -> bool:
    """has_permission that can only return something based on the signed-in user:
    a single `return <… and> request.user.is_authenticated / is_staff / is_superuser <and …>`."""
    body = [s for s in fn.body if not (isinstance(s, ast.Expr) and R._str(s.value) is not None)]
    if len(body) != 1 or not isinstance(body[0], ast.Return):
        return False
    v = body[0].value
    if isinstance(v, ast.Call) and R._name(v.func) == "bool" and v.args:
        v = v.args[0]
    parts = v.values if isinstance(v, ast.BoolOp) and isinstance(v.op, ast.And) else [v]
    return any(re.fullmatch(r"(?:self\.)?request\.user\.(?:is_authenticated|is_staff|is_superuser)", R._name(p)) for p in parts)


def _view_guard(fn: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    """First statement: `if not request.user.is_authenticated:` (or is_staff …) that turns the caller away."""
    if R._body_guard(fn):
        return True
    body = fn.body[1:] if fn.body and isinstance(fn.body[0], ast.Expr) and R._str(fn.body[0].value) is not None else fn.body
    if not body or not isinstance(body[0], ast.If):
        return False
    test, last = body[0].test, body[0].body[-1]
    tests = test.values if isinstance(test, ast.BoolOp) and isinstance(test.op, ast.Or) else [test]
    if not any(re.fullmatch(r"not (?:self\.)?request\.user\.(?:is_authenticated|is_staff|is_superuser)", R._name(t)) for t in tests):
        return False
    text = R._name(last)
    if isinstance(last, ast.Raise):
        return "PermissionDenied" in text or "NotAuthenticated" in text or "Http404" in text
    return isinstance(last, ast.Return) and bool(
        re.search(r"HttpResponseForbidden|\b40[13]\b|redirect_to_login|handle_no_permission", text)
        or re.search(r"(?i)redirect.*log_?in", text))


class _Add:
    def __init__(self) -> None:
        self.count = 0
        self.out: dict[str, R.Module] = {}

    def __call__(self, url: str, path: str, line: int, fn: str, auth: list[str]) -> None:
        self.count += 1
        url = "/" + re.sub(r"/{2,}", "/", url).lstrip("/")
        self.out.setdefault(path, R.Module()).routes.append(R.Route("ANY", "django", url, line, fn, sorted(set(auth))))


def read(trees: dict[str, ast.Module], mods: dict[str, R.Module], files: R.Files) -> dict[str, R.Module]:
    def is_urls(tree: ast.Module) -> bool:
        return any(isinstance(n, (ast.Assign, ast.AnnAssign, ast.AugAssign)) and "urlpatterns" in
                   [R._name(t) for t in (n.targets if isinstance(n, ast.Assign) else [n.target])] for n in _top(tree.body))
    urls = [p for p, t in trees.items() if is_urls(t)]
    if not urls:
        return {}
    project = Project(trees, mods, files)
    # find out which urls files are included by others; the rest are where addresses start
    for p in urls:
        project.module(p, "", _Add(), frozenset({p}))
    roots = [p for p in urls if p not in project.included] or urls
    add = _Add()
    project.used.clear()
    for p in roots:
        project.module(p, "", add, frozenset({p}))
    for path, routers in project.registers.items():     # registered, but never seen in an include
        for var, calls in routers.items():
            if calls and (path, var) not in project.used:
                project.emit_router((path, var), "", add)
    return add.out
