import json
import subprocess
import tempfile
import unittest
from pathlib import Path

from golden_tape.scan import scan


def _repo(files: dict[str, str]) -> Path:
    root = Path(tempfile.mkdtemp(prefix="gt-"))
    for rel, text in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    return root


def _values(result, kind):
    return [x["value"] for x in result["facts"].get(kind, [])]


class FixtureScan(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root = _repo({
            ".gitignore": ".env\n",
            ".env": "OPENROUTER_API_KEY=topsecret-real-value\n",
            ".env.example": "OPENROUTER_API_KEY=supersecret-example\nAPP_URL=https://x.example.com\n",
            "app/gen.py": (
                "import os\n"
                "DRAFT = 'google/gemini-2.5-flash'\n"
                "QUAL = \"x-ai/grok-4.3\"\n"
                "CT = 'application/json'\n"
                "M2 = 'claude-sonnet-4-5'\n"
                "URL = 'https://openrouter.ai/api/v1/chat/completions'\n"
                "KEY = os.getenv('OPENROUTER_API_KEY')\n"
                "DB = os.environ['DATABASE_URL']\n"
            ),
            "app/routes.py": (
                "@bp.route('/open')\ndef open_():\n    pass\n\n"
                "@bp.route('/admin', methods=['GET', 'POST'])\n@login_required\ndef admin():\n    pass\n"
            ),
            "app/api.py": "@api.before_request\ndef guard():\n    if not ok():\n        abort(401)\n\n@api.post('/x')\ndef x():\n    pass\n",
            "app/site.py": ("@app.before_request\ndef track():\n    if not current_user.is_authenticated:\n        return\n"
                            "    log()\n\n@app.route('/terms')\ndef terms():\n    pass\n"),
            "requirements.txt": "Flask==3.1.3\nrequests>=2\n# comment\n",
            "web/package.json": json.dumps({"dependencies": {"three": "^0.170.0"}}),
            "app/static/logo.svg": "<svg/>",
            "backup.db": "x",
        })
        cls.r = scan(cls.root)
        cls.text = json.dumps(cls.r)

    def test_models(self):
        self.assertEqual(sorted(_values(self.r, "ai_models")),
                         ["claude-sonnet-4-5", "google/gemini-2.5-flash", "x-ai/grok-4.3"])

    def test_no_secret_values_ever(self):
        self.assertNotIn("topsecret", self.text)
        self.assertNotIn("supersecret", self.text)
        self.assertNotIn(".env:", self.text)  # real .env never opened

    def test_env_names(self):
        self.assertEqual(sorted(_values(self.r, "env_names")),
                         ["APP_URL", "DATABASE_URL", "OPENROUTER_API_KEY"])

    def test_env_sources_are_merged(self):
        env = {e["value"]: e["source"] for e in self.r["facts"]["env_names"]}
        self.assertEqual(env["OPENROUTER_API_KEY"], ["code", "env-example"])
        self.assertEqual(env["DATABASE_URL"], ["code"])

    def test_hosts_and_endpoints(self):
        self.assertIn("openrouter.ai", _values(self.r, "hosts"))
        self.assertIn("openrouter.ai/api/v1/chat/completions", _values(self.r, "endpoints"))

    def test_routes_auth(self):
        routes = {x["value"]: x["auth"] for x in self.r["facts"]["routes"]}
        self.assertEqual(routes["GET bp:/open"], ["(none)"])
        self.assertEqual(routes["POST bp:/admin"], ["@login_required"])
        self.assertEqual(routes["POST api:/x"], ["(before_request)"])
        self.assertEqual(routes["GET app:/terms"], ["(none)"])  # hook that never rejects is not auth

    def test_auth_checked_in_function(self):
        ok = "        return jsonify({'error': 'no'}), 401\n"
        root = _repo({"r.py": (
            "@b.get('/a')\ndef a():\n    \"\"\"Doc\n    more.\"\"\"\n    if not admin_ok():\n" + ok +
            "@b.get('/b')\ndef b():\n    if not admin_ok():\n        abort(403)\n"
            "@b.get('/late')\ndef c():\n    leak()\n    if not admin_ok():\n" + ok +
            "@b.get('/some')\ndef d():\n    if not public and not admin_ok():\n" + ok +
            "@b.get('/bad')\ndef e():\n    if not data:\n        return jsonify({}), 400\n")})
        got = {x["value"]: x["auth"][0] for x in scan(root)["facts"]["routes"]}
        self.assertEqual(got, {"GET b:/a": "(in function)", "GET b:/b": "(in function)",
                               "GET b:/late": "(none)", "GET b:/some": "(none)", "GET b:/bad": "(none)"})

    def test_commented_optional_env_is_documented(self):
        root = _repo({".env.example": "# PORT=5071\n# copy this = done\n", "a.py": "os.getenv('PORT')\n"})
        self.assertEqual([(e["value"], e["source"]) for e in scan(root)["facts"]["env_names"]],
                         [("PORT", ["code", "env-example"])])

    def test_missing_directory_is_an_error(self):
        with self.assertRaises(FileNotFoundError):
            scan("/no/such/repo")

    def test_packages(self):
        self.assertEqual(sorted(_values(self.r, "packages")),
                         ["npm:three", "pypi:flask", "pypi:requests"])

    def test_sensitive_and_public(self):
        self.assertEqual(_values(self.r, "sensitive_files"), ["backup.db"])  # .env is gitignored
        self.assertEqual(_values(self.r, "public_files"), ["app/static/logo.svg"])

    def test_deterministic(self):
        a, b = scan(self.root), scan(self.root)
        a.pop("scanned_at"), b.pop("scanned_at")
        self.assertEqual(a, b)


class OldRevision(unittest.TestCase):
    """A dead model can be traced in history: scanning the commit before the fix lists it."""

    def test_scan_of_a_past_commit(self):
        root = _repo({"gen.py": "import os\nM = 'google/gemini-2.5-flash'\n"})
        git = ["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@example.com"]
        subprocess.run(git + ["add", "-A"], check=True)
        subprocess.run(git + ["commit", "-qm", "old"], check=True)
        (root / "gen.py").write_text("M = 'google/gemini-3.5-flash'\n")
        subprocess.run(git + ["commit", "-qam", "fix"], check=True)
        old = {m["value"]: m["locations"] for m in scan(root, "HEAD^")["facts"]["ai_models"]}
        self.assertEqual(old, {"google/gemini-2.5-flash": ["gen.py:2"]})
        self.assertEqual(_values(scan(root), "ai_models"), ["google/gemini-3.5-flash"])


if __name__ == "__main__":
    unittest.main()
