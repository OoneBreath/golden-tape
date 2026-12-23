import contextlib
import io
import json
import os
import subprocess
import unittest
from unittest import mock

from golden_tape import check as chk
from golden_tape import config
from golden_tape.__main__ import main
from tests.test_check_live import BASE, _repo


def run(*argv, env=None):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), \
            mock.patch.dict(os.environ, env or {}):
        code = main([str(a) for a in argv])
    return code, out.getvalue(), err.getvalue()


class Cli(unittest.TestCase):
    def setUp(self):
        self.root = _repo(BASE)

    def cfg(self, data):
        (self.root / ".golden-tape").mkdir(exist_ok=True)
        (self.root / ".golden-tape/config.json").write_text(json.dumps(data))

    def add_open_route(self):
        (self.root / "app/new.py").write_text("@bp.route('/open')\ndef o():\n    pass\n")

    def test_init_then_real_commits(self):
        self.assertEqual(run("init", self.root)[0], 0)
        git = ["git", "-C", str(self.root), "-c", "user.name=t", "-c", "user.email=t@example.com"]
        subprocess.run(git + ["add", "-A"], check=True)
        first = subprocess.run(git + ["commit", "-qm", "a"], capture_output=True, text=True)
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        tracked = subprocess.run(git + ["ls-files"], capture_output=True, text=True).stdout
        self.assertIn(".golden-tape/facts.json", tracked)
        self.add_open_route()
        subprocess.run(git + ["add", "-A"], check=True)
        self.assertNotEqual(subprocess.run(git + ["commit", "-qm", "b"], capture_output=True).returncode, 0)

    def test_init_local_stays_out_of_git(self):
        run("init", self.root, "--local")
        st = subprocess.run(["git", "-C", str(self.root), "status", "--porcelain"], capture_output=True, text=True)
        self.assertNotIn(".golden-tape", st.stdout)

    def test_hook_goes_where_git_looks(self):
        git = ["git", "-C", str(self.root), "-c", "user.name=t", "-c", "user.email=t@example.com"]
        subprocess.run(git + ["config", "core.hooksPath", ".hooks"], check=True)
        run("init", self.root)
        self.assertTrue((self.root / ".hooks/pre-commit").exists())
        (self.root / ".hooks/pre-commit").write_text("#!/bin/sh\nnpm test\n")
        code, _, err = run("hook", self.root)
        self.assertEqual(code, 2)
        self.assertIn("golden-tape check .", err)
        self.assertEqual((self.root / ".hooks/pre-commit").read_text(), "#!/bin/sh\nnpm test\n")

    def test_init_in_a_linked_worktree(self):
        git = ["git", "-C", str(self.root), "-c", "user.name=t", "-c", "user.email=t@example.com"]
        subprocess.run(git + ["add", "-A"], check=True)
        subprocess.run(git + ["commit", "-qm", "a"], check=True)
        tree = str(self.root) + "-wt"
        subprocess.run(git + ["worktree", "add", "-q", tree], check=True, capture_output=True)
        self.assertEqual(run("init", tree)[0], 0)
        self.assertTrue((self.root / ".git/hooks/pre-commit").exists())

    def test_documentation_is_not_a_dependency(self):
        run("init", self.root)
        (self.root / "README.md").write_text("See https://docs.vendor.io, `os.environ['FOO']`, 'openai/gpt-9'\n")
        self.assertIn("no changes", run("check", self.root)[1])

    def test_reserved_hosts_are_not_dependencies(self):
        run("init", self.root)
        (self.root / "app/t.py").write_text("U = ['https://evil.example/x', 'https://api.example.com', 'http://a.test/']\n")
        self.assertEqual(run("check", self.root)[0], 0)

    def test_init_keeps_an_existing_baseline(self):
        run("init", self.root)
        self.add_open_route()
        run("init", self.root)
        self.assertEqual(run("check", self.root)[0], 1)

    def test_baseline_has_no_noise(self):
        run("init", self.root)
        path = chk.baseline_path(self.root)
        before = path.read_text()
        (self.root / "app/gen.py").write_text("\n\n" + BASE["app/gen.py"])
        run("accept", self.root)
        self.assertEqual(path.read_text(), before)

    def test_ci_needs_a_baseline_and_does_not_create_one(self):
        self.assertEqual(run("check", self.root, "--ci")[0], 2)
        self.assertFalse(chk.baseline_path(self.root).exists())

    def test_ci_annotates_only_on_github(self):
        run("init", self.root)
        self.add_open_route()
        code, out, _ = run("check", self.root, "--ci", env={"GITHUB_ACTIONS": "true"})
        self.assertEqual(code, 1)
        self.assertIn("::error file=app/new.py,line=1,title=golden-tape::routes added: GET bp:/open", out)
        self.assertNotIn("::error", run("check", self.root, "--ci", env={"GITHUB_ACTIONS": ""})[1])

    def test_gate_off_and_ignored_paths(self):
        run("init", self.root)
        self.add_open_route()
        self.cfg({"gates_off": ["routes"]})
        code, out, _ = run("check", self.root)
        self.assertEqual(code, 0)
        self.assertIn("gate off", out)
        self.cfg({"ignore_paths": ["app/new*"]})
        self.assertIn("no changes", run("check", self.root)[1])

    def test_bad_config_is_an_error(self):
        for bad in ({"gate_off": []}, {"gates_off": ["typo"]}, {"ignore_paths": "docs"}, []):
            self.cfg(bad)
            with self.assertRaises(config.ConfigError):
                config.load(self.root)
            self.assertEqual(run("check", self.root)[0], 2)


if __name__ == "__main__":
    unittest.main()
