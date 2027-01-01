"""golden-tape CLI.

  init   [repo] [--local]                                 start here: baseline + pre-commit hook
  scan   <repo> [--rev REV] [-o facts.json] [--summary]   A1: write the facts a repo depends on
  check  <repo> [--baseline PATH] [--rev REV] [--ci]      A2: diff against accepted baseline; exit 1 = blocked
  accept <repo> [--baseline PATH]                         A2: accept the current scan as the new baseline
  hook   <repo>                                           A2: install the check as a git pre-commit hook
  ask    <repo> <reason>                                  mail the open questions to a person, with a code
  notify                                                  choose how you want to be asked
  port   <old> <new> [--rev REV]                          a rewrite: what got lost, what is new
  live   [repo ...] [--alert] [--test-alert]              A3: are models and hosts still alive
  explain <repo>                                          A4: describe the app back; list what needs a decision
  intent <repo> <category> <value> <reason>               A4: record that something is on purpose
"""
import argparse
import json
import os
import shlex
import subprocess
import sys
from pathlib import Path

from . import check as chk
from . import config
from . import intents as it
from . import live as lv
from . import person, port
from .scan import scan

HOOK_MARK = "# golden-tape pre-commit"
BIN = Path(__file__).resolve().parent.parent / "bin" / "golden-tape"


def _command() -> str:
    """Shell command that runs this very install: the checkout's launcher, or this Python (pip/pipx)."""
    if BIN.exists():
        return shlex.quote(str(BIN))
    # the installed script, not `python -m`: that puts the checked repo on sys.path, and a json.py
    # in its root would be imported instead of the standard library
    for script in (Path(sys.argv[0]), Path(sys.executable).parent / "golden-tape"):
        if script.name == "golden-tape" and script.is_file():
            return shlex.quote(str(script.resolve()))
    return "golden-tape"


def _annotate(changes) -> None:
    """GitHub Actions: show each blocking change on its line in the pull request."""
    def esc(s, prop=False):
        s = s.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
        return s.replace(":", "%3A").replace(",", "%2C") if prop else s
    for c in changes:
        if c.level != "block":
            continue
        at = ""
        if c.where:
            path, _, line = c.where[0].rpartition(":")
            if path and line.isdigit():
                at = f"file={esc(path, True)},line={line},"
        print(f"::error {at}title=golden-tape::{esc(f'{c.category} {c.what}: {c.value}. {c.detail}')}")


def _print_changes(changes):
    blocks = [c for c in changes if c.level == "block"]
    infos = [c for c in changes if c.level == "info"]
    for c in blocks + infos:
        print(c.line())
    return len(blocks), len(infos)


def cmd_scan(a):
    result = scan(a.repo, a.rev)
    text = json.dumps(result, indent=2, ensure_ascii=False) + "\n"
    if a.out:
        Path(a.out).write_text(text, encoding="utf-8")
    if a.summary or a.out:
        print(f"{result['repo']} @ {(result['commit'] or '-')[:8]}  files {result['files_scanned']}  "
              + "  ".join(f"{k} {v}" for k, v in result["summary"].items()), file=sys.stderr)
    else:
        sys.stdout.write(text)
    return 0


def cmd_check(a):
    status, changes, current = chk.check(a.repo, a.baseline, a.rev)
    it.apply(changes, it.load(a.repo))
    if status == "blocked" and not any(c.level == "block" for c in changes):
        status = "ok"
    path = chk.baseline_path(a.repo, a.baseline)
    name = current["repo"]
    ref = a.base or "HEAD"
    if a.base and subprocess.run(["git", "-C", str(a.repo), "rev-parse", "-q", "--verify", f"{a.base}^{{commit}}"],
                                 capture_output=True).returncode:
        print(f"golden-tape: no such revision: {a.base}", file=sys.stderr)
        return 2
    if not a.rev and not a.baseline and path.exists() and person.required(a.repo, ref):
        waiting = person.pending(a.repo, current, ref)
        if waiting:
            print(f"golden-tape: {name}: needs the approval of a person")
            _print_changes(waiting)
            if a.ci and os.environ.get("GITHUB_ACTIONS") == "true":
                _annotate(waiting)
            print(f"\n{len(waiting)} waiting. A person runs: golden-tape accept {a.repo}"
                  f"\nAnyone else asks for it:  golden-tape ask {a.repo} \"why this is needed\"")
            return 1
    if status == "new-baseline" and a.ci:
        print(f"golden-tape: {name}: no baseline at {path}. Run `golden-tape init` locally and commit "
              ".golden-tape/", file=sys.stderr)
        return 2
    if status == "new-baseline":
        chk.write_baseline(path, current)
        print(f"golden-tape: {name}: no baseline yet, created {path} "
              f"({', '.join(f'{k} {v}' for k, v in current['summary'].items())})")
        return 0
    if not changes:
        print(f"golden-tape: {name}: no changes against baseline")
        return 0
    print(f"golden-tape: {name}: changes against baseline {path}")
    nb, ni = _print_changes(changes)
    if a.ci and os.environ.get("GITHUB_ACTIONS") == "true":
        _annotate(changes)
    if status == "blocked":
        print(f"\n{nb} blocking, {ni} info. If these are intended: golden-tape accept {a.repo}")
        return 1
    print(f"\n{ni} info, nothing blocking. Record them with: golden-tape accept {a.repo}")
    return 0


