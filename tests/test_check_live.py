import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from golden_tape import check as chk
from golden_tape import live as lv


def _repo(files):
    root = Path(tempfile.mkdtemp(prefix="gt-"))
    for rel, text in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    return root


BASE = {
    ".env.example": "OPENROUTER_API_KEY=\n",
    "app/gen.py": "import os\nM = 'google/gemini-3.5-flash-lite'\nK = os.getenv('OPENROUTER_API_KEY')\n"
                  "U = 'https://openrouter.ai/api/v1'\n",
    "app/r.py": "@bp.route('/admin')\n@login_required\ndef admin():\n    pass\n",
    "requirements.txt": "Flask==3.1.3\n",
}


class Check(unittest.TestCase):
    def setUp(self):
        self.root = _repo(BASE)
        self.assertEqual(chk.check(self.root)[0], "new-baseline")
        status, _, cur = chk.check(self.root)
        chk.write_baseline(chk.baseline_path(self.root), cur)

    def _edit(self, rel, text):
        (self.root / rel).write_text(text)
        return chk.check(self.root)

    def blocked(self, changes):
        return {(c.category, c.what, c.value) for c in changes if c.level == "block"}

    def test_unchanged_is_ok_and_baseline_dir_not_scanned(self):
        status, changes, _ = chk.check(self.root)
        self.assertEqual((status, changes), ("ok", []))

    def test_moving_code_is_not_a_change(self):
        status, changes, _ = self._edit("app/gen.py", "\n\n\n" + BASE["app/gen.py"])
        self.assertEqual((status, changes), ("ok", []))

    def test_new_model_blocks(self):
        status, changes, _ = self._edit("app/gen.py", BASE["app/gen.py"].replace("3.5-flash-lite", "2.5-flash"))
        self.assertEqual(status, "blocked")
        self.assertIn(("ai_models", "added", "google/gemini-2.5-flash"), self.blocked(changes))
        self.assertIn(("ai_models", "removed", "google/gemini-3.5-flash-lite"),
                      {(c.category, c.what, c.value) for c in changes if c.level == "info"})

    def test_route_losing_auth_blocks(self):
        status, changes, _ = self._edit("app/r.py", "@bp.route('/admin')\ndef admin():\n    pass\n")
        self.assertIn(("routes", "changed", "GET bp:/admin"), self.blocked(changes))

    def test_new_open_route_blocks_new_guarded_route_does_not(self):
        status, changes, _ = self._edit("app/r.py", BASE["app/r.py"] +
                                        "@bp.route('/open')\ndef o():\n    pass\n"
                                        "@bp.route('/safe')\n@login_required\ndef s():\n    pass\n")
        self.assertEqual(self.blocked(changes), {("routes", "added", "GET bp:/open")})

    def test_undocumented_env_blocks(self):
        status, changes, _ = self._edit("app/gen.py", BASE["app/gen.py"] + "X = os.getenv('NEW_SECRET')\n")
        self.assertIn(("env_names", "added", "NEW_SECRET"), self.blocked(changes))

    def test_new_host_and_sensitive_file_block(self):
        (self.root / "dump.sql.bak").write_text("x")
        status, changes, _ = self._edit("app/gen.py", BASE["app/gen.py"] + "V = 'https://api.newvendor.io/v1'\n")
        b = self.blocked(changes)
        self.assertIn(("hosts", "added", "api.newvendor.io"), b)
        self.assertIn(("sensitive_files", "added", "dump.sql.bak"), b)

    def test_package_bump_is_info_only(self):
        status, changes, _ = self._edit("requirements.txt", "Flask==3.2.0\n")
        self.assertEqual(status, "ok")
        self.assertEqual(changes[0].what, "changed")


