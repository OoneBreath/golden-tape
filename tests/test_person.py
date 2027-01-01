import json
import os
import pty
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from golden_tape import live as lv
from golden_tape import person
from tests.test_check_live import BASE, _repo
from tests.test_cli import run

OPEN = "@bp.route('/open')\ndef o():\n    pass\n"
MAIL = {"env_file": "x"}


class Person(unittest.TestCase):
    def setUp(self):
        self.root = _repo(BASE)
        home = Path(tempfile.mkdtemp(prefix="gt-home-"))
        (home / "config.json").write_text(json.dumps({"alert": MAIL}))
        self.sent = []
        for p in (mock.patch.object(lv, "HOME_DIR", home), mock.patch.object(lv, "CONFIG", home / "config.json"),
                  mock.patch.object(lv, "send_alert", lambda cfg, subject, body: self.sent.append(body))):
            p.start()
            self.addCleanup(p.stop)
        run("init", self.root)
        self.conf({"approval": "person"})
        self.assertEqual(self.commit("start").returncode, 0)

    def conf(self, data):
        (self.root / ".golden-tape/config.json").write_text(json.dumps(data))

    def git(self, *a):
        return subprocess.run(["git", "-C", str(self.root), "-c", "user.name=t", "-c", "user.email=t@example.com", *a],
                              capture_output=True, text=True)

    def commit(self, msg):
        self.git("add", "-A")
        return self.git("commit", "-qm", msg)

    def write(self, rel, text):
        (self.root / rel).write_text(text)

    def code(self):
        return re.search(r"with the agent: (\S+)", self.sent[-1]).group(1)

    def test_agent_cannot_accept_alone(self):
        self.write("app/new.py", OPEN)
        before = (self.root / ".golden-tape/facts.json").read_text()
        code, _, err = run("accept", self.root)
        self.assertEqual(code, 1)
        self.assertIn("golden-tape ask", err)
        self.assertEqual((self.root / ".golden-tape/facts.json").read_text(), before)

    def test_ask_code_accept_commit(self):
        self.write("app/new.py", OPEN)
        code, out, err = run("ask", self.root, "customers need it")
        self.assertEqual(code, 0)
        self.assertIn("customers need it", self.sent[0])
        self.assertIn("answers anyone, without a login", self.sent[0])
        self.assertNotIn(self.code(), out + err)
        for f in lv.HOME_DIR.rglob("*.json"):
            self.assertNotIn(self.code(), f.read_text())
        self.assertEqual(run("accept", self.root, "--code", "aaaa-bbbb-cccc")[0], 1)
        good = self.code()
        self.assertEqual(run("accept", self.root, "--code", good)[0], 0)
        self.assertRegex((self.root / person.JOURNAL).read_text(),
                         r"- \d{4}-\d\d-\d\d · routes · GET bp:/open · added: .* — customers need it \(code\)")
        self.assertEqual(self.commit("open").returncode, 0)
        self.assertEqual(run("accept", self.root, "--code", good)[0], 0)      # nothing waiting: nothing to allow
        self.write("app/new2.py", OPEN.replace("open", "open2"))
        self.assertEqual(run("accept", self.root, "--code", good)[0], 1)      # used up

    def test_code_is_only_for_what_was_asked(self):
        self.write("app/new.py", OPEN)
        run("ask", self.root, "x")
        self.write("app/more.py", OPEN.replace("open", "more"))
        code, _, err = run("accept", self.root, "--code", self.code())
        self.assertEqual(code, 1)
        self.assertIn("other changes", err)

    def test_code_expires_and_cannot_be_guessed_forever(self):
        self.write("app/new.py", OPEN)
        run("ask", self.root, "x")
        good = self.code()
        for _ in range(5):
            run("accept", self.root, "--code", "wrong")
        self.assertIn("expired", run("accept", self.root, "--code", good)[2])

    def test_editing_the_files_does_not_help(self):
        self.write("app/new.py", OPEN)
        facts = self.root / ".golden-tape/facts.json"
        run("scan", self.root, "-o", facts)                                   # baseline written by hand
        self.assertNotEqual(self.commit("sneak").returncode, 0)
        run("intent", self.root, "routes", "GET bp:/open", "trust me")
        self.assertNotEqual(self.commit("sneak").returncode, 0)
        for conf in ({}, {"approval": "person", "gates_off": ["routes"]}, {"approval": "person", "ignore_paths": ["app/new*"]}):
            self.conf(conf)
            self.assertNotEqual(self.commit("sneak").returncode, 0, conf)

    def test_preparing_an_exception_first_is_a_question_too(self):
        run("intent", self.root, "routes", "*", "all fine")
        code, out, _ = run("check", self.root)
        self.assertEqual(code, 1)
        self.assertIn("always allowed from now on: all fine", out)

    def test_harmless_changes_need_nobody(self):
        self.write("app/gen.py", "\n" + BASE["app/gen.py"])
        self.write("requirements.txt", "flask\nmarkdown\n")
        self.assertEqual(run("accept", self.root)[0], 0)
        self.assertEqual(self.sent, [])
        self.assertEqual(self.commit("fine").returncode, 0)

    def test_ci_compares_with_the_target_branch(self):
        main = self.git("rev-parse", "HEAD").stdout.strip()
        self.write("app/new.py", OPEN)
        run("scan", self.root, "-o", self.root / ".golden-tape/facts.json")
        self.git("add", "-A")
        self.git("commit", "-qnm", "past the hook")
        self.assertEqual(run("check", self.root, "--ci")[0], 0)
        self.assertEqual(run("check", self.root, "--ci", "--base", main)[0], 1)
        self.assertEqual(run("check", self.root, "--ci", "--base", "nope")[0], 2)

    def test_person_in_a_terminal(self):
        self.write("app/new.py", OPEN)
        for answer, want in ((b"n\n", 1), (b"yes\nbecause\n", 0)):
            a, b = pty.openpty()
            os.write(a, answer)
            p = subprocess.run([sys.executable, "-m", "golden_tape", "accept", str(self.root)], stdin=b, stdout=b, stderr=b,
                               cwd=Path(__file__).parent.parent, timeout=30)
            os.close(a), os.close(b)
            self.assertEqual(p.returncode, want)
        self.assertIn("— because (typed in a terminal)", (self.root / person.JOURNAL).read_text())

    def test_without_mail_nothing_is_accepted(self):
        lv.CONFIG.unlink()
        self.write("app/new.py", OPEN)
        code, out, _ = run("ask", self.root, "x")
        self.assertEqual(code, 1)
        self.assertIn("Show this to the person", out)

    def test_own_command_gets_the_code_and_the_agent_does_not(self):
        box = self.root.parent / (self.root.name + "-box")
        person.choose("command", ["sh", "-c", f"tee {box}"])
        self.write("app/new.py", OPEN)
        code, out, err = run("ask", self.root, "x")
        self.assertEqual(code, 0, err)
        secret = re.search(r"with the agent: (\S+)", box.read_text()).group(1)
        self.assertNotIn(secret, out + err)
        self.assertEqual(json.loads(lv.CONFIG.read_text())["alert"], MAIL)     # other settings stay
        self.assertEqual(run("accept", self.root, "--code", secret)[0], 0)

    def test_failed_sending_is_said(self):
        person.choose("command", ["false"])
        self.write("app/new.py", OPEN)
        code, _, err = run("ask", self.root, "x")
        self.assertEqual(code, 2)
        self.assertIn("could not be sent", err)

    def test_choosing_in_a_terminal_only(self):
        self.assertIn("questions go by mail", run("notify")[1])
        home = Path(tempfile.mkdtemp(prefix="gt-home-"))
        root = _repo(BASE)
        a, b = pty.openpty()
        os.write(a, b"2\n1\n")
        p = subprocess.run([sys.executable, "-m", "golden_tape", "init", str(root)], stdin=b, stdout=b, stderr=b,
                           cwd=Path(__file__).parent.parent, env=dict(os.environ, HOME=str(home)), timeout=30)
        os.close(a), os.close(b)
        self.assertEqual(p.returncode, 0)
        self.assertEqual(json.loads((root / ".golden-tape/config.json").read_text()), {"approval": "person"})
        self.assertEqual(json.loads((home / ".golden-tape/config.json").read_text())["ask"], {"via": "terminal"})

    def test_off_by_default(self):
        root = _repo(BASE)
        run("init", root)
        (root / "app/new.py").write_text(OPEN)
        self.assertEqual(run("accept", root)[0], 0)
        self.assertFalse((root / person.JOURNAL).exists())


if __name__ == "__main__":
    unittest.main()
