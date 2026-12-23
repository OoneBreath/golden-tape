import json
import tempfile
import unittest
from pathlib import Path

from golden_tape import config
from golden_tape.routes import extract

OPEN, BODY = ["(none)"], ["(in function)"]


def auth(files, names=()):
    routes, failed = extract(files, names)
    assert not failed, failed
    return {r["value"]: r["auth"] for r in routes}


class Django(unittest.TestCase):
    def views(self, code, paths, more=None, names=()):
        r = auth({"shop/urls.py": f"from django.urls import path\nfrom . import views\nurlpatterns = [{paths}]\n",
                  "shop/views.py": code, **(more or {})}, names)
        return {k.split(":", 1)[1]: v for k, v in r.items()}

    def test_function_views(self):
        r = self.views("def a(r): pass\n@login_required\ndef b(r): pass\n@require_POST\n@csrf_exempt\ndef c(r): pass\n"
                       "def d(request):\n    if not request.user.is_authenticated:\n        return HttpResponseForbidden()\n"
                       "def e(request):\n    if not request.user.is_staff and request.GET:\n        raise PermissionDenied\n",
                       "path('a/', views.a), path('b/', views.b), path('c/', views.c), path('d/', views.d), "
                       "path('e/', views.e), path('f/', login_required(views.a)), path('g/', cache_page(60)(views.a))")
        self.assertEqual(r, {"/a/": OPEN, "/b/": ["@login_required"], "/c/": OPEN, "/d/": BODY, "/e/": OPEN,
                             "/f/": ["@login_required"], "/g/": OPEN})

    def test_class_views_and_mixin_order(self):
        r = self.views("class A(LoginRequiredMixin, View): pass\nclass B(View, LoginRequiredMixin): pass\nclass C(A): pass\n"
                       "@method_decorator(login_required, name='dispatch')\nclass D(View): pass\n"
                       "@method_decorator(login_required, name='get')\nclass E(View): pass\nclass F(Feed): pass\n",
                       "path('a', views.A.as_view()), path('b', views.B.as_view()), path('c', views.C.as_view()), "
                       "path('d', views.D.as_view()), path('e', views.E.as_view()), path('f', views.F())")
        self.assertEqual(r, {"/a": ["LoginRequiredMixin"], "/b": OPEN, "/c": ["LoginRequiredMixin"],
                             "/d": ["@login_required"], "/e": OPEN, "/f": OPEN})

    def test_include_prefix_admin_and_unknown_package(self):
        r = auth({"site/urls.py": "urlpatterns = [path('admin/', admin.site.urls), path('shop/', include('shop.urls')), "
                                  "path('accounts/', include('allauth.urls'))]\n",
                  "shop/urls.py": "from .views import cart\nurlpatterns = [re_path(r'^cart/(?P<pk>\\d+)/$', cart)]\n",
                  "shop/views.py": "@login_required\ndef cart(r, pk): pass\n"})
        self.assertEqual(r, {"ANY django:/admin/": ["(admin login)"], "ANY django:/accounts/*": OPEN,
                             "ANY django:/shop/cart/<pk>/": ["@login_required"]})

    def test_drf_permissions(self):
        code = ("class Own(BasePermission):\n    def has_permission(self, request, view):\n        return True\n"
                "class A(APIView):\n    permission_classes = [IsAuthenticated]\n"
                "class B(APIView):\n    permission_classes = [AllowAny]\nclass C(GenericAPIView[Any]):\n    permission_classes = (IsAdminUser, Own)\n"
                "class D(APIView):\n    permission_classes = [IsAuthenticated | AllowAny]\nclass E(APIView):\n    permission_classes = [Own]\n"
                "class F(APIView): pass\nclass G(A):\n    def get_permissions(self): return []\nclass H(G):\n    permission_classes = [IsAuthenticated]\n"
                "class I(APIView):\n    permission_classes = [IsAuthenticatedOrReadOnly]\n")
        paths = ", ".join(f"path('{c.lower()}', views.{c}.as_view())" for c in "ABCDEFGHI")
        r = self.views(code, paths)
        self.assertEqual({k for k, v in r.items() if v != OPEN}, {"/a", "/c"})

    def test_drf_default_does_not_cover_an_explicit_empty_list(self):
        r = self.views("class A(APIView): pass\nclass B(APIView):\n    permission_classes = []\n@api_view(['GET'])\ndef c(r): pass\ndef d(r): pass\n",
                       "path('a', views.A.as_view()), path('b', views.B.as_view()), path('c', views.c), path('d', views.d)",
                       {"settings.py": "REST_FRAMEWORK = {'DEFAULT_PERMISSION_CLASSES': ['rest_framework.permissions.IsAuthenticated']}\n"})
        self.assertEqual(r, {"/a": ["(default permission)"], "/b": OPEN, "/c": ["(default permission)"], "/d": OPEN})

    def test_router_and_action(self):
        r = auth({"api/urls.py": "from .views import Orders\nrouter = DefaultRouter()\nrouter.register('orders', Orders)\n"
                                 "urlpatterns = [path('api/', include(router.urls))]\n",
                  "api/views.py": "class Orders(ModelViewSet):\n    permission_classes = [IsAuthenticated]\n"
                                  "    @action(detail=True, permission_classes=[AllowAny])\n    def track(self, r, pk): pass\n"})
        self.assertEqual(r, {"ANY django:/api/orders/": ["IsAuthenticated"], "ANY django:/api/orders/<pk>/track/": OPEN})

    def test_login_middleware_does_not_cover_drf_or_public_views(self):
        r = self.views("def a(r): pass\n@login_not_required\ndef b(r): pass\nclass C(APIView): pass\n",
                       "path('a', views.a), path('b', views.b), path('c', views.C.as_view()), path('in', LoginView.as_view())",
                       {"settings.py": "MIDDLEWARE = ['django.contrib.auth.middleware.LoginRequiredMiddleware']\n"})
        self.assertEqual(r, {"/a": ["(LoginRequiredMiddleware)"], "/b": OPEN, "/c": OPEN, "/in": OPEN})