def cmd_accept(a):
    status, changes, current = chk.check(a.repo, a.baseline)
    path = chk.baseline_path(a.repo, a.baseline)
    if not a.baseline and person.required(a.repo):
        waiting = person.pending(a.repo, current)
        if waiting:
            reason, how = _permission(a, waiting)
            if reason is None:
                print(f"golden-tape: not accepted: {how}", file=sys.stderr)
                return 1
            print(f"golden-tape: written down in {person.record(a.repo, waiting, reason, how)}")
    if changes:
        print("accepting:")
        _print_changes(changes)
    chk.write_baseline(path, current)
    print(f"golden-tape: baseline written to {path}")
    return 0


def _permission(a, waiting) -> tuple[str | None, str]:
    """(reason, how it was given) or (None, why not)."""
    _print_changes(waiting)
    if a.code:
        reason, problem = person.redeem(a.repo, waiting, a.code)
        return reason, problem or "code"
    if not _interactive():
        return None, (f"this repo wants a person to decide.\nAsk for it: golden-tape ask {a.repo} \"why this is needed\"")
    if input("\nAllow this? Type yes: ").strip().lower() != "yes":
        return None, "no yes was given"
    return input("Why (one line, for the journal): "), "typed in a terminal"


def cmd_ask(a):
    if not person.required(a.repo):
        print('golden-tape: this repo does not ask for a person; set "approval": "person" in .golden-tape/config.json',
              file=sys.stderr)
        return 2
    waiting = person.pending(a.repo, scan(a.repo))
    if not waiting:
        print("golden-tape: nothing is waiting for approval")
        return 0
    via, how = person.channel()
    if via == "terminal":
        _print_changes(waiting)
        print("\nShow this to the person, who runs in a terminal:\n"
              f"golden-tape accept {shlex.quote(str(Path(a.repo).resolve()))}")
        return 1
    try:
        person.ask(a.repo, waiting, a.reason, via, how)
    except (OSError, RuntimeError, KeyError, subprocess.TimeoutExpired) as e:
        print(f"golden-tape: the question could not be sent ({type(e).__name__}: {e})", file=sys.stderr)
        return 2
    print(f"golden-tape: {len(waiting)} question(s) sent by {via}. With the code from the person:\n"
          f"golden-tape accept {a.repo} --code CODE")
    return 0


def _interactive() -> bool:
    return sys.stdin.isatty() and sys.stdout.isatty()


def cmd_notify(a):
    if not _interactive():
        print(f"golden-tape: questions go by {person.channel()[0]}. To change that, a person runs this in a terminal.")
        return 0
    print("How should golden-tape ask you, when an agent needs your yes?\n"
          "  1  here: the agent shows you the question, you type yes in a terminal\n"
          "  2  by mail, with a code you pass on\n"
          "  3  with a command of yours (Telegram, Slack, ntfy, ...): it gets the question and the code on stdin")
    pick = input("1, 2 or 3: ").strip()
    if pick == "1":
        person.choose("terminal")
    elif pick == "2":
        if not lv.load_config(lv.CONFIG).get("alert"):
            print(f"Mail needs the \"alert\" settings in {lv.CONFIG} first; the README shows them under Liveness.")
            return 2
        person.choose("mail")
    elif pick == "3":
        command = shlex.split(input("Command: "))
        if not command:
            return 2
        person.choose("command", command)
    else:
        print("nothing changed")
        return 2
    via, how = person.channel()
    if via != "terminal":
        try:
            person.send(via, how, "[golden-tape] TEST", "Questions from golden-tape will reach you here. Nothing to do.\n")
        except (OSError, RuntimeError, KeyError, subprocess.TimeoutExpired) as e:
            print(f"saved, but the test message failed: {type(e).__name__}: {e}", file=sys.stderr)
            return 2
        print("A test message is on its way.")
    print(f"golden-tape: saved, questions go by {via}")
    return 0


