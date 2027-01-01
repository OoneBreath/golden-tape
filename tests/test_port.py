import unittest

from golden_tape import intents, port
from tests.test_cli import run
from tests.test_check_live import _repo

OLD = {
    "app/__init__.py": "app.register_blueprint(shop_bp, url_prefix='/shop')\n",
    "app/shop.py": '''import os, requests
from flask import Blueprint
shop_bp = Blueprint("shop", __name__)
KEY = os.environ["PAY_KEY"]
LOG = os.environ["LOG_LEVEL"]

@shop_bp.route("/orders/<int:order_id>")
def one(order_id):
    return requests.get("https://api.pay-service.io/v1").json()

@shop_bp.route("/orders/export")
@login_required
def export():
    pass

@shop_bp.route("/refund", methods=["POST"])
@login_required
def refund():
    pass

@shop_bp.route("/health")
def health():
    return "ok"
''',
    "tests/test_shop.py": "U = 'https://only.in-tests.io/x'\n",
}
NEW = {
    "package.blood": 'Package { name: "shop", caps: [.Net, .Env] }',
    "src/shop.blood": '''@derive(http.Api)
pub service Shop {
    @http.get(path: "/shop/orders/{id}")
    fn one(id: u64) -> str
    @http.get(path: "/shop/orders/export")
    fn export() -> str
    @http.get(path: "/shop/debug")
    fn debug() -> str
}
fn run() needs { std.sys.Env } {
    let key = std.sys.Env.var("PAY_KEY") ?? ""
    get("https://api.pay-service.io/v1")
    get("https://stats.tracker-co.io/hit")
}
fn route(path: str) { if path == "/shop/health" { ok() } }
''',
}


def find(old, new):
    found, summary = port.compare(str(_repo(old)), str(_repo(new)))
    return {(f.level, f.category, f.value) for f in found if f.problem}, summary


class Port(unittest.TestCase):
    def test_flask_to_blood(self):
        found, summary = find(OLD, NEW)
        self.assertEqual(found, {
            ("lost", "routes", "POST /shop/refund"),
            ("lost", "env_names", "LOG_LEVEL"),
            ("look", "routes", "GET /shop/health"),          # answered by hand, not by @http
            ("look", "login", "GET /shop/orders/export"),    # no login that we could be sure of
            ("new", "routes", "GET /shop/debug"),
            ("new", "hosts", "stats.tracker-co.io"),
        })
        self.assertEqual(summary[0], "routes 2 of 4")

    def test_same_program_has_nothing_to_settle(self):
        self.assertEqual(find(OLD, OLD)[0], set())

    def test_lost_login_in_a_language_we_can_read(self):
        new = dict(OLD, **{"app/shop.py": OLD["app/shop.py"].replace("@login_required\ndef refund", "def refund")})
        self.assertEqual(find(OLD, new)[0], {("lost", "login", "POST /shop/refund")})

    def test_another_method_is_not_the_same_address(self):
        new = dict(OLD, **{"app/shop.py": OLD["app/shop.py"].replace('methods=["POST"]', 'methods=["PUT"]')})
        self.assertEqual(find(OLD, new)[0], {("lost", "routes", "POST /shop/refund")})

    def test_two_candidates_are_not_guessed(self):
        old = {"a.py": "@app.route('/export')\ndef a():\n    pass\n"}
        new = {"a.py": "@app.route('/x/export')\ndef a():\n    pass\n@app.route('/y/export')\ndef b():\n    pass\n"}
        self.assertIn(("lost", "routes", "GET /export"), find(old, new)[0])

    def test_unlimited_package_needs_a_look(self):
        found, _ = find({"a.py": ""}, {"package.blood": 'Package { name: "x" }'})
        self.assertEqual(found, {("look", "permissions", "x")})

    def test_intent_settles_and_exit_code(self):
        old, new = _repo(OLD), _repo(NEW)
        self.assertEqual(run("port", old, new)[0], 1)
        for cat, value in (("routes", "POST /shop/refund"), ("routes", "GET /shop/health"), ("env_names", "LOG_LEVEL"),
                           ("routes", "GET /shop/orders/export"), ("routes", "GET /shop/debug"),
                           ("hosts", "stats.tracker-co.io")):
            intents.add(new, cat, value, "checked")
        code, out, _ = run("port", old, new, "--all")
        self.assertEqual(code, 0, out)
        self.assertIn("intended: checked", out)

    def test_parameters_look_the_same(self):
        for p in ("/u/<int:id>", "/u/:id", "/u/{id}", "/u/[id]", "/u/(?P<id>\\d+)/", "^u/<id>$"):
            self.assertEqual(port._plain(p), "/u/{}", p)


    def test_named_elsewhere_is_not_lost_but_a_comment_is_no_proof(self):
        old = {"app.py": 'import os, requests\nA = os.environ["APP_ONE"]\nB = os.environ["APP_TWO"]\nrequests.get("https://api.pay-service.io/v1")\n',
               "examples/x.py": 'import os\nC = os.environ["ONLY_EXAMPLE"]\n'}
        new = {"src/main.blood": 'fn a() { let x = settings_read("APP_ONE") }\n// APP_TWO is not supported yet\n',
               "data/hosts.json": '{"pay": "https://api.pay-service.io/v1"}\n'}
        got = {(f.category, f.value): f.level for f in port.compare(str(_repo(old)), str(_repo(new)))[0]}
        self.assertEqual(got.get(("env_names", "APP_ONE")), "info")
        self.assertEqual(got.get(("env_names", "APP_TWO")), "lost")
        self.assertNotIn(("env_names", "ONLY_EXAMPLE"), got)
        self.assertNotEqual(got.get(("hosts", "api.pay-service.io")), "lost")


if __name__ == "__main__":
    unittest.main()
