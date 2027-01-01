import subprocess
import tempfile
import unittest
from pathlib import Path

from golden_tape import blood
from golden_tape.check import diff
from golden_tape.scan import scan

APP = '''/// The app.
Package {
    name: "app"
    entry: "app.main" // `blood run`
    caps: [.Fs, .Stdio]
    deps: [
        Dep { name: "csv", source: .Blood }
        Dep { name: "http", source: .Blood, caps: [.Clock, .Net] }
        Dep { name: "chart", source: .Git { url: "https://git.example.com/a/chart.git", tag: "v1.0.0" }, caps: [] }
        Dep { name: "shared", caps: [.Fs] }
    ]
    grants: [Grant { via: ["http", "tls"], source: .Blood, caps: [.Fs] }]
}
'''


def _scan(files):
    root = Path(tempfile.mkdtemp(prefix="gt-"))
    for rel, text in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    return scan(root)


def _diff(before, after):
    return diff(_scan({"package.blood": before} if isinstance(before, str) else before),
                _scan({"package.blood": after} if isinstance(after, str) else after))


def _blocks(before, after):
    return {c.value: c.detail for c in _diff(before, after) if c.level == "block"}


class Grants(unittest.TestCase):
    def change(self, old, new):
        self.assertIn(old, APP)
        return _blocks(APP, APP.replace(old, new))

    def test_facts(self):
        f = {p["value"]: p for p in _scan({"package.blood": APP})["facts"]["permissions"]}
        self.assertEqual(f["app"]["caps"], ["Fs", "Stdio"])
        self.assertEqual(f["app > csv"]["caps"], [])              # fetched without caps: nothing
        self.assertEqual(f["app > http > tls"]["caps"], ["Fs"])
        self.assertEqual(f["app > chart"]["origin"], "https://git.example.com/a/chart")

    def test_wider_blocks(self):
        for old, new, key, word in [
            ('caps: [.Fs, .Stdio]', 'caps: [.Fs, .Net, .Stdio]', "app", "Net"),
            ('    caps: [.Fs, .Stdio]\n', '', "app", "every host service"),
            ('name: "csv", source: .Blood', 'name: "csv", source: .Blood, caps: [.Process]', "app > csv", "Process"),
            ('caps: [.Clock, .Net] }', 'caps: [.Clock, .Net], allow_ffi: true }', "app > http", "C code"),
            ('"tls"], source: .Blood, caps: [.Fs]', '"tls"], source: .Blood, caps: [.Fs, .Net]', "app > http > tls", "Net"),
            ('name: "shared", caps: [.Fs]', 'name: "shared"', "app > shared", "`caps` removed"),
            ('entry: "app.main"', 'ffi: Ffi { symbols: ["system"] linux: Link { c_sources: ["x.c"] } }', "app", "C file x.c, symbol system"),
            ('entry: "app.main"', 'trust: .Std', "app", "trust Std"),
        ]:
            with self.subTest(new=new):
                got = self.change(old, new)
                self.assertEqual(list(got), [key])
                self.assertIn(word, got[key])

    def test_one_more_c_file_is_no_news_but_a_library_is(self):
        ffi = lambda more: APP.replace('entry: "app.main"', 'ffi: Ffi { symbols: ["app_*"] linux: Link { c_sources: ["a.c"%s } }' % more)
        self.assertEqual(_blocks(ffi("]"), ffi(', "b.c"]')), {})
        self.assertIn("library curl", _blocks(ffi("]"), ffi('] libs: ["curl"]'))["app"])

    def test_another_source_blocks_even_with_the_same_caps(self):
        got = self.change("git.example.com/a/chart", "git.example.com/b/chart")
        self.assertIn("now comes from https://git.example.com/b/chart (was https://git.example.com/a/chart)", got["app > chart"])

    def test_narrower_moved_and_newer_do_not_block(self):
        self.assertEqual(self.change("caps: [.Fs, .Stdio]", "caps: [.Fs]"), {})
        self.assertEqual(self.change("v1.0.0", "v1.1.0"), {})
        self.assertEqual(_diff(APP, "// moved\n\n" + APP.replace("[.Fs, .Stdio]", "[.Stdio, .Fs]")), [])

    def test_new_dependency(self):
        add = lambda d: self.change('Dep { name: "csv", source: .Blood }', f'Dep {{ name: "csv", source: .Blood }}\n{d}')
        self.assertEqual(add('Dep { name: "toml", source: .Blood }'), {})
        self.assertIn("app > pg", add('Dep { name: "pg", source: .Blood, caps: [.Net] }'))

    def test_comment_and_string_cannot_hide_or_fake_a_grant(self):
        self.assertEqual(self.change('caps: [.Fs, .Stdio]', 'caps: [.Fs, .Stdio] // caps: [.Net]'), {})
        self.assertIn("app", self.change('caps: [.Fs, .Stdio]', 'version: "1.0.0 // }" caps: [.Fs, .Net, .Stdio]'))

    def test_gate_can_be_switched_off(self):
        from golden_tape import config
        self.assertIn("permissions", config.GATES)

    def test_unreadable_manifest_blocks(self):
        for bad in (APP + "}", APP.replace("caps: [.Fs, .Stdio]", "caps: more()"), APP.replace("[.Fs, .Stdio]", "[.Fs] caps: [.Net]"),
                    "let x = 1", "", APP.replace("source: .Git {", "source: .Http {")):
            with self.subTest(bad=bad[:40]):
                self.assertTrue(any("unreadable" in k for k in _blocks(APP, bad)))

    def test_two_packages_with_one_name_stay_apart(self):
        two = {"a/package.blood": 'Package { name: "x", caps: [] }', "b/package.blood": 'Package { name: "x", caps: [.Net] }'}
        f = [p["value"] for p in _scan(two)["facts"]["permissions"]]
        self.assertEqual(f, ["x [a/package.blood]", "x [b/package.blood]"])

    def test_workspace_grants_and_strings(self):
        m = blood.parse_manifest('Workspace { members: ["app", r"pkg\\*"] toolchain: "0.0.30" '
                                 'grants: [Grant { via: ["a", "b"], caps: [.Net], }] }', "Workspace")
        self.assertEqual(m["members"], ["app", "pkg\\*"])
        got = _blocks({"workspace.blood": 'Workspace { members: ["app"] }'},
                      {"workspace.blood": 'Workspace { members: ["app"] grants: [Grant { via: ["a", "b"], source: .Blood, caps: [.Net] }] }'})
        self.assertEqual(list(got), ["workspace > a > b"])


