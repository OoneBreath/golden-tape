"""Several files with a blueprint of the same name: `bp` in each of them is the usual way to write a Flask app."""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from golden_tape import check as ck, intents as it, port  # noqa: E402
from golden_tape.scan import scan  # noqa: E402

HEAD = 'from flask import Blueprint\nfrom flask_login import login_required\nbp = Blueprint("x", __name__)\n'


def page(function: str, login: bool, url: str = "/", bp: str = "bp") -> str:
    return f'\n@{bp}.route("{url}")\n{"@login_required" + chr(10) if login else ""}def {function}():\n    return ""\n'


class SameName(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        subprocess.run(["git", "init", "-q", self.root], check=True)

    def write(self, **files):
        for name, body in files.items():
            p = self.root / f"{name}.py"
            p.unlink(missing_ok=True) if body is None else p.write_text(HEAD + body)

    def accept(self, old_style=False):
        r = scan(self.root)
        if old_style:          # as 0.7.1 wrote it: one entry, and the open one wins
            e = [x for x in r["facts"]["routes"] if x.get("shared_name")]
            worst = next((x for x in e if x["auth"] == ["(none)"]), e[0])
            r["facts"]["routes"] = [x for x in r["facts"]["routes"] if x not in e] + [
                {"value": e[0]["shared_name"], "auth": worst["auth"], "function": worst["function"], "locations": []}]
        ck.write_baseline(ck.baseline_path(self.root), r)

    def check(self):
        status, changes, _ = ck.check(self.root)
        return status, {c.value: c.detail for c in changes if c.level == "block"}

    def test_an_open_page_does_not_hide_a_lost_login(self):
        self.write(front=page("front", False), admin=page("index", True), money=page("index", True))
        for old_style in (False, True):
            self.write(admin=page("index", True))
            self.accept(old_style)
            self.assertEqual(self.check(), ("ok", {}), old_style)
            self.write(admin=page("index", False))
            status, blocks = self.check()
            self.assertEqual((status, list(blocks)), ("blocked", ["GET admin.py:/"]), old_style)
        self.write(admin=page("index", True))
        self.accept()
        self.write(admin=page("index", False))
        self.assertEqual(self.check()[1], {"GET admin.py:/": "auth removed (was @login_required)"})

    def test_two_logins_and_one_goes(self):
        self.write(a=page("index", True), b=page("index", True))
        for old_style in (False, True):
            self.write(b=page("index", True))
            self.accept(old_style)
            self.write(b=page("index", False))
            self.assertEqual(self.check()[1], {"GET b.py:/": "auth removed (was @login_required)"})

    def test_an_old_baseline_shows_what_it_hid(self):
        self.write(a=page("index", False), b=page("index", False))
        self.accept(old_style=True)
        self.assertEqual(list(self.check()[1]), ["GET a.py:/", "GET b.py:/"])
        self.accept()
        self.assertEqual(self.check(), ("ok", {}))

    def test_a_second_file_comes_and_goes(self):
        self.write(a=page("front", False))
        self.accept()
        self.assertEqual([r["value"] for r in scan(self.root)["facts"]["routes"]], ["GET bp:/"])
        self.write(b=page("index", True))
        self.assertEqual(self.check(), ("ok", {}))
        self.write(b=page("index", False))
        self.assertEqual(list(self.check()[1]), ["GET b.py:/"])
        self.write(b=page("index", True))
        self.accept()
        self.write(a=None)                                # b has its short name back, and its login
        self.assertEqual(self.check(), ("ok", {}))
        self.write(b=page("index", False))
        self.assertEqual(self.check()[1], {"GET bp:/": "auth removed (was @login_required)"})

    def test_two_blueprints_in_one_file(self):
        two = page("x", True) + '\nadmin = Blueprint("y", __name__)\n' + page("y", False, bp="admin")
        self.write(a=two, b=two)
        routes = {r["value"]: r["auth"] for r in scan(self.root)["facts"]["routes"]}
        self.assertEqual(sorted(routes), ["GET a.py#admin:/", "GET a.py:/", "GET b.py#admin:/", "GET b.py:/"])
        self.assertEqual(routes["GET a.py#admin:/"], ["(none)"])

    def test_an_old_decision_counts_for_one_open_page_only(self):
        self.write(a=page("front", False), b=page("index", True))
        decided = {("routes", "GET bp:/"): "front page"}
        self.assertEqual(it.needs_decision(scan(self.root), decided), [])
        self.write(b=page("index", False))
        self.assertEqual(len(it.needs_decision(scan(self.root), decided)), 2)

    def test_a_rewrite_finds_each_under_its_own_prefix(self):
        for n in "ab":
            (self.root / f"{n}.py").write_text(HEAD.replace("__name__)", f'__name__, url_prefix="/{n}")') + page("index", True, "/list"))
        texts = port._texts(str(self.root), None)
        self.assertEqual(sorted(r.path for r in port._routes(scan(self.root), texts)), ["/a/list", "/b/list"])

    def test_the_baseline_keeps_the_shared_name(self):
        self.write(a=page("a", True), b=page("b", True))
        self.accept()
        facts = json.loads(ck.baseline_path(self.root).read_text())["facts"]["routes"]
        self.assertEqual({r["shared_name"] for r in facts}, {"GET bp:/"})


if __name__ == "__main__":
    unittest.main()