def _offer_person(repo: Path) -> None:
    """Asked once, when `init` is run by a person."""
    if (repo / config.CONFIG).exists() or not _interactive():
        return
    print("\nWho may accept a change that was stopped?\n  1  anyone, also a coding agent\n  2  only a person")
    if input("1 or 2 [1]: ").strip() == "2":
        (repo / config.CONFIG).write_text('{"approval": "person"}\n', encoding="utf-8")
        cmd_notify(None)


def cmd_port(a):
    found, summary = port.compare(a.old, a.new, a.rev)
    print(f"golden-tape port: still there: {', '.join(summary)}")
    seen: dict = {}
    for f in found:
        if f.problem or a.all:
            group = (f.level, f.category)
            seen[group] = seen.get(group, 0) + 1
            if seen[group] <= port.SHOWN or a.all:
                print(f.line())
    for (level, cat), many in seen.items():
        if many > port.SHOWN and not a.all:
            print(f"  ... and {many - port.SHOWN} more {level.upper()} {cat}, see them with --all")
    n = sum(f.problem for f in found)
    rest = len(found) - n
    if n:
        print(f"\n{n} to settle: fix it, or record why it is meant:  golden-tape intent {a.new} <category> \"<value>\" \"why\""
              "\n(for login the category is routes)")
    if rest and not a.all:
        print(f"{rest} note(s) hidden, show them with --all")
    print("This compares what both programs expose and need, not what they compute.")
    return 1 if n else 0


def _git_path(repo: Path, name: str) -> Path:
    """Where git really looks: follows core.hooksPath and linked worktrees."""
    out = subprocess.run(["git", "-C", str(repo), "rev-parse", "--git-path", name],
                         check=True, capture_output=True, text=True).stdout.strip()
    return repo / out


def cmd_init(a):
    repo = Path(a.repo).resolve()
    if not (repo / ".git").exists():
        print(f"golden-tape: {repo} is not the top of a git repository", file=sys.stderr)
        return 2
    path = chk.baseline_path(repo)
    current = scan(repo)
    if path.exists():
        print(f"golden-tape: baseline already there, kept: {path}")
    else:
        chk.write_baseline(path, current)
        print(f"golden-tape: baseline written to {path}")
    if a.local:
        _keep_local(repo)
    _offer_person(repo)
    rc = cmd_hook(a)
    print()
    print(it.explain(current, it.load(repo)))
    if not a.local:
        print("\nNext: commit .golden-tape/ so your team and CI use the same baseline.")
    return rc


def _keep_local(repo: Path) -> None:
    exclude = _git_path(repo, "info/exclude")
    text = exclude.read_text() if exclude.exists() else ""
    if ".golden-tape/" not in text.split():
        exclude.parent.mkdir(exist_ok=True)
        exclude.write_text(text + ("" if not text or text.endswith("\n") else "\n") + ".golden-tape/\n")


def cmd_hook(a):
    repo = Path(a.repo).resolve()
    if not (repo / ".git").exists():
        print(f"golden-tape: {repo} is not the top of a git repository", file=sys.stderr)
        return 2
    hook = _git_path(repo, "hooks") / "pre-commit"
    if hook.exists() and HOOK_MARK not in hook.read_text():
        print(f"golden-tape: {hook} already exists and is not ours; not touching it.\n"
              "Add this line to your own hook:  golden-tape check .", file=sys.stderr)
        return 2
    cmd = _command()
    hook.parent.mkdir(parents=True, exist_ok=True)
    hook.write_text(f"""#!/bin/sh
{HOOK_MARK} (remove this file to disable; skip once with git commit --no-verify)
{cmd} check "$(git rev-parse --show-toplevel)" || {{
  echo
  echo "golden-tape blocked this commit. Review the BLOCK lines above."
  echo "Intended?  Run: golden-tape accept \\"$(git rev-parse --show-toplevel)\\"  then commit again."
  exit 1
}}
""")
    hook.chmod(0o755)
    print(f"golden-tape: pre-commit hook installed in {repo}")
    return 0


