import unittest

from golden_tape.routes import extract, is_auth


def auth(files):
    routes, failed = extract(files)
    assert not failed, failed
    return {r["value"]: r["auth"] for r in routes}


OPEN = ["(none)"]


class Names(unittest.TestCase):
    def test_auth_names(self):
        for n in ("login_required", "auth.login_required", "auth.required", "requireAuth", "require_role",
                  "get_current_user", "get_current_active_user", "verify_token", "get_token_header",
                  "oauth2_scheme", "passport.authenticate", "authController.protect", "isAuthenticated",
                  "isLoggedIn", "ensureLoggedIn", "verifyJWT", "authorize", "requires_auth", "check_api_key",
                  "admin_required", "authenticateToken", "permission_required"):
            self.assertTrue(is_auth(n), n)

    def test_look_alikes(self):
        for n in ("get_session", "get_db", "get_author", "authors", "loginLimiter", "auth_ns.doc", "auth_ns.expect",
                  "get_current_user_optional", "optionalAuth", "require_json", "require_POST", "csrf_protect",
                  "authController.validateInput", "get_auth_service", "OAuth2PasswordRequestForm", "cors", "cached",
                  "unauthenticated_only", "express.json", "session", "helmet"):
            self.assertFalse(is_auth(n), n)


class Flask(unittest.TestCase):
    def test_blueprint_called_auth_is_not_protection(self):
        r = auth({"a.py": "@auth_bp.route('/login', methods=['GET', 'POST'])\ndef login(): pass\n"
                          "@auth_bp.route('/out')\n@login_required\ndef out(): pass\n"})
        self.assertEqual(r, {"GET auth_bp:/login": OPEN, "POST auth_bp:/login": OPEN,
                             "GET auth_bp:/out": ["@login_required"]})

    def test_decorator_above_the_route_does_not_protect(self):
        r = auth({"a.py": "@login_required\n@bp.route('/x')\ndef x(): pass\n"})
        self.assertEqual(r, {"GET bp:/x": OPEN})

    def test_two_routes_on_one_function_and_multiline(self):
        r = auth({"a.py": "@bp.route('/a')\n@bp.route(\n    '/b',\n    methods=['POST'],\n)\n@login_required\ndef x(): pass\n"})
        self.assertEqual(r, {"GET bp:/a": ["@login_required"], "POST bp:/b": ["@login_required"]})

    def test_same_key_twice_is_as_weak_as_the_weakest(self):
        a = "@bp.route('/x')\n@login_required\ndef x(): pass\n"
        b = "@bp.route('/x')\ndef x(): pass\n"
        self.assertEqual(auth({"a.py": a + b}), {"GET bp:/x": OPEN})
        self.assertEqual(auth({"a.py": b + a}), {"GET bp:/x": OPEN})
        # in two files it is two blueprints: see test_same_name.py
        self.assertEqual(auth({"a.py": a, "b.py": b}), {"GET a.py:/x": ["@login_required"], "GET b.py:/x": OPEN})

    def test_mock_patch_is_not_a_route(self):
        self.assertEqual(auth({"t.py": "@mock.patch('a.b')\ndef t(m): pass\n"}), {})