class Next(unittest.TestCase):
    def one(self, body, head=""):
        return auth({"app/api/x/route.ts": f"{head}\nexport async function POST(req: Request) {{\n{body}\n}}\n"})["POST next:/api/x"]

    def test_urls(self):
        h = "export async function GET() { return Response.json(1) }\n"
        self.assertEqual(set(auth({"src/app/(shop)/api/[id]/route.ts": h, "apps/web/app/route.js": h, "lib/route.ts": h,
                                   "pages/api/users/index.ts": "export default function handler(req, res) {}",
                                   "app/page.tsx": "export default function Page() {}"})),
                         {"GET next:/api/[id]", "GET apps/web:/", "ANY next:/api/users"})

    def test_guard_first(self):
        self.assertEqual(self.one("const session = await auth();\nif (!session?.user) return new Response(null, { status: 401 });"), BODY)
        self.assertEqual(self.one("const { userId } = await auth()\nif (!userId) {\n  throw new Error('Unauthorized')\n}"), BODY)
        self.assertEqual(self.one("await requireUser();"), BODY)
        self.assertEqual(self.one("if (req.headers.get('authorization') !== `Bearer ${process.env.CRON_SECRET}`) {\n"
                                  "  return new Response('no', { status: 401 })\n}"), BODY)

    def test_not_a_guard(self):
        for body in ("const session = await auth();\nreturn Response.json(session)",
                     "await db.user.delete({ where: { id: 1 } })\nconst s = await auth()\nif (!s) return new Response(null, { status: 401 })",
                     "const s = await auth()\nif (!s) console.log('anonymous')",
                     "const s = await auth()\nif (!s && req.url) return new Response(null, { status: 401 })",
                     "const { id } = await req.json()\nconst user = await getUser(id)\nif (!user) throw new Error('not found')",
                     "try { const s = await auth(); if (!s) throw new Error('x') } catch (e) { console.log(e) }\nawait wipe()",
                     "await assertRateLimit({ policy: 'reset' })",
                     "await requireBody(req)",
                     "// if (!session) return 401\nreturn Response.json(1)"):
            self.assertEqual(self.one(body), OPEN, body)

    def test_server_actions(self):
        r = auth({"app/actions.ts": "'use server'\nexport async function wipe() { await db.x.deleteMany() }\n"
                                    "export const save = async (f: FormData) => {\n  const s = await auth()\n  if (!s) throw new Error('Unauthorized')\n}\n"
                                    "export const pay = authActionClient.schema(z.any()).action(async () => {})\nfunction inner() {}\n",
                  "app/page.tsx": "export default async function Page() {\n  const s = await auth()\n  if (!s) redirect('/login')\n"
                                  "  async function remove() {\n    'use server'\n    await db.x.delete()\n  }\n  return 1\n}\n"})
        self.assertEqual(r, {"ACTION app/actions.ts:wipe": OPEN, "ACTION app/actions.ts:save": BODY,
                             "ACTION app/actions.ts:pay": ["authActionClient"], "ACTION app/page.tsx:remove": OPEN})

    def test_wrappers_are_followed_into_their_file(self):
        lib = ("export function withTeam(action) {\n  return async (data) => {\n    const user = await getUser()\n"
               "    if (!user) { redirect('/sign-in') }\n    return action(data)\n  }\n}\n"
               "export const withLog = (h) => async (req) => { console.log(1); return h(req) }\n")
        r = auth({"lib/wrap.ts": lib, "app/a/route.ts": "import { withTeam, withLog } from '@/lib/wrap'\n"
                                                        "export const GET = withTeam(async () => 1)\nexport const POST = withLog(async () => 1)\n"})
        self.assertEqual(r, {"GET next:/a": ["withTeam"], "POST next:/a": OPEN})

    def test_authjs_wrapper_alone_lets_everyone_in(self):
        r = auth({"app/a/route.ts": "export const GET = auth(async (req) => { return Response.json(1) })\n"
                                    "export const POST = auth(async (req) => { if (!req.auth) return new Response(null, { status: 401 }) })\n"})
        self.assertEqual(r, {"GET next:/a": OPEN, "POST next:/a": BODY})


class DeclaredNames(unittest.TestCase):
    def test_auth_names(self):
        files = {"app/a/route.ts": "export const GET = withWorkspace(async () => 1)\n",
                 "a.py": "@bp.route('/x')\n@members_only\ndef x(): pass\n",
                 "s.js": "const express = require('express')\nconst app = express()\napp.get('/y', gatekeeper, h)\n"}
        self.assertEqual(set(map(tuple, auth(files).values())), {("(none)",)})
        r = auth(files, ["withWorkspace", "members_only", "gatekeeper"])
        self.assertNotIn(OPEN, r.values())
        self.assertIn(OPEN, auth(files).values())     # nothing stays behind for the next repository

    def test_config_accepts_the_key(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / ".golden-tape").mkdir()
            (Path(d) / config.CONFIG).write_text(json.dumps({"auth_names": ["withTeam"]}))
            self.assertEqual(config.load(d)["auth_names"], ["withTeam"])


if __name__ == "__main__":
    unittest.main()