class Code(unittest.TestCase):
    def test_env_routes_hosts(self):
        f = _scan({"src/main.blood": '''@derive(http.Api)
pub service Todos {
    @http.get(path: "/{id}", description: "One")
    fn show(id: u64) -> str
}
// @http.get(path: "/old")
fn routes(mut b: RouterBuilder) { b.add(Method.Post, "/events", 1)? }
fn f() needs { std.sys.Env } {
    let key = std.sys.Env.var("PAY_KEY") ?? ""
    let home = std.sys.Env.var("HOME") ?? "" // Env.var("NOT_ME")
    get("https://api.pay-service.io/v1")
}
''', "src/main_tests.blood": 'test "x" { Env.var("ONLY_TEST") TestReq.get("/t") }\n'})["facts"]
        self.assertEqual([r["value"] for r in f["routes"]], ["GET Todos:/{id}", "POST src/main.blood:/events"])
        self.assertEqual([e["value"] for e in f["env_names"]], ["PAY_KEY"])
        self.assertEqual([e["value"] for e in f["endpoints"]], ["api.pay-service.io/v1"])



class Lock(unittest.TestCase):
    OLD = {"url": "https://x.io/a.git", "path": "pkg/a", "ref": "refs/tags/v1", "commit": "c1", "hash": "blake3:1"}

    def _lock(self, **change):
        d = {**self.OLD, **change}
        return {"package.lock": 'Lock { deps: [ LockedDep { name: "a" ' + " ".join(f'{k}: "{v}"' for k, v in d.items()) + " caps: [.Clock] } ] }\n"}

    def test_same_version_other_content_blocks(self):
        for change, says in (({"hash": "blake3:2"}, "same commit, other content"),
                             ({"commit": "c2", "hash": "blake3:2"}, "the tag v1 now points to another commit"),
                             ({"url": "https://y.io/a.git", "ref": "refs/tags/v2", "commit": "c2"}, "now comes from https://y.io/a.git")):
            found = [c for c in _diff(self._lock(), self._lock(**change)) if c.category == "locked_packages"]
            self.assertEqual([c.level for c in found], ["block"], change)
            self.assertIn(says, str(vars(found[0])))

    def test_normal_update_does_not_block(self):
        self.assertEqual(_blocks(self._lock(), self._lock(ref="refs/tags/v2", commit="c2", hash="blake3:2")), {})
        self.assertEqual(_blocks(self._lock(), self._lock()), {})

    def test_damaged_lock_blocks(self):
        self.assertTrue(_blocks(self._lock(), {"package.lock": "Lock { deps: [ LockedDep { name: "}))


