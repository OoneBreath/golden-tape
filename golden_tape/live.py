"""A3 live: are the things the apps depend on still alive?

- AI models in OpenRouter form (provider/model) must be on https://openrouter.ai/api/v1/models
  (public list, no key needed).
- Bare Claude ids (claude-…, called at Anthropic directly) are looked up in Anthropic's public
  model status table: retired = dead, deprecated = "retiring" (a problem, with the date),
  not in the table = "unlisted" (a problem: typo or long gone). Other bare names are not checked.
- A configured repo directory that no longer exists is a problem too: checking nothing is not OK.
- Hosts the code actually calls (endpoints outside tests) must answer HTTPS. Any HTTP status
  below 500 counts as alive (401/403/404/405 mean the server is there); 5xx is "degraded";
  DNS failure, refused connection or timeout (after one retry) is "dead".

Alerts go out only when the set of problems changes (new or resolved), plus a reminder when a
problem has lasted 3 days since the last mail. State: ~/.golden-tape/live-state.json.
"""
from __future__ import annotations

import json
import re
import smtplib
import socket
import ssl
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from email.message import EmailMessage
from pathlib import Path

from . import config
from .scan import scan

HOME_DIR = Path.home() / ".golden-tape"
CONFIG = HOME_DIR / "config.json"
STATE = HOME_DIR / "live-state.json"
LOG = HOME_DIR / "live.log"
OPENROUTER_MODELS = "https://openrouter.ai/api/v1/models"
ANTHROPIC_STATUS = "https://platform.claude.com/docs/en/about-claude/model-deprecations.md"
UA = "golden-tape-live/0.1"
REMIND_HOURS = 72
PROBLEM_STATES = ("dead", "degraded", "retiring", "unlisted")


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def load_config(path: Path = CONFIG) -> dict:
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    return {"repos": [], "ignore_hosts": [], "alert": None}


def openrouter_ids(timeout: float = 20) -> set[str] | None:
    req = urllib.request.Request(OPENROUTER_MODELS, headers={"User-Agent": UA})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = json.load(r)
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, socket.timeout):
        return None
    ids = set()
    for m in data.get("data", []):
        ids.add(m.get("id", ""))
        if m.get("canonical_slug"):
            ids.add(m["canonical_slug"])
    return ids


RE_STATUS_ROW = re.compile(r"^\|\s*`?(claude-[a-z0-9.-]+)`?\s*\|\s*(Active|Legacy|Deprecated|Retired)\s*\|"
                           r"[^|]*\|\s*([^|]*?)\s*\|\s*$", re.M | re.I)


def parse_claude_status(text: str) -> dict[str, tuple[str, str]] | None:
    """model id -> (state, retirement date text). Dated ids are also listed without the date.
    None if the table is not recognisable: then we know nothing, which is not 'dead'."""
    rows = {m.group(1): (m.group(2).lower(), m.group(3)) for m in RE_STATUS_ROW.finditer(text)}
    if len(rows) < 5 or not any(s == "active" for s, _ in rows.values()):
        return None
    for model, row in list(rows.items()):
        rows.setdefault(re.sub(r"-20\d{6}$", "", model), row)
    return rows


def claude_status(timeout: float = 20) -> dict[str, tuple[str, str]] | None:
    req = urllib.request.Request(ANTHROPIC_STATUS, headers={"User-Agent": UA})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return parse_claude_status(r.read().decode("utf-8", errors="replace"))
    except (urllib.error.URLError, TimeoutError, ConnectionError):
        return None


def judge_claude(model: str, table: dict[str, tuple[str, str]] | None) -> tuple[str, str]:
    if table is None:
        return "unknown", "Anthropic model status table unreachable or changed"
    state, date = table.get(re.sub(r"-latest$", "", model), (None, ""))
    if state is None:
        return "unlisted", "not in Anthropic's model status table: typo, or retired long ago"
    if state == "retired":
        return "dead", f"retired by Anthropic ({date}): requests fail (404)"
    if state == "deprecated":
        return "retiring", f"deprecated by Anthropic, retirement: {date}"
    return "alive", f"{state} at Anthropic, retirement: {date}"


def probe_host(host: str, timeout: float = 10) -> tuple[str, str]:
    """('alive'|'degraded'|'dead', detail)."""
    last = ""
    for attempt in range(2):
        req = urllib.request.Request(f"https://{host}/", method="HEAD", headers={"User-Agent": UA})
        try:
            with urllib.request.urlopen(req, timeout=timeout, context=ssl.create_default_context()) as r:
                return "alive", str(r.status)
        except urllib.error.HTTPError as e:
            if e.code < 500:
                return "alive", str(e.code)
            last = f"HTTP {e.code}"
        except (urllib.error.URLError, TimeoutError, socket.timeout, ConnectionError, ssl.SSLError) as e:
            last = str(getattr(e, "reason", e))
        if attempt == 0:
            time.sleep(5)
    return ("degraded" if last.startswith("HTTP 5") else "dead"), last