class FastAPI(unittest.TestCase):
    def test_parameter_and_decorator_dependencies(self):
        r = auth({"main.py": """
app = FastAPI()
Admin = Annotated[User, Depends(get_current_admin)]
@app.get("/open")
def a(db: Session = Depends(get_session)): ...
@app.get("/param")
async def b(user: User = Depends(get_current_user)): ...
@app.get("/annotated")
def c(user: Annotated[User, Depends(get_current_user)]): ...
@app.get("/alias")
def d(user: Admin): ...
@app.delete(
    "/deco",
    dependencies=[Depends(require_role("admin"))],
)
def e(): ...
@app.get("/security")
def f(u=Security(whoever, scopes=["x"])): ...
@app.post("/token")
def g(form: Annotated[OAuth2PasswordRequestForm, Depends()]): ...
@app.get("/maybe")
def h(u=Depends(get_current_user_optional)): ...
@app.get("/raise")
def i(key: str):
    if not valid(key):
        raise HTTPException(status_code=401)
@app.websocket("/ws")
async def j(ws: WebSocket): ...
"""})
        self.assertEqual({k.split(":", 1)[1]: v[0] for k, v in r.items()}, {
            "/open": "(none)", "/param": "Depends(get_current_user)", "/annotated": "Depends(get_current_user)",
            "/alias": "Depends(get_current_admin)", "/deco": "Depends(require_role)",
            "/security": "Security(whoever)", "/token": "(none)", "/maybe": "(none)",
            "/raise": "(in function)", "/ws": "(none)"})

    def test_alias_from_another_file(self):
        r = auth({"app/deps.py": "CurrentUser = Annotated[User, Depends(get_current_user)]\nDb = Annotated[S, Depends(get_db)]\n",
                  "app/api/items.py": "from app.deps import CurrentUser, Db\nrouter = APIRouter(prefix='/items')\n"
                                      "@router.get('/')\ndef a(db: Db, u: CurrentUser): ...\n@router.post('')\ndef b(db: Db): ...\n"})
        self.assertEqual(r, {"GET app/api/items.py:/items/": ["Depends(get_current_user)"],
                             "POST app/api/items.py:/items": OPEN})

    R = "from fastapi import APIRouter\nrouter = APIRouter()\n@router.get('/x')\ndef x(): ...\n"

    def test_routers_in_two_files_do_not_hide_each_other(self):
        r = auth({"r/a.py": self.R.replace("def x()", "def x(u=Depends(get_current_user))"), "r/b.py": self.R})
        self.assertEqual(r["GET r/b.py:/x"], OPEN)
        self.assertNotEqual(r["GET r/a.py:/x"], OPEN)

    def test_protected_where_mounted(self):
        main = "from .routers import admin, users\nfrom .routers.open import router as open_router\napp = FastAPI()\n" \
               "app.include_router(admin.router, dependencies=[Depends(get_token_header)])\n" \
               "app.include_router(users.router)\napp.include_router(open_router)\n"
        r = auth({"app/main.py": main, "app/routers/__init__.py": "", "app/routers/admin.py": self.R,
                  "app/routers/users.py": self.R.replace("APIRouter()", "APIRouter(dependencies=[Depends(auth)])"),
                  "app/routers/open.py": self.R})
        self.assertEqual(r, {"GET app/routers/admin.py:/x": ["(router)"], "GET app/routers/users.py:/x": ["(router)"],
                             "GET app/routers/open.py:/x": OPEN})

    def test_nested_mount_and_second_open_mount(self):
        api = "from app.items import router as items\napi = APIRouter()\napi.include_router(items)\n"
        main = "from app.api import api\napp = FastAPI()\napp.include_router(api, dependencies=[Depends(verify_token)])\n"
        files = {"app/main.py": main, "app/api.py": api, "app/items.py": self.R}
        self.assertEqual(auth(files)["GET app/items.py:/x"], ["(router)"])
        files["app/main.py"] += "from app.items import router as r2\napp.include_router(r2, prefix='/public')\n"
        self.assertEqual(auth(files)["GET app/items.py:/x"], OPEN)

    def test_checks_that_never_reject(self):
        r = auth({"m.py": "app = FastAPI()\nbearer = HTTPBearer(auto_error=False)\nB = Annotated[str, Depends(bearer)]\n"
                  "@app.get('/a')\ndef a(u=Depends(get_current_user(required=False))): ...\n"
                  "@app.get('/b')\ndef b(t=Depends(bearer)): ...\n@app.get('/c')\ndef c(t: B): ...\n"
                  "@app.get('/d')\ndef d(u=Depends(get_current_user(required=True))): ...\n"})
        self.assertEqual([v[0] for v in r.values()], ["(none)"] * 3 + ["Depends(get_current_user)"])

    def test_python_314_except_syntax(self):
        r = auth({"m.py": "try:\n    import x\nexcept A, b.C:\n    pass\n@bp.route('/x')\n@login_required\ndef x(): ...\n"})
        self.assertEqual(r, {"GET bp:/x": ["@login_required"]})

    def test_unparsable_file_is_reported(self):
        self.assertEqual(extract({"old.py": "print 'x'\n"}), ([], ["old.py"]))


