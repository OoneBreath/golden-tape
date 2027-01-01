"""A1 scan: read a repository and write down the facts it depends on.

Facts, never secrets: env variable NAMES only, no values; .env files are never opened.
Output is deterministic (sorted) so two scans can be diffed by `check` (A2).
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import tomllib
from dataclasses import dataclass
from datetime import datetime, timezone
from fnmatch import fnmatchcase
from pathlib import Path

from . import blood, config, routes

SCANNER_VERSION = "0.7.2"
MAX_FILE_BYTES = 1_000_000

SKIP_DIRS = {".golden-tape", ".project-brain", ".claude", ".git", "node_modules", "venv", ".venv", "env", "__pycache__", "build", "dist",
             ".dart_tool", ".idea", ".vscode", ".pytest_cache", ".mypy_cache", "site-packages"}
LOCKFILES = {"package-lock.json", "yarn.lock", "pnpm-lock.yaml", "pubspec.lock", "poetry.lock",
             "Pipfile.lock", "uv.lock", "Cargo.lock"}
TEXT_EXT = {".py", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx", ".dart", ".html", ".htm",
            ".jinja", ".j2", ".json", ".yaml", ".yml", ".toml", ".cfg", ".ini", ".sh", ".md",
            ".txt", ".env", ".example", ".sample", ".template", ".conf", ".service", ".vue",
            ".svelte", ".css", ".go", ".rs", ".rb", ".php", ".kt", ".swift", ".blood"}

# --- AI models -----------------------------------------------------------------------------
AI_PROVIDERS = {
    "openai", "anthropic", "google", "x-ai", "deepseek", "meta-llama", "mistralai", "qwen",
    "perplexity", "cohere", "nvidia", "microsoft", "amazon", "moonshotai", "z-ai", "minimax",
    "black-forest-labs", "openrouter", "nousresearch", "ai21", "inflection", "liquid",
    "thudm", "baidu", "tencent", "bytedance", "stepfun", "inception", "arcee-ai", "sao10k",
}
_Q = r"""(['"`])"""
RE_SLASH_MODEL = re.compile(_Q + r"([a-z0-9][a-z0-9-]*)/([A-Za-z0-9][A-Za-z0-9._:-]*)\1")
RE_BARE_MODEL = re.compile(
    _Q + r"((?:claude|gpt|gemini|grok|llama|mistral|mixtral|deepseek|qwen|sonar|command-r)"
    r"-[A-Za-z0-9._-]*[0-9][A-Za-z0-9._-]*|o[134](?:-mini|-pro)?)\1")

# --- hosts ---------------------------------------------------------------------------------
RE_URL = re.compile(r"""https?://([A-Za-z0-9.-]+\.[A-Za-z]{2,}|localhost|\d{1,3}(?:\.\d{1,3}){3})(:\d+)?([^\s'"`<>)\]\\{}]*)""")
LOCAL_HOSTS = re.compile(r"^(localhost|127\.|0\.0\.0\.0|10\.|192\.168\.)")
REFERENCE_HOSTS = {"www.w3.org", "w3.org", "schema.org", "json-schema.org", "xmlns.com",
                   "purl.org", "ogp.me"}
# reserved for documentation and tests (RFC 2606), can never be a real dependency
RE_RESERVED_HOST = re.compile(r"(^|\.)(example\.(com|net|org)|example|test|invalid|localhost)$")

# --- env names -----------------------------------------------------------------------------
RE_ENV = [
    re.compile(r"""os\.environ\.get\(\s*['"]([A-Za-z_][A-Za-z0-9_]*)"""),
    re.compile(r"""os\.getenv\(\s*['"]([A-Za-z_][A-Za-z0-9_]*)"""),
    re.compile(r"""os\.environ\[\s*['"]([A-Za-z_][A-Za-z0-9_]*)"""),
    re.compile(r"""os\.environ\.setdefault\(\s*['"]([A-Za-z_][A-Za-z0-9_]*)"""),
    re.compile(r"""process\.env\.([A-Za-z_][A-Za-z0-9_]*)"""),
    re.compile(r"""process\.env\[\s*['"]([A-Za-z_][A-Za-z0-9_]*)"""),
    re.compile(r"""import\.meta\.env\.([A-Za-z_][A-Za-z0-9_]*)"""),
    re.compile(r"""(?:String|bool|int)\.fromEnvironment\(\s*['"]([A-Za-z_][A-Za-z0-9_]*)"""),
    re.compile(r"""Platform\.environment\[\s*['"]([A-Za-z_][A-Za-z0-9_]*)"""),
]
# "# NAME=default" (commented-out optional setting, upper case, no space) documents the name too
RE_ENV_EXAMPLE_LINE = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=|^\s*#\s*([A-Z][A-Z0-9_]*)=")

# --- files that should never be in a repo --------------------------------------------------
SENSITIVE_NAME = re.compile(
    r"(^|/)(\.env(\.(?!example|sample|template)[^/]*)?|id_rsa[^/]*|id_ed25519[^/]*|[^/]*\.pem|[^/]*\.key|"
    r"[^/]*\.p12|[^/]*\.pfx|[^/]*\.keystore|[^/]*\.jks|key\.properties|credentials[^/]*\.json|"
    r"service[-_]account[^/]*\.json|[^/]*\.sqlite3?|[^/]*\.db|[^/]*\.dump|[^/]*\.bak)$", re.I)
PUBLIC_DIRS = {"static", "public", "www"}
CODE_EXT = {".py", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx", ".dart", ".go", ".rs", ".rb",
            ".php", ".kt", ".swift", ".vue", ".svelte", ".blood"}
DOC_EXT = (".md", ".rst", ".txt")
COMMENT_START = ("#", "//", "*", "/*", "<!--", '"""', "'''")
RE_TEST_PATH = re.compile(r"(^|/)(tests?|spec|__tests__|RunnerTests)(/|$)|(^|/)test_[^/]*$"
                          r"|_test\.[a-z]+$|\.(test|spec)\.[a-z]+$|(_tests|_spec|(^|/)tests)\.blood$")


@dataclass
class Source:
    """Where file contents come from: the working tree, or a git revision (no checkout)."""
    root: Path
    rev: str | None = None

    def _git(self, *args: str) -> str:
        return subprocess.run(["git", "-C", str(self.root), *args], check=True,
                              capture_output=True, text=True).stdout

    def is_git(self) -> bool:
        return (self.root / ".git").exists() or self.rev is not None

    def commit(self) -> str | None:
        if not self.is_git():
            return None
        try:
            return self._git("rev-parse", self.rev or "HEAD").strip()
        except subprocess.CalledProcessError:
            return None

    def files(self) -> list[str]:
        if self.rev:
            out = self._git("ls-tree", "-r", "--name-only", self.rev)
        elif self.is_git():
            out = self._git("ls-files", "--cached", "--others", "--exclude-standard")
        else:
            paths = []
            for dirpath, dirnames, filenames in os.walk(self.root):
                dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
                for f in filenames:
                    paths.append(os.path.relpath(os.path.join(dirpath, f), self.root))
            out = "\n".join(paths)
        files = [p for p in out.splitlines() if p]
        return sorted(p for p in files if not any(part in SKIP_DIRS for part in p.split("/")[:-1]))

    def read(self, path: str) -> bytes | None:
        if self.rev:
            data = subprocess.run(["git", "-C", str(self.root), "show", f"{self.rev}:{path}"],
                                  capture_output=True).stdout
        else:
            p = self.root / path
            if not p.is_file() or p.stat().st_size > MAX_FILE_BYTES:
                return None
            data = p.read_bytes()
        if len(data) > MAX_FILE_BYTES or b"\x00" in data[:8192]:
            return None
        return data


class Facts:
    def __init__(self) -> None:
        self.data: dict[str, dict[str, dict]] = {}

    def add(self, category: str, key: str, where: str | None = None, **attrs) -> None:
        entry = self.data.setdefault(category, {}).setdefault(key, {"locations": set()})
        if where:
            entry["locations"].add(where)
        for k, v in attrs.items():
            if isinstance(v, (set, list)):
                entry.setdefault(k, set()).update(v)
                if k == "auth" and "(none)" in entry[k]:
                    entry[k] = {"(none)"}          # the weakest protection is the truth
            elif k == "test_only":  # only-in-tests holds while every location is a test
                entry[k] = entry.get(k, True) and v
            else:
                entry[k] = v

    def to_json(self) -> dict:
        out = {}
        for kind in sorted(self.data):
            items = []
            for key in sorted(self.data[kind]):
                e = {"value": key}
                for k, v in sorted(self.data[kind][key].items()):
                    e[k] = sorted(v) if isinstance(v, set) else v
                items.append(e)
            out[kind] = items
        return out


def _is_env_file(path: str) -> bool:
    name = path.rsplit("/", 1)[-1]
    return name == ".env" or (name.startswith(".env.") and not name.endswith((".example", ".sample", ".template")))


def _is_text(path: str) -> bool:
    name = path.rsplit("/", 1)[-1]
    if name in LOCKFILES or name.endswith((".min.js", ".min.css", ".map")):
        return False
    if name in {"Dockerfile", "Procfile", "Caddyfile", "Makefile", "requirements.txt"}:
        return True
    ext = os.path.splitext(name)[1].lower()
    return ext in TEXT_EXT or name.startswith(".env")


def _scan_text(path: str, text: str, facts: Facts) -> None:
    if path.lower().endswith(DOC_EXT):
        return  # a link or an example in a README is not something the app depends on
    lines = text.splitlines()
    is_example_env = path.rsplit("/", 1)[-1].startswith(".env.") or path.endswith((".env.example", "env.example"))
    is_code = os.path.splitext(path)[1].lower() in CODE_EXT
    is_test = bool(RE_TEST_PATH.search(path))
    # most files have nothing to find: ask once per file, and go line by line only for what is there
    slash, bare, url = (rx if rx.search(text) else None for rx in (RE_SLASH_MODEL, RE_BARE_MODEL, RE_URL))
    env = [rx for rx in RE_ENV if rx.search(text)]
    if not (slash or bare or url or env or is_example_env):
        return
    for n, line in enumerate(lines, 1):
        where = f"{path}:{n}"
        for m in slash.finditer(line) if slash else ():
            provider, name = m.group(2), m.group(3)
            if provider in AI_PROVIDERS:
                facts.add("ai_models", f"{provider}/{name}", where, provider=provider)
        for m in bare.finditer(line) if bare else ():
            facts.add("ai_models", m.group(2), where, provider="(bare)")
        for m in url.finditer(line) if url else ():
            host = m.group(1).lower().rstrip(".")
            kind = ("local" if LOCAL_HOSTS.match(host) else
                    "reference" if host in REFERENCE_HOSTS or RE_RESERVED_HOST.search(host) else "external")
            facts.add("hosts", host, where, kind=kind)
            path_part = (m.group(3) or "").split("?")[0].rstrip("/.,;")
            # endpoints = URLs the code actually calls: code files, not comments, not docs
            if kind == "external" and is_code and not line.lstrip().startswith(COMMENT_START):
                facts.add("endpoints", f"{host}{path_part}", where, test_only=is_test)
        for rx in env:
            for m in rx.finditer(line):
                facts.add("env_names", m.group(1), where, source={"code"})
        if is_example_env:
            m = RE_ENV_EXAMPLE_LINE.match(line)
            if m:  # name only; the value on the right of '=' is never stored
                facts.add("env_names", m.group(1) or m.group(2), where, source={"env-example"})


# --- packages ------------------------------------------------------------------------------
RE_REQ = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)(\[[^\]]*\])?\s*([<>=!~].*?)?\s*(#.*)?$")


def _packages(path: str, text: str, facts: Facts) -> None:
    name = path.rsplit("/", 1)[-1]
    if re.match(r"requirements.*\.txt$", name):
        for n, line in enumerate(text.splitlines(), 1):
            if line.strip().startswith(("#", "-")) or not line.strip():
                continue
            m = RE_REQ.match(line)
            if m:
                facts.add("packages", f"pypi:{m.group(1).lower()}", f"{path}:{n}",
                          spec=(m.group(3) or "").strip() or "*")
    elif name == "package.json":
        try:
            pkg = json.loads(text)
        except json.JSONDecodeError:
            return
        for section in ("dependencies", "devDependencies", "peerDependencies"):
            for dep, spec in (pkg.get(section) or {}).items():
                facts.add("packages", f"npm:{dep}", path, spec=str(spec),
                          dev=section != "dependencies")
    elif name == "pyproject.toml":
        try:
            proj = tomllib.loads(text).get("project", {})
        except tomllib.TOMLDecodeError:
            return
        for dep in proj.get("dependencies", []):
            m = RE_REQ.match(dep)
            if m:
                facts.add("packages", f"pypi:{m.group(1).lower()}", path,
                          spec=(m.group(3) or "").strip() or "*")
    elif name == "pubspec.yaml":
        section = None
        for n, line in enumerate(text.splitlines(), 1):
            top = re.match(r"^([a-z_]+):\s*$", line)
            if top:
                section = top.group(1)
                continue
            if re.match(r"^\S", line):
                section = None
                continue
            if section in ("dependencies", "dev_dependencies"):
                m = re.match(r"^  ([a-z0-9_]+):\s*(.*)$", line)
                if m:
                    facts.add("packages", f"pub:{m.group(1)}", f"{path}:{n}",
                              spec=m.group(2).strip() or "(block)", dev=section == "dev_dependencies")


def scan(root: str | Path, rev: str | None = None) -> dict:
    if not Path(root).is_dir():
        raise FileNotFoundError(f"no such repo directory: {root}")
    src = Source(Path(root).resolve(), rev)
    facts = Facts()
    code: dict[str, str] = {}
    grants: dict[str, str] = {}
    blood_code: dict[str, str] = {}
    conf = config.load(root)
    ignore = conf["ignore_paths"]
    files = [f for f in src.files() if not any(fnmatchcase(f, g) for g in ignore)]
    for path in files:
        if SENSITIVE_NAME.search(path):
            facts.add("sensitive_files", path)
        parts = path.split("/")
        if any(p in PUBLIC_DIRS for p in parts[:-1]):
            top = next(p for p in parts[:-1] if p in PUBLIC_DIRS)
            facts.add("public_files", path, dir=top)
        if parts[-1] == "package.lock":                   # only the library list: its addresses are not calls
            text = (src.read(path) or b"").decode("utf-8", errors="replace")
            if "/".join([*parts[:-1], "package.blood"]) in files or text.lstrip().startswith("Lock"):
                blood.lock(path, text, facts)
            continue
        if _is_env_file(path) or not _is_text(path):
            continue  # real .env files are never opened
        data = src.read(path)
        if data is None:
            continue
        text = data.decode("utf-8", errors="replace")
        _scan_text(path, text, facts)
        _packages(path, text, facts)
        if path.endswith((".py",) + routes.JS_EXT):
            code[path] = text
        if path.rsplit("/", 1)[-1] in ("package.blood", "workspace.blood"):
            grants[path] = text
        elif path.endswith(".blood"):
            blood_code[path] = text
    blood.manifests(grants, facts)
    blood.code(blood_code, facts, conf["auth_names"])
    found, unparsed = routes.extract(code, conf["auth_names"])
    for r in found:
        for where in r["where"]:
            facts.add("routes", r["value"], where, function=r["function"], auth=r["auth"],
                      **{k: r[k] for k in ("shared_name",) if k in r})
    for path in unparsed:
        facts.add("unparsed_files", path)

    result = {
        "golden_tape": SCANNER_VERSION,
        "repo": src.root.name,
        "commit": src.commit(),
        "rev": rev,
        "scanned_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "files_scanned": len(files),
        "facts": facts.to_json(),
    }
    result["summary"] = {k: len(v) for k, v in result["facts"].items()}
    return result
