# golden-tape

[![test](https://github.com/OoneBreath/golden-tape/actions/workflows/test.yml/badge.svg)](https://github.com/OoneBreath/golden-tape/actions/workflows/test.yml)
[![PyPI](https://img.shields.io/pypi/v/golden-tape)](https://pypi.org/project/golden-tape/)
![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue)
![License MIT](https://img.shields.io/badge/license-MIT-green)
![No dependencies](https://img.shields.io/badge/dependencies-none-brightgreen)

**A build guard for web apps.** It writes down what your app depends on and what it exposes, and stops a
commit or a pull request that would change that without anyone noticing.

Someone (you, a colleague or a coding agent) adds a route and forgets the login check. Everything works, the
tests are green, the review is 600 lines long. golden-tape says:

```
BLOCK routes          added    GET app:/orders/export — new route without auth  (app/main.py:23)
```

The name: a golden tape is the reference recording that every later copy is compared with.

## Contents

- [What it catches](#what-it-catches)
- [One-minute demo](#one-minute-demo)
- [Install](#install)
- [Set up a repo](#set-up-a-repo)
- [Daily use](#daily-use)
- [GitHub Actions](#github-actions)
- [The checks in detail](#the-checks-in-detail)
- [When a route counts as protected](#when-a-route-counts-as-protected)
- [Blood](#blood)
- [Rewriting a program: port](#rewriting-a-program-port)
- [Only a person may accept](#only-a-person-may-accept)
- [Decisions: intents.md](#decisions-intentsmd)
- [Settings: config.json](#settings-configjson)
- [Liveness: is everything you depend on still there](#liveness-is-everything-you-depend-on-still-there)
- [Command reference](#command-reference)
- [Privacy and security](#privacy-and-security)
- [Limits](#limits)
- [Questions and problems](#questions-and-problems)
- [How it works](#how-it-works)
- [Development](#development)

## What it catches

| Change | Why it hurts later |
|---|---|
| a route without a login check, or a route that lost its check | data open to anyone who finds the address |
| a call to a host nobody approved | data leaves to a new party, one more service that can go down |
| a new AI model name | a typo or a retired model fails only when a user triggers it |
| a `.env` copy, private key, database or backup in the repo | secrets in git history stay there |
| an environment variable the code needs but `.env.example` does not list | the next deploy fails, or runs with a default |

Everything else (new packages, public files, removed routes) is reported but does not block. The list is short
on purpose: a guard that stops every commit gets switched off.

Works offline, needs no account and no dependencies. A scan of a normal repo takes well under a second.

## One-minute demo

A small FastAPI shop. `golden-tape init` describes it:

```
shop @ -: what this app depends on

AI models (1):
  google/gemini-3.5-flash  used in 1 place(s): app/main.py:9

Calls 1 external host(s) from code: openrouter.ai

Environment: 1 variable name(s), 1 documented in .env.example

Routes: 2: 1 behind a login decorator or dependency, 0 behind a router-wide check, 0 checked in the function, 0 public on purpose, 1 public and unexplained

Packages: 2 (pypi 2)
Public files: 0
Sensitive files in the repo: none

NEEDS A DECISION (1): add an intent if it is on purpose, fix it if not
  routes          GET app:/products — no auth seen (app/main.py:13)
```

The product list is meant to be public, so that gets recorded once:

```bash
golden-tape intent . routes "GET app:/products" "public catalogue"
```

Then someone adds an export and leaves a copy of `.env` behind:

```python
@app.get("/orders/export")
def export():
    return httpx.get("https://files.acme-cdn.io/orders", params={"key": os.environ["CDN_KEY"]}).text
```

The commit is stopped:

```
golden-tape: shop: changes against baseline .golden-tape/facts.json
  BLOCK env_names       added    CDN_KEY — used in code but not in .env.example: deploy will miss it  (app/main.py:25)
  BLOCK hosts           added    files.acme-cdn.io — new external host the app depends on  (app/main.py:25)
  BLOCK routes          added    GET app:/orders/export — new route without auth  (app/main.py:23)
  BLOCK sensitive_files added    .env.backup — file that should not be in the repo
  info  endpoints       added    files.acme-cdn.io/orders  (app/main.py:25)

4 blocking, 1 info. If these are intended: golden-tape accept .
```

## Install

Python 3.11 or newer.

```bash
pipx install golden-tape
```

With `uv`: `uv tool install golden-tape`

Without installing, from a checkout:

```bash
git clone https://github.com/OoneBreath/golden-tape
golden-tape/bin/golden-tape explain path/to/your-repo
```

`explain` changes nothing in your repo, so it is a good first look.

## Set up a repo

```bash
cd your-repo
golden-tape init
```

This does three things:

1. writes the baseline, `.golden-tape/facts.json`: the state everything is compared with from now on,
2. installs a git pre-commit hook,
3. prints the report, ending with **NEEDS A DECISION**: what looks risky *today*.

Go through that list once. Fix what is wrong; record what is on purpose:

```bash
golden-tape intent . routes "POST stripe_bp:/webhook" "Stripe signature checked in the function"
```

Copy the value exactly as the report shows it. Then:

```bash
golden-tape accept .          # if you fixed something, take the fixed state as the baseline
git add .golden-tape
git commit -m "Add golden-tape baseline"
```

Each colleague installs the hook in their own clone with `golden-tape hook .` (git does not share hooks).
CI checks everyone, with or without the hook.

Only for yourself, without adding files to the repo: `golden-tape init --local`.

## Daily use

Nothing, until a commit is stopped. Then there are three answers:

| Situation | Do this |
|---|---|
| It is a mistake | fix it and commit again |
| It is intended and needs a reason (a public route) | `golden-tape intent . routes "GET app:/x" "why"` |
| It is intended and speaks for itself (a new model, a new host) | `golden-tape accept .` |

`accept` rewrites `.golden-tape/facts.json`. Commit that file with your change: the reviewer then sees one clear
line, `+ files.acme-cdn.io`, no matter how large the rest of the diff is. That is the point of keeping the
baseline in git.

In an emergency `git commit --no-verify` skips the hook. CI still checks.

The check reads your working tree, including files that are not staged yet, but not files git ignores.

## GitHub Actions

`.github/workflows/golden-tape.yml`:

```yaml
name: golden-tape
on:
  pull_request:
  schedule:
    - cron: "15 7 * * *"
permissions:
  contents: read
jobs:
  guard:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v7
      - uses: OoneBreath/golden-tape@main
        with:
          command: ${{ github.event_name == 'schedule' && 'live' || 'check' }}
```

- **On a pull request** it compares the code with the committed baseline. Each problem is marked on its line in
  the diff, and the job fails.
- **Once a day** it checks that models and hosts are still alive. By default GitHub mails the person who last
  changed the schedule when that run fails.

To pin the version, replace `@main` with a commit hash.

| Input | Default | Meaning |
|---|---|---|
| `command` | `check` | `check` or `live` |
| `path` | `.` | directory of the repo to check |

Any other CI:

```bash
golden-tape check . --ci
```

`--ci` fails when there is no baseline instead of quietly creating one.

## The checks in detail

| Category | Read from | Blocks when |
|---|---|---|
| `routes` | Flask, FastAPI, Django, Express and Next.js code | a new route is open, or a protected route becomes open |
| `hosts` | `http(s)://` addresses in code, templates and settings | a new external host appears |
| `ai_models` | quoted names: `provider/model` as used by OpenRouter, bare `claude-…`, `gpt-…`, `gemini-…` | a new name appears |
| `env_names` | `os.getenv`, `os.environ`, `process.env`, `import.meta.env`, Dart `fromEnvironment` | the name is missing from `.env.example`, or was removed from it |
| `sensitive_files` | file names: `.env*` (not examples), keys, certificates, keystores, `*.db`, `*.sqlite`, `*.bak`, dumps | such a file appears and git does not ignore it |
| `permissions` | `package.blood`, `workspace.blood` ([Blood](#blood)) | a package, dependency or grant may do more than before |
| `endpoints` | addresses in code, outside comments | never, info only |
| `packages` | `requirements*.txt`, `pyproject.toml`, `package.json`, `pubspec.yaml` | never, info only |
| `public_files` | files under `static/`, `public/`, `www/` | never, info only |

Good to know:

- Moving code is not a change. Line numbers are not part of the baseline.
- Documentation (`.md`, `.rst`, `.txt`) is not read for hosts, models and variables: an example in a README is not
  a dependency. A secret file is still a secret file, wherever it is.
- `localhost`, private networks, `example.com` and names ending in `.example` or `.test` are never dependencies.
- A commented-out line `# PORT=5071` in `.env.example` documents an optional variable.
- Routes on a FastAPI `APIRouter` and in Express carry their file name (`GET app/users.py:/{id}`), because every
  file calls its router `router` and one could hide another.

## When a route counts as protected

golden-tape reads Python with Python's own parser and JavaScript with a small tokenizer, so comments, strings and
multi-line code do not confuse it. It follows imports to see how a router is mounted in another file.

**Flask**

```python
@bp.route("/a")
@login_required                       # protected
def a(): ...

@login_required                       # OPEN: above the route decorator Flask never runs it
@bp.route("/b")
def b(): ...
```

```python
@bp.before_request                    # protects every route of this blueprint in this file,
def gate():                           # because it can turn the caller away
    if not current_user.is_authenticated:
        abort(401)
```

**FastAPI**

```python
CurrentUser = Annotated[User, Depends(get_current_user)]      # may live in another file

@router.get("/a")
def a(user: CurrentUser): ...                                 # protected

@router.get("/b", dependencies=[Depends(require_role("admin"))])
def b(): ...                                                  # protected

@router.get("/c")
def c(user=Depends(get_current_user(required=False))): ...    # OPEN: lets anonymous callers through

app.include_router(admin.router, dependencies=[Depends(verify_token)])   # protects all of admin.router
```

**Express**

```js
router.get('/a', requireAuth, handler);            // protected
router.get('/b', handler);                         // OPEN
router.use(requireAuth);
router.get('/c', handler);                         // protected: comes after router.use
app.use('/admin', requireAuth, adminRouter);       // protects adminRouter in its own file
```

**Django and Django REST framework**

Addresses are followed from the project's `urls.py` through every `include()` and DRF router, so a route reads
`ANY django:/shop/cart/<pk>/`.

```python
path("a/", login_required(views.a))                    # protected, as is @login_required on the view

class B(LoginRequiredMixin, ListView): ...             # protected
class C(ListView, LoginRequiredMixin): ...             # OPEN: after the view class the mixin never runs

class D(APIView):
    permission_classes = [IsAuthenticated]             # protected
class E(APIView):
    permission_classes = [IsAuthenticatedOrReadOnly]   # OPEN: anyone may read
```

`DEFAULT_PERMISSION_CLASSES` and `LoginRequiredMiddleware` in the settings count, the latter not for DRF views,
because it does not run for them. An `include()` of an installed package is one open entry (`/accounts/*`).

**Next.js**

Read are route handlers (`app/**/route.ts`), `pages/api/**` and Server Actions. A Server Action is a public POST
address, even when the page that uses it asks for a login, so each one needs its own check:

```ts
'use server'
export async function remove(id: string) {             // protected
  const session = await auth();
  if (!session?.user) throw new Error('Unauthorized');
  await db.item.delete({ where: { id } });
}

export async function rename(id: string) {             // OPEN: asks, but turns nobody away
  const session = await auth();
  ...
}
```

A wrapper such as `export const GET = withTeam(handler)` is followed into the file that defines it. Middleware
(`middleware.ts`, `proxy.ts`) does not count: which paths it covers is decided while it runs.

**Everywhere:** a check that is the first statement of the function.

```python
def d():
    if not is_admin():
        return jsonify(error="no"), 401            # protected
```

**When in doubt, a route is open.** A false alarm costs you one recorded reason. A route wrongly called safe
would cost you the point of the tool. So these stay open:

- a check further down in the function, or one that covers only some cases (`if not user and not public:`),
- a router that is protected in one place and mounted openly in another,
- the same route defined twice, once without protection.

A check is recognised by its name: `login_required`, `requireAuth`, `get_current_user`, `verify_token`,
`passport.authenticate`, `isAdmin` and similar. Look-alikes such as `get_session` (a database),
`loginLimiter` (a rate limit) or `optionalAuth` do not count.

If your own check has another name, declare it once in [`config.json`](#settings-configjson):
`"auth_names": ["withWorkspace"]`. Only do that for something that turns every anonymous caller away.

## Blood

[Blood](https://blood-lang.org) refuses access that `package.blood` does not grant. What it cannot know is whether the
grant was meant. An agent that hits a refusal can add one word to the manifest; the program then compiles and the
tests pass. golden-tape keeps the grants in the baseline and stops the commit:

```
BLOCK permissions     changed  app > csv — may now use: Net, Process  (package.blood:7)
BLOCK permissions     changed  app > chart — now comes from https://github.com/b/chart (was https://github.com/a/chart)
```

It blocks when a package, a dependency or a transitive `Grant`

- gets another capability, or loses the `caps` line that limited it,
- gets `allow_ffi`, `allow_callbacks` or `trust`,
- links C for the first time, or a new library, archive or linker flag,
- comes from another repository, even with the same capabilities,

and when a manifest cannot be read. Fewer capabilities, a newer tag and a dependency without capabilities are info.
`.blood` files are also read for hosts, models, `Env.var("NAME")` and the addresses of `@http.get(…)` and
`RouterBuilder.add`. Blood has no standard login check, so every address counts as open until you record an intent.

The manifests are read as text: Blood is not needed and nothing from the project is run. Blood is pre-alpha and its
syntax still changes; this was checked with the manifests of 0.0.30. Not seen: what the C code does, and capabilities
used through `std.Unsafe`.

## Rewriting a program: port

An agent rewrites your app in another language. It compiles and the new tests pass. Is it still the same app?

```bash
golden-tape port ../shop-flask ../shop-blood
golden-tape port . . --rev main          # the same repo, before and after
```

```
golden-tape port: still there: routes 2 of 4, env_names 1 of 2, hosts 1 of 1
  LOST  env_names  LOG_LEVEL — the new program never reads it; was in app/shop.py:5
  LOST  routes     POST /shop/refund — was in app/shop.py:16
  LOOK  login      GET /shop/orders/export — the old one asked for a login; logins in Blood cannot be seen, check src/shop.blood:5
  LOOK  routes     GET /shop/health — the address is written in src/shop.blood:15, but golden-tape cannot tell that it is answered there
  NEW   hosts      stats.tracker-co.io — the old program never called it: src/shop.blood:13
  NEW   routes     GET /shop/debug — not in the old program, open to anyone: src/shop.blood:7
```

`/orders/<int:id>`, `/orders/:id` and `/orders/{id}` count as the same address, and the prefix a Flask blueprint or a
FastAPI or Express router is mounted under is added. Settle a line by fixing it or with an intent in the new program.
Exit code 1 while something is open. It works between all languages whose routes golden-tape reads.

It compares what the programs expose and need. **It does not show that they compute the same results**; that takes
tests that run against both.

## Only a person may accept

A coding agent that is stopped can run `golden-tape accept` itself and carry on. If you do not want that, commit this
in `.golden-tape/config.json`:

```json
{"approval": "person"}
```

- `accept` takes blocking changes only after a typed *yes* in a terminal.
- The agent can ask: `golden-tape ask . "the export needs it"`. You get a message that says in plain words what would
  be allowed, with a code. Pass the code on to say yes; do nothing to say no. It works once, for exactly those changes,
  for 24 hours.
- You choose how you are asked, in `golden-tape init` or later with `golden-tape notify`: in the terminal, by mail (the
  `alert` settings under [Liveness](#liveness-is-everything-you-depend-on-still-there)) or with a command of your own,
  for Telegram, Slack or ntfy. The command gets the question and the code on stdin.
- Every yes is a line in `.golden-tape/approvals.md`: when, what, why and how.
- `check` compares with the committed baseline, intents and settings. Editing those files, or switching the setting
  off, is itself a question for a person.
- What does not block needs nobody.

**This alone does not stop an agent that wants to cheat.** It works in your account, so it can forge a line in the
journal or use `--no-verify`. Deciding somewhere it cannot reach takes GitHub:

1. Let the agent work under its own GitHub account, without admin rights. GitHub does not let authors approve their own
   pull requests, so that leaves the yes to you.
2. Add `.github/CODEOWNERS`:
   ```
   /.golden-tape/ @your-login
   /.github/      @your-login
   ```
3. Protect the main branch: require a pull request, a review from code owners, dismissal of old approvals after a new
   push, and the golden-tape check.

On a pull request the action compares with the target branch, not with the files the pull request brings along.

## Decisions: intents.md

`.golden-tape/intents.md` is plain Markdown. Edit it by hand or with `golden-tape intent`:

```markdown
## routes
- GET app:/products — public catalogue
- POST stripe_bp:/webhook — Stripe signature checked in the function

## env_names
- FLASK_DEBUG — local development only
```

A change with a recorded reason no longer blocks and is shown as info, together with the reason. In time this
file becomes the answer to "why is this open?".

A value may contain `*`. For an internal tool that sits behind a password in the reverse proxy:

```markdown
## routes
- * — whole app behind the proxy's basic auth
```

New routes then no longer block in this repo. Remove the line before you change the proxy.

## Settings: config.json

Optional: `.golden-tape/config.json`.

```json
{
  "ignore_paths": ["docs/*", "examples/*"],
  "gates_off": ["env_names"],
  "ignore_hosts": ["internal.example.net"],
  "auth_names": ["withWorkspace"]
}
```

| Key | Meaning |
|---|---|
| `ignore_paths` | files not to read at all; `*` also matches `/`, so `docs/*` covers everything below |
| `gates_off` | still reported, never blocking: `ai_models`, `hosts`, `routes`, `sensitive_files`, `env_names` |
| `ignore_hosts` | hosts that `live` does not contact |
| `auth_names` | your own login checks (decorators, middleware, wrappers, permission classes) whose name does not say so |

A misspelled key is an error, not a check that silently stopped working.

## Liveness: is everything you depend on still there

Code can break without a commit: a model is retired, an API moves. `golden-tape live .` checks:

- **Hosts** your code calls must answer over HTTPS. Any status below 500 is alive (401 means someone is home).
- **`provider/model`** names must be on OpenRouter's public list.
- **`claude-…`** names are looked up in Anthropic's public model status table. *Deprecated* is already a problem,
  with the retirement date, so you hear about it before it fails.
- Other bare names (`gpt-…`, `gemini-…`) are listed as not checked.

```
PROBLEMS
  [DEAD] host files.acme-cdn.io — [Errno -2] Name or service not known
      used in shop app/main.py:25

checked 2 alive, 1 dead at 2026-12-23T21:36:02Z
```

If a list cannot be read, the result is *unknown*, never *dead*: an outage elsewhere is not your alarm.

**Several repos from one server.** Create `~/.golden-tape/config.json`:

```json
{
  "repos": ["~/app-one", "~/app-two"],
  "ignore_hosts": [],
  "alert": {"method": "smtp-env", "env_file": "~/app-one/.env"}
}
```

and a cron line:

```
15 7 * * * golden-tape live --alert >> ~/.golden-tape/cron.log 2>&1
```

Cron has a short `PATH`; use the full path that `which golden-tape` prints. Mail is sent only when something
breaks or recovers, plus a reminder every 72 hours while a problem lasts. A repo in the list that no longer
exists is a problem too. The `.env` named there provides `MAIL_SERVER`, `MAIL_PORT`, `MAIL_USERNAME`,
`MAIL_PASSWORD`, `ADMIN_EMAIL` and optionally `MAIL_FROM`. Try it with `golden-tape live --test-alert`.

## Command reference

| Command | What it does |
|---|---|
| `init [repo] [--local]` | baseline, pre-commit hook, first report. Keeps an existing baseline |
| `check <repo> [--ci] [--base REV] [--rev REV] [--baseline FILE]` | compare with the baseline |
| `accept <repo> [--code CODE]` | make the current state the baseline |
| `ask <repo> <reason>` | mail the open questions to a person ([approval](#only-a-person-may-accept)) |
| `notify` | choose how you want to be asked: terminal, mail or your own command |
| `port <old> <new> [--rev REV] [--all]` | what a rewrite lost and what it added |
| `explain <repo>` | describe the app in plain words, list what needs a decision. Changes nothing |
| `intent <repo> <category> <value> <reason>` | record that something is on purpose |
| `live [repo ...] [--alert] [--test-alert]` | are models and hosts still alive |
| `scan <repo> [--rev REV] [-o FILE] [--summary]` | all facts with `file:line` as JSON |
| `hook <repo>` | only install the pre-commit hook |

| Exit code | `check` | `live` |
|---|---|---|
| 0 | nothing blocking | everything alive |
| 1 | blocked | at least one problem |
| 2 | could not check: no baseline with `--ci`, bad config, no such directory | no repos given, bad config |

`scan --rev` reads any git revision without checking it out. Useful for "since when do we call this host?":

```bash
golden-tape scan . --rev v1.4.0 -o then.json
```

## Privacy and security

- **Values of secrets are never stored.** Only names of environment variables are kept. Real `.env` files are
  never opened, and values in `.env.example` are dropped. A test enforces this.
- Your code is read, never run or imported.
- `init`, `check`, `accept`, `explain`, `intent`, `port` and `scan` make no network connections. `ask` sends one message the way you chose. `live` contacts the hosts
  your code calls, OpenRouter's model list and Anthropic's model status page. There is no telemetry.
- The baseline contains route addresses, host names and variable names. In a public repo those are public anyway;
  otherwise treat it like your source code.

## Limits

- golden-tape sees *that* a login check is there, not whether it works, and not whether the user may see *this*
  record. It does not replace tests, a review or a security audit.
- It does not look for passwords or keys inside code. Use a secret scanner such as gitleaks for that.
- Express routers mounted in a loop or built by a factory show up as open. So do FastAPI routes whose dependency
  itself depends on the login check, and protection through ASGI middleware.
- Django: permissions decided while the app runs (`get_permissions()`) and addresses built in a loop show up as open.
- Next.js: pages are not listed, only addresses that answer requests by themselves.
- Routes of Fastify, NestJS, Rails and others are not read. The other checks (secret files,
  hosts, models, environment variables) work there too.
- Addresses and model names put together at run time are not seen.

- `port` finds lost addresses, settings and hosts, not wrong results. In Blood it reads `@http.…` and `RouterBuilder.add`;
  an address answered by hand-written code is a LOOK, and logins are not seen.

## Questions and problems

**After updating to 0.5 a Django or Next.js project is blocked.** Older versions did not read those routes. Run
`golden-tape explain .`, look at the open ones, then `golden-tape accept .` once.

**A protected route is reported as open.** Either the check has an unusual name or it sits somewhere golden-tape does
not follow. For your own check, add its name to `auth_names`. For a single route, record it: `golden-tape intent . routes "<value>" "checked by our gateway"`. If the pattern is common,
please open an issue with a short example.

**I already have a pre-commit hook (husky, pre-commit, my own).** golden-tape does not touch it and tells you so. Add
`golden-tape check .` to your hook. `core.hooksPath` and linked worktrees are respected.

**Two branches both changed the baseline.** Merge the code first, then run `golden-tape accept .` and read what it
lists before you commit.

**The report shows "Could not read routes in …".** That Python file has a syntax error, or uses syntax newer than the
Python that runs golden-tape. Install golden-tape with a newer Python.

**How do I remove it?** Delete `.golden-tape/`, `.git/hooks/pre-commit` and the workflow file, then
`pipx uninstall golden-tape`.

## How it works

```mermaid
flowchart LR
  code[Your repo] --> scan[scan: facts]
  scan --> diff{compare}
  base[facts.json<br>baseline] --> diff
  intents[intents.md<br>decisions] --> diff
  diff -->|nothing risky| ok[commit goes through]
  diff -->|risky change| stop[BLOCK with file and line]
  stop -->|fix| code
  stop -->|intent or accept| base
```

| File | Role |
|---|---|
| `golden_tape/scan.py` | reads the files and collects facts |
| `golden_tape/routes.py` | routes and their protection: Flask, FastAPI, Express |
| `golden_tape/django.py` | the same for Django and Django REST framework |
| `golden_tape/nextjs.py` | the same for Next.js |
| `golden_tape/check.py` | compares with the baseline, decides what blocks |
| `golden_tape/intents.py` | recorded decisions, the plain-words report |
| `golden_tape/live.py` | liveness of models and hosts, mail alerts |
| `golden_tape/config.py` | per-repo settings |
| `action.yml` | the GitHub Action |

## Development

```bash
git clone https://github.com/OoneBreath/golden-tape
cd golden-tape
python3 -m unittest -v
```

No dependencies, also not for the tests. golden-tape guards its own repo, in CI too.

Bug reports are most useful with a few lines of code and what you expected: open or protected. A route wrongly
reported as **protected** is the most serious kind of bug here. Changes to `routes.py` need a test for both sides:
the pattern that protects and its look-alike that does not.

## License

[MIT](LICENSE)