def cmd_explain(a):
    print(it.explain(scan(a.repo), it.load(a.repo)))
    return 0


def cmd_intent(a):
    current = {e["value"] for e in scan(a.repo)["facts"].get(a.category, [])}
    if a.value not in current:
        print(f"note: {a.value!r} is not in the current scan of {a.category}; recorded anyway", file=sys.stderr)
    path = it.add(a.repo, a.category, a.value, a.reason)
    print(f"golden-tape: intent recorded in {path}")
    return 0


def cmd_live(a):
    cfg = lv.load_config(Path(a.config) if a.config else lv.CONFIG)
    if a.test_alert:
        lv.send_alert(cfg.get("alert"), "[golden-tape] alert TEST",
                      "Test: golden-tape live alerts reach this inbox. Nothing is wrong.")
        print("test alert sent")
        return 0
    repos = [str(Path(r).expanduser()) for r in (a.repos or cfg.get("repos", []))]
    if not repos:
        print("golden-tape live: no repos given and none in ~/.golden-tape/config.json", file=sys.stderr)
        return 2
    report = lv.run(repos, set(cfg.get("ignore_hosts", [])))
    state = json.loads(lv.STATE.read_text()) if lv.STATE.exists() else {}
    send, cur, resolved, new_state = lv.decide_alert(report, state)
    body = lv.format_report(report, cur, resolved, new_state)
    print(body)
    if a.alert:
        lv.HOME_DIR.mkdir(parents=True, exist_ok=True)
        if send:
            subject = (f"[golden-tape] {len(cur)} dependency problem(s)" if cur
                       else "[golden-tape] all dependencies alive again")
            lv.send_alert(cfg.get("alert"), subject, body + f"\n\nrepos: {', '.join(repos)}\n")
            print("alert sent")
        lv.STATE.write_text(json.dumps(new_state, indent=2) + "\n")
        with lv.LOG.open("a") as f:
            f.write(f"{report['checked_at']} problems={len(cur)} resolved={len(resolved)} "
                    f"alert={'sent' if send else 'no'} " + " ".join(sorted(cur)) + "\n")
    return 1 if cur else 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="golden-tape", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    n = sub.add_parser("init"); n.add_argument("repo", nargs="?", default=".")
    n.add_argument("--local", action="store_true", help="keep .golden-tape/ out of git (only for you)")
    s = sub.add_parser("scan"); s.add_argument("repo"); s.add_argument("--rev")
    s.add_argument("-o", "--out"); s.add_argument("--summary", action="store_true")
    c = sub.add_parser("check"); c.add_argument("repo"); c.add_argument("--baseline"); c.add_argument("--rev")
    c.add_argument("--base", help="with \"approval\": \"person\": the revision whose baseline counts (default HEAD)")
    c.add_argument("--ci", action="store_true", help="fail without a baseline; annotate GitHub pull requests")
    ac = sub.add_parser("accept"); ac.add_argument("repo"); ac.add_argument("--baseline")
    ac.add_argument("--code", help="the code a person got from `golden-tape ask`")
    q = sub.add_parser("ask"); q.add_argument("repo"); q.add_argument("reason")
    sub.add_parser("notify")
    pt = sub.add_parser("port"); pt.add_argument("old"); pt.add_argument("new")
    pt.add_argument("--rev", help="read OLD at this git revision"); pt.add_argument("--all", action="store_true")
    h = sub.add_parser("hook"); h.add_argument("repo")
    lvp = sub.add_parser("live"); lvp.add_argument("repos", nargs="*"); lvp.add_argument("--config")
    lvp.add_argument("--alert", action="store_true", help="send mail on change, keep state (cron mode)")
    lvp.add_argument("--test-alert", action="store_true")
    e = sub.add_parser("explain"); e.add_argument("repo")
    i = sub.add_parser("intent"); i.add_argument("repo"); i.add_argument("category", choices=it.CATEGORIES)
    i.add_argument("value"); i.add_argument("reason")
    a = ap.parse_args(argv)
    try:
        return {"init": cmd_init, "scan": cmd_scan, "check": cmd_check, "accept": cmd_accept, "hook": cmd_hook,
                "live": cmd_live, "ask": cmd_ask, "notify": cmd_notify, "port": cmd_port, "explain": cmd_explain, "intent": cmd_intent}[a.cmd](a)
    except (FileNotFoundError, config.ConfigError) as e:
        print(f"golden-tape: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