class Express(unittest.TestCase):
    H = "const express = require('express');\n"

    def short(self, src, path="a.js"):
        return {k.replace(path + ":", ""): v[0] for k, v in auth({path: self.H + src}).items()}

    def test_middleware_forms(self):
        r = self.short("""const app = express();
app.get('/open', (req, res) => res.send('a, b)'));
app.get('/mw', requireAuth, (req, res) => {});
app.post('/list', [validate(body), authenticateToken], ctrl.create);
app.put('/passport', passport.authenticate('jwt', { session: false }), update);
app.delete('/limited', loginLimiter, async (req, res) => { requireAuth(); });
app.get('env');
axios.get('/not-a-route', x);
app.patch('/body', async (req, res) => { if (!req.user) { return res.status(401).end(); } ok(); });
app.patch('/late', (req, res) => { leak(); if (!req.user) return res.status(401).end(); });
app.get('/partial', (req, res) => { if (!req.user && !isPublic) return res.sendStatus(401); });
""")
        self.assertEqual(r, {"GET /open": "(none)", "GET /mw": "requireAuth", "POST /list": "authenticateToken",
                             "PUT /passport": "passport.authenticate", "DELETE /limited": "(none)",
                             "PATCH /body": "(in function)", "PATCH /late": "(none)", "GET /partial": "(none)"})

    def test_check_that_never_rejects(self):
        self.assertEqual(self.short("const app = express();\napp.get('/x', jwt({ secret, credentialsRequired: false }), h);\n"),
                         {"GET /x": "(none)"})

    def test_use_protects_only_what_follows_and_only_its_path(self):
        r = self.short("""const app = express();
app.get('/before', h);
app.use('/admin', requireAuth);
app.get('/admin/x', h);
app.get('/administrator', h);
app.use(express.json());
app.use(requireAuth);
app.get('/after', h);
""")
        self.assertEqual(r, {"GET /before": "(none)", "GET /admin/x": "(router)", "GET /administrator": "(none)",
                             "GET /after": "(router)"})

    def test_route_chain(self):
        r = self.short("""const router = express.Router();
router.route('/a').get(list).post(requireAuth, create);
router.route('/b')
  .all(requireAuth)
  .get(one)
  .delete(del);
""")
        self.assertEqual(r, {"GET /a": "(none)", "POST /a": "requireAuth", "GET /b": "requireAuth",
                             "DELETE /b": "requireAuth"})

    def test_comments_strings_and_regex_do_not_count(self):
        r = self.short("""const app = express();
// app.use(requireAuth);
/* app.use(requireAuth); */
const s = "app.use(requireAuth)"; const re = /['"(]/g;
const t = `app.get('/fake', h) ${fn(")")}`;
app.get('/x', /* requireAuth, */ h);
""")
        self.assertEqual(r, {"GET /x": "(none)"})

    CJS = H + "const router = express.Router();\nrouter.get('/x', h);\nmodule.exports = router;\n"

    def test_protected_where_mounted_commonjs(self):
        r = auth({"src/app.js": self.H + "const app = express();\nconst admin = require('./routes/admin');\n"
                  "app.use('/open', require('./routes/open'));\napp.use('/admin', requireAuth, admin);\n"
                  "app.use(requireAuth);\napp.use('/late', require('./routes/late'));\n",
                  "src/routes/admin.js": self.CJS, "src/routes/open.js": self.CJS, "src/routes/late/index.js": self.CJS})
        self.assertEqual(r, {"GET src/routes/admin.js:/x": ["(router)"], "GET src/routes/open.js:/x": OPEN,
                             "GET src/routes/late/index.js:/x": ["(router)"]})

    def test_typescript_modules(self):
        r = auth({"src/app.ts": "import express from 'express';\nimport users, { type X } from './users.js';\n"
                                "import { adminRouter } from './admin';\nconst app: Express = express();\n"
                                "app.use('/u', users);\napp.use('/a', requireAuth, adminRouter);\n",
                  "src/users.ts": "import { Router } from 'express';\nconst router = Router();\n"
                                  "router.get<Params, Body>('/x', h);\nexport default router;\n",
                  "src/admin.ts": "import { Router } from 'express';\nexport const adminRouter: Router = Router();\n"
                                  "adminRouter.get('/x', h);\n"})
        self.assertEqual(r, {"GET src/users.ts:/x": OPEN, "GET src/admin.ts:/x": ["(router)"]})

    def test_files_without_express_are_ignored(self):
        self.assertEqual(auth({"a.js": "app.get('/x', h)\n"}), {})


if __name__ == "__main__":
    unittest.main()