class Intents(unittest.TestCase):
    def test_intent_downgrades_block_and_explain_lists_rest(self):
        from golden_tape import intents as it
        from golden_tape.scan import scan
        root = _repo(BASE)
        chk.write_baseline(chk.baseline_path(root), chk.check(root)[2])
        (root / "app/r.py").write_text(BASE["app/r.py"] + "@bp.route('/hook')\ndef h():\n    pass\n"
                                       "@bp.route('/oops')\ndef o():\n    pass\n")
        it.add(root, "routes", "GET bp:/hook", "public on purpose: signed by sender")
        changes = it.apply(chk.check(root)[1], it.load(root))
        levels = {c.value: (c.level, c.detail) for c in changes}
        self.assertEqual(levels["GET bp:/hook"], ("info", "intended: public on purpose: signed by sender"))
        self.assertEqual(levels["GET bp:/oops"][0], "block")
        text = it.explain(scan(root), it.load(root))
        self.assertIn("1 public on purpose, 1 public and unexplained", text)
        self.assertIn("GET bp:/oops", text.split("NEEDS A DECISION")[1])

    def test_add_keeps_sections(self):
        from golden_tape import intents as it
        root = _repo({})
        it.add(root, "routes", "GET a:/x", "r1")
        it.add(root, "env_names", "FOO", "r2")
        it.add(root, "routes", "GET a:/y", "r3")
        self.assertEqual(it.load(root), {("routes", "GET a:/x"): "r1", ("routes", "GET a:/y"): "r3",
                                         ("env_names", "FOO"): "r2"})


    def test_star_intent(self):
        from golden_tape import intents as it
        d = {("routes", "GET bp:/api/*"): "proxy", ("env_names", "X"): "r"}
        self.assertEqual(it.find(d, "routes", "GET bp:/api/<int:id>"), "proxy")
        self.assertIsNone(it.find(d, "routes", "POST bp:/api/1"))
        self.assertIsNone(it.find(d, "env_names", "XY"))


class ClaudeStatus(unittest.TestCase):
    TABLE = """| API model name | Current state | Deprecated | Tentative retirement date |
| :---- | :---- | :---- | :---- |
| claude-a-5 | Active | N/A | Not sooner than June 1, 2027 |
| claude-b-5 | Active | N/A | Not sooner than June 1, 2027 |
| claude-c-4-6 | Active | N/A | Not sooner than June 1, 2027 |
| claude-d-4-5-20251101 | Deprecated | November 23, 2026 | January 22, 2027 |
| claude-e-3-20240307 | Retired | February 19, 2026 | April 20, 2026 |
"""

    def test_states(self):
        t = lv.parse_claude_status(self.TABLE)
        got = {m: lv.judge_claude(m, t)[0] for m in
               ("claude-c-4-6", "claude-d-4-5", "claude-d-4-5-20251101", "claude-e-3-20240307", "claude-typo-9")}
        self.assertEqual(got, {"claude-c-4-6": "alive", "claude-d-4-5": "retiring",
                               "claude-d-4-5-20251101": "retiring", "claude-e-3-20240307": "dead",
                               "claude-typo-9": "unlisted"})
        self.assertIn("January 22, 2027", lv.judge_claude("claude-d-4-5", t)[1])

    def test_changed_page_is_unknown_not_dead(self):
        self.assertIsNone(lv.parse_claude_status("<html>new layout</html>"))
        self.assertEqual(lv.judge_claude("claude-c-4-6", None)[0], "unknown")


class Live(unittest.TestCase):
    def setUp(self):
        self.root = _repo(BASE)

    def _run(self, ids, host_status=("alive", "200")):
        with mock.patch.object(lv, "openrouter_ids", return_value=ids), \
             mock.patch.object(lv, "probe_host", return_value=host_status):
            return lv.run([str(self.root)])

    def test_dead_model_detected(self):
        r = self._run({"x-ai/grok-4.3"})
        self.assertEqual(list(lv.problems(r)), ["model:google/gemini-3.5-flash-lite"])

    def test_missing_repo_is_a_problem(self):
        with mock.patch.object(lv, "openrouter_ids", return_value={"x"}):
            r = lv.run(["/no/such/repo"])
        self.assertEqual(list(lv.problems(r)), ["repo:/no/such/repo"])

    def test_unreachable_list_is_unknown_not_dead(self):
        r = self._run(None)
        self.assertEqual(lv.problems(r), {})

    def test_alert_only_on_change_then_resolved(self):
        r1 = self._run({"x"})
        send, cur, res, st = lv.decide_alert(r1, {})
        self.assertTrue(send)
        send, cur, res, st2 = lv.decide_alert(self._run({"x"}), st)
        self.assertFalse(send)  # same problem, mailed recently
        self.assertEqual(st2["problems"], st["problems"])  # 'since' kept
        send, cur, res, _ = lv.decide_alert(self._run({"google/gemini-3.5-flash-lite"}), st2)
        self.assertTrue(send)
        self.assertEqual(res, ["model:google/gemini-3.5-flash-lite"])

    def test_dead_host(self):
        r = self._run({"google/gemini-3.5-flash-lite"}, ("dead", "Name or service not known"))
        self.assertEqual(list(lv.problems(r)), ["host:openrouter.ai"])


if __name__ == "__main__":
    unittest.main()