def run(repos: list[str], ignore_hosts: set[str] | None = None) -> dict:
    ignore_hosts = ignore_hosts or set()
    models: dict[str, list[str]] = {}   # model -> ["repo file:line", ...]
    hosts: dict[str, list[str]] = {}
    results = []
    for repo in repos:
        if not Path(repo).is_dir():
            results.append({"kind": "repo", "value": str(repo), "status": "dead", "where": [],
                            "detail": "directory does not exist, nothing was checked: fix config.json"})
            continue
        facts = scan(repo)["facts"]
        name = Path(repo).resolve().name
        skip = ignore_hosts | set(config.load(repo)["ignore_hosts"])
        for m in facts.get("ai_models", []):
            models.setdefault(m["value"], []).extend(f"{name} {loc}" for loc in m["locations"])
        for e in facts.get("endpoints", []):
            if e.get("test_only"):
                continue
            host = e["value"].split("/", 1)[0]
            if host not in skip:
                hosts.setdefault(host, []).extend(f"{name} {loc}" for loc in e["locations"])

    ids = openrouter_ids()
    claude = claude_status() if any(m.startswith("claude-") for m in models) else None
    for model, where in sorted(models.items()):
        if model.startswith("claude-"):
            status, detail = judge_claude(model, claude)
        elif "/" not in model:
            status, detail = "not-checked", "bare name; provider list needs an API key"
        elif ids is None:
            status, detail = "unknown", "OpenRouter model list unreachable"
        elif model in ids:
            status, detail = "alive", "on OpenRouter list"
        else:
            status, detail = "dead", "NOT on OpenRouter list: requests will fail (404)"
        results.append({"kind": "model", "value": model, "status": status, "detail": detail,
                        "where": sorted(set(where))})
    for host, where in sorted(hosts.items()):
        status, detail = probe_host(host)
        results.append({"kind": "host", "value": host, "status": status, "detail": detail,
                        "where": sorted(set(where))})
    return {"checked_at": _now(), "results": results}


def problems(report: dict) -> dict[str, dict]:
    return {f"{r['kind']}:{r['value']}": r for r in report["results"]
            if r["status"] in PROBLEM_STATES}


def decide_alert(report: dict, state: dict) -> tuple[bool, dict[str, dict], list[str], dict]:
    """Returns (send, current problems, resolved keys, new state)."""
    cur = problems(report)
    prev = state.get("problems", {})
    new_keys = set(cur) - set(prev)
    resolved = sorted(set(prev) - set(cur))
    last_mail = state.get("last_alert")
    stale = bool(cur) and (last_mail is None or
                           (datetime.now(timezone.utc) - datetime.fromisoformat(last_mail.replace("Z", "+00:00"))
                            ).total_seconds() > REMIND_HOURS * 3600)
    send = bool(new_keys or resolved or stale)
    new_state = {"problems": {k: {"since": prev.get(k, {}).get("since", report["checked_at"])} for k in cur},
                 "last_alert": report["checked_at"] if send else last_mail,
                 "last_run": report["checked_at"]}
    return send, cur, resolved, new_state


def format_report(report: dict, cur: dict, resolved: list[str], state: dict) -> str:
    lines = []
    if cur:
        lines.append("PROBLEMS")
        for key, r in cur.items():
            since = state.get("problems", {}).get(key, {}).get("since", report["checked_at"])
            lines.append(f"  [{r['status'].upper()}] {r['kind']} {r['value']} — {r['detail']} (since {since})")
            for w in r["where"][:5]:
                lines.append(f"      used in {w}")
    if resolved:
        lines.append("RESOLVED")
        lines += [f"  {k}" for k in resolved]
    counts: dict[str, int] = {}
    for r in report["results"]:
        counts[r["status"]] = counts.get(r["status"], 0) + 1
    lines.append("")
    lines.append("checked " + ", ".join(f"{v} {k}" for k, v in sorted(counts.items()))
                 + f" at {report['checked_at']}")
    nc = [r["value"] for r in report["results"] if r["status"] in ("not-checked", "unknown")]
    if nc:
        lines.append("not checked: " + ", ".join(nc))
    return "\n".join(lines)


def send_alert(cfg: dict | None, subject: str, body: str) -> None:
    """Mail over SMTP; the MAIL_* settings are read from an existing .env at send time."""
    if not cfg:
        raise RuntimeError("no alert configured in ~/.golden-tape/config.json")
    env = {}
    for line in Path(cfg["env_file"]).expanduser().read_text().splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            k, v = line.split("=", 1)
            env[k.strip()] = v.strip().strip("\"'")
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = env.get("MAIL_FROM") or env["MAIL_USERNAME"]
    msg["To"] = cfg.get("to") or env["ADMIN_EMAIL"]
    msg.set_content(body)
    with smtplib.SMTP(env["MAIL_SERVER"], int(env.get("MAIL_PORT", 587)), timeout=20) as s:
        s.starttls()
        s.login(env["MAIL_USERNAME"], env["MAIL_PASSWORD"])
        s.send_message(msg)