class Servers(unittest.TestCase):
    HEAD = """const PREFIX: str = "/api"
layer Web {
    fn list(mut out: web.Table) {
        out.add(.Get, "$PREFIX/one", "one")
        out.add_with_plan(.Post, "/two", TWO, plan)
        // out.add(.Get, "/commented", "no")
    }
    fn handle(name: str, req: http.Request) -> http.Outcome {
        match name {
            "one" => %s
            TWO => .Reply(two(req))
        }
    }
}
priv fn two(req: http.Request) -> http.Response { http.Response.text(200, "x") }
"""

    def _routes(self, arm, rest=""):
        facts = _scan({"src/web.blood": self.HEAD % arm + rest})["facts"]["routes"]
        return {r["value"].partition(":")[2]: r["auth"] for r in facts}

    def test_the_same_address_twice_is_as_weak_as_the_weakest(self):
        twice = self.HEAD.replace("        // out.add", '        out.add(.Get, "/api/one", TWO)\n        // out.add')
        facts = _scan({"src/web.blood": twice % "auth.require(req)?"})["facts"]["routes"]
        self.assertEqual({r["value"]: r["auth"] for r in facts}["GET src/web.blood:/api/one"], ["(none)"])

    def test_tables_constants_and_comments(self):
        self.assertEqual(self._routes(".Reply(one(req))"), {"/api/one": ["(none)"], "/two": ["(none)"]})

    def test_a_certain_login_is_seen(self):
        fn = "priv fn one(req: http.Request) -> http.Response needs { auth.Auth } fails { E } {\n    %s\n    work()\n}\n"
        for first in ('let who = auth.require(req, "read")?', 'let _ = try { auth.require(req, "read")? } catch { E { a } => return a.clone() }',
                      'let .Ok(who) = try auth.require(req) else { return no() }',
                      'let site = require_write_key(req)?', 'let site = store.require_api_key(req)?',
                      'let who = auth.authenticate(req) catch { e => fail E { a: no() } }'):
            self.assertEqual(self._routes(".Reply(one(req))", fn % first)["/api/one"], ["(in function)"], first)
        self.assertEqual(self._routes('match (try auth.require(req, "x")) { .Ok(_) => yes(), .Err(no) => no.clone() }')["/api/one"], ["(in function)"])

    def test_when_in_doubt_it_is_open(self):
        fn = "priv fn one(req: http.Request) -> http.Response {\n    %s\n    work()\n}\n"
        for first in ('let who = try auth.require(req)', 'let who = auth.require(req) ?? guest()', 'erase_all()\n    auth.require(req)?',
                      'let name = require_key(body, "name")?', '// auth.require(req)?', 'if careful { auth.require(req)? }', 'log("auth.require(req)?")',
                      'let who = auth.authenticate(req) catch { e => guest() }', 'let _ = try { auth.require(req)? } catch { _ => () }'):
            self.assertEqual(self._routes(".Reply(one(req))", fn % first)["/api/one"], ["(none)"], first)
        self.assertEqual(self._routes("match (try auth.authenticate(req)) { .Ok(u) => page(u), .Err(_) => page(guest) }")["/api/one"], ["(none)"])
        twice = (fn % "auth.require(req)?") * 2
        self.assertEqual(self._routes(".Reply(one(req))", twice)["/api/one"], ["(none)"])

    def test_losing_the_login_blocks(self):
        fn = "priv fn one(req: http.Request) -> http.Response fails { E } {\n    %swork()\n}\n"
        a, b = ({"src/web.blood": self.HEAD % ".Reply(one(req))" + fn % g} for g in ("auth.require(req)?\n    ", ""))
        self.assertTrue(_blocks(a, b))


if __name__ == "__main__":
    unittest.main()
