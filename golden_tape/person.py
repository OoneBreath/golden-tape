"""`"approval": "person"` in config.json: what blocks may only be accepted by a person.

An agent that is stopped can run `golden-tape accept` itself and carry on. With this setting

- `accept` takes blocking changes only after a typed "yes" in a terminal, or with the code from `golden-tape ask`,
  which goes to the person by mail and is never shown to whoever asked,
- every acceptance is a line in `.golden-tape/approvals.md`: when, what, why, how,
- `check` compares with the *committed* baseline, intents and settings (HEAD, or `--base` in CI), so editing those
  files does not help: what they newly allow needs its line in the journal.

Whoever can write the files can also write a line in the journal. That is a forged signature in plain sight, not
an oversight. To rule it out, let GitHub require a person's review for `.golden-tape/` and `.github/` (README).
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import subprocess
import tempfile
import time
from collections import Counter
from pathlib import Path

from . import check as chk
from . import config
from . import intents as it
from . import live as lv
from .check import Change

JOURNAL = Path(".golden-tape") / "approvals.md"
VALID_HOURS = 24
ALPHABET = "abcdefghjkmnpqrstuvwxyz23456789"       # nothing that looks like something else
HEADER = ("# golden-tape approvals\n\nWhat a person allowed. Written by `golden-tape accept`; do not edit.\n"
          "Format: `- <date> · <category> · <value> · <what> — <reason> (<how>)`\n\n")


def _show(repo: Path, ref: str, path: Path) -> str | None:
    p = subprocess.run(["git", "-C", str(repo), "show", f"{ref}:./{path.as_posix()}"], capture_output=True)
    return p.stdout.decode("utf-8", errors="replace") if p.returncode == 0 else None


def committed(repo: str | Path, ref: str) -> tuple[dict | None, dict, dict, str]:
    """(baseline, intents, settings, journal) as they are in `ref`."""
    repo = Path(repo)
    base = _show(repo, ref, chk.BASELINE)
    with tempfile.TemporaryDirectory() as tmp:
        for rel in (config.CONFIG, it.INTENTS):
            text = _show(repo, ref, rel)
            if text is not None:
                (Path(tmp) / rel).parent.mkdir(exist_ok=True)
                (Path(tmp) / rel).write_text(text, encoding="utf-8")
        return (json.loads(base) if base else None, it.load(tmp), config.load(tmp), _show(repo, ref, JOURNAL) or "")


def required(repo: str | Path, ref: str = "HEAD") -> bool:
    """On when the committed settings say so, or the ones on disk: switching it off is itself a question."""
    return config.load(repo)["approval"] == "person" or committed(repo, ref)[2]["approval"] == "person"


def _key(c: Change) -> str:
    return " · ".join(re.sub(r"\s+", " ", x).replace("—", "-") for x in (c.category, c.value, f"{c.what}: {c.detail}"))


def pending(repo: str | Path, current: dict, ref: str = "HEAD") -> list[Change]:
    """What `ref` did not allow yet and nobody has approved since."""
    repo = Path(repo)
    baseline, intents, conf, journal = committed(repo, ref)
    if baseline is None:             # kept out of git (`init --local`), or not committed yet: the files are all we have
        path = repo / chk.BASELINE
        if not path.exists():
            return []
        baseline, intents, conf = json.loads(path.read_text(encoding="utf-8")), it.load(repo), config.load(repo)
    out = [c for c in chk.diff(baseline, current) if c.level == "block" and c.category not in conf["gates_off"]]
    it.apply(out, intents)
    out = [c for c in out if c.level == "block"]
    asked = {(c.category, c.value) for c in out}
    for (cat, value), reason in it.load(repo).items():
        if intents.get((cat, value)) is None and (cat, value) not in asked:
            out.append(Change("block", cat, "intent", value, f"always allowed from now on: {reason}"))
    now = config.load(repo)
    if conf["approval"] and now["approval"] != conf["approval"]:
        out.append(Change("block", "settings", "changed", "approval", "a person no longer has to approve"))
    for k in config.KEYS:
        for v in sorted(set(now[k]) - set(conf[k])):
            out.append(Change("block", "settings", "added", f"{k}: {v}", "golden-tape will look at less"))
    path = repo / JOURNAL
    lines = Counter(path.read_text(encoding="utf-8").splitlines() if path.exists() else []) - Counter(journal.splitlines())
    given = {m.group(1) for line in lines if (m := re.match(r"- \d{4}-\d\d-\d\d · (.+?) — ", line))}
    return [c for c in out if _key(c) not in given]


def record(repo: str | Path, changes: list[Change], reason: str, how: str) -> Path:
    path = Path(repo) / JOURNAL
    path.parent.mkdir(parents=True, exist_ok=True)
    text = path.read_text(encoding="utf-8") if path.exists() else HEADER
    reason = re.sub(r"\s+", " ", reason).strip() or "no reason given"
    day = time.strftime("%Y-%m-%d")
    path.write_text(text.rstrip("\n") + ("\n\n" if text == HEADER else "\n")
                    + "".join(f"- {day} · {_key(c)} — {reason} ({how})\n" for c in changes), encoding="utf-8")
    return path


# --- asking --------------------------------------------------------------------------------
def _request_path(repo: str | Path) -> Path:
    return lv.HOME_DIR / "requests" / (hashlib.sha256(str(Path(repo).resolve()).encode()).hexdigest()[:16] + ".json")


def _digest(changes: list[Change]) -> str:
    return hashlib.sha256("\n".join(sorted(map(_key, changes))).encode()).hexdigest()


def _hash(code: str, salt: str) -> str:
    return hashlib.scrypt(code.encode(), salt=bytes.fromhex(salt), n=2 ** 14, r=8, p=1).hex()


MEANING = {
    "routes": "This address answers anyone, without a login.",
    "hosts": "Data can go to this address on the internet.",
    "ai_models": "The app will use, and pay for, this AI model.",
    "sensitive_files": "A file that may hold secrets goes into the repository and stays in its history.",
    "env_names": "The app needs this setting, and the next deploy does not know about it.",
    "permissions": "This part of the program may do more on the computer it runs on than before.",
    "locked_packages": "A library is not the one you had, although its version says it is.",
    "settings": "golden-tape will watch less than before.",
}


def question(name: str, changes: list[Change], reason: str, code: str) -> str:
    out = [f"{name}: {len(changes)} change(s) need your yes or no.", ""]
    for n, c in enumerate(changes, 1):
        out += [f"{n}. {c.value}", f"   {c.what}: {c.detail}", f"   {MEANING.get(c.category, '')}"]
        if c.where:
            out.append(f"   in {c.where[0]}")
    out += ["", f"Reason given by whoever asks (not checked): {reason}", "",
            f"YES: paste this code in the chat with the agent: {code}",
            "     Or type it yourself, in the repository: golden-tape accept . --code " + code, "     It is valid for exactly these changes, once, for 24 hours.",
            "NO:  do nothing, or tell the agent no. The change stays blocked."]
    return "\n".join(out) + "\n"


def channel() -> tuple[str, object]:
    """How this person wants to be asked: ("mail", settings), ("command", argv) or ("terminal", None)."""
    conf = lv.load_config(lv.CONFIG)
    ask_by = conf.get("ask") or {}
    via = ask_by.get("via") or ("mail" if conf.get("alert") else "terminal")
    if via == "mail" and not conf.get("alert"):
        raise config.ConfigError(f'{lv.CONFIG}: "ask" says mail, but there is no "alert" with the mail settings')
    if via == "command" and not ask_by.get("command"):
        raise config.ConfigError(f'{lv.CONFIG}: "ask" says command, but there is no "command"')
    if via not in ("mail", "command", "terminal"):
        raise config.ConfigError(f'{lv.CONFIG}: "ask" must be mail, command or terminal')
    return via, {"mail": conf.get("alert"), "command": ask_by.get("command")}.get(via)


def choose(via: str, command: list[str] | None = None) -> None:
    conf = lv.load_config(lv.CONFIG)
    conf["ask"] = {"via": via} | ({"command": command} if command else {})
    lv.CONFIG.parent.mkdir(parents=True, exist_ok=True)
    lv.CONFIG.write_text(json.dumps(conf, indent=2) + "\n", encoding="utf-8")


def send(via: str, how, subject: str, body: str) -> None:
    if via == "mail":
        lv.send_alert(how, subject, body)
    else:                                        # its output is not shown: it could repeat the code
        p = subprocess.run(how, input=f"{subject}\n\n{body}", text=True, capture_output=True, timeout=30)
        if p.returncode:
            raise RuntimeError(f"{how[0]} failed with exit code {p.returncode}")


def ask(repo: str | Path, changes: list[Change], reason: str, via: str, how) -> None:
    code = "-".join("".join(secrets.choice(ALPHABET) for _ in range(4)) for _ in range(3))
    salt = secrets.token_hex(16)
    name = Path(repo).resolve().name
    send(via, how, f"[golden-tape] {name}: {len(changes)} change(s) need your approval",
         question(name, changes, reason, code))
    path = _request_path(repo)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"digest": _digest(changes), "salt": salt, "hash": _hash(code, salt),
                                "reason": reason, "at": time.time(), "tries": 0}))
    os.chmod(path, 0o600)


def redeem(repo: str | Path, changes: list[Change], code: str) -> tuple[str | None, str]:
    """(reason, "") when the code is right for exactly these changes, else (None, why not)."""
    path = _request_path(repo)
    if not path.exists():
        return None, "nothing was asked; run `golden-tape ask` first"
    r = json.loads(path.read_text())
    if time.time() - r["at"] > VALID_HOURS * 3600 or r["tries"] >= 5:
        path.unlink()
        return None, "the code has expired; ask again"
    if r["digest"] != _digest(changes):
        return None, "the code was sent for other changes; ask again"
    if not secrets.compare_digest(r["hash"], _hash(code.strip().lower(), r["salt"])):
        r["tries"] += 1
        path.write_text(json.dumps(r))
        return None, "wrong code"
    path.unlink()
    return r["reason"], ""
