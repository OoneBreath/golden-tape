# golden-tape

A build guard for web apps. It keeps a small list of facts your code depends on (AI models, external
hosts, routes and their protection, environment variables, packages) and stops a commit or a pull request
that would silently break or expose something.

Python 3.11+, standard library only. Nothing leaves your machine except the liveness checks you run
yourself. Early version.

The name: a golden tape is the reference recording every later copy is compared with.

**What it catches**

- a route someone added without a login, or a route that lost its login,
- a call to a host nobody approved,
- an AI model that is new, retired or about to be retired,
- a `.env` copy, key, database or backup about to be committed,
- an environment variable the code needs but `.env.example` does not mention, so the next deploy fails.

## Start

```bash
pipx install git+https://github.com/OoneBreath/golden-tape
cd your-repo
golden-tape init
git add .golden-tape && git commit -m "Add golden-tape baseline"
```

`init` writes the baseline, installs a pre-commit hook and prints what your app depends on, ending with
**NEEDS A DECISION**: things that look risky today. Fix each one, or record that it is on purpose:

```bash
golden-tape intent . routes "POST stripe_bp:/webhook" "Stripe signature checked in the function"
```

From then on a risky change is stopped:

```
BLOCK routes          added    GET app:/export — new route without auth  (app/routes.py:41)
```

Intended? `golden-tape accept .` makes the current state the new baseline. The change to
`.golden-tape/facts.json` then shows up in code review, where someone else can see it too.
Skip the hook once with `git commit --no-verify`; CI still checks.

`init --local` keeps `.golden-tape/` out of git, for using it alone.

## GitHub Actions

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

On pull requests it compares the code with the committed baseline and marks each problem on its line.
Once a day it checks that models and hosts are still alive; GitHub mails you when that run fails.

## Commands

| Command | What it does |
|---|---|
| `init [repo] [--local]` | baseline, pre-commit hook, first report |
| `check <repo> [--ci]` | compare with the baseline; exit 1 = blocked, 2 = could not check |
| `accept <repo>` | make the current state the baseline |
| `explain <repo>` | describe the app in plain words and list what needs a decision |
| `intent <repo> <category> <value> <reason>` | record that something is on purpose |
| `live [repo ...]` | are the AI models and hosts still alive |
| `scan <repo> [--rev REV] [-o FILE]` | all facts with `file:line`, as JSON |
| `hook <repo>` | only install the pre-commit hook (never overwrites someone else's) |

## Files in `.golden-tape/`

- `facts.json`: the baseline. No timestamps or line numbers, so it changes only when a fact does.
- `intents.md`: decisions, one per line: `- <value> — <reason>` under `## <category>`. A value may contain
  `*`, e.g. `- * — whole app behind the proxy's password`. New routes then no longer block, so remove
  that line if the proxy rule ever changes.
- `config.json` (optional):

```json
{
  "ignore_paths": ["docs/*", "examples/*"],
  "gates_off": ["env_names"],
  "ignore_hosts": ["internal.example.net"]
}
```

`gates_off` takes `ai_models`, `hosts`, `routes`, `sensitive_files`, `env_names`: still reported, never
blocking. A typo in this file is an error, not a silently disabled check.

## What it reads

| Category | Source |
|---|---|
| `ai_models` | string literals `provider/model` (OpenRouter style), bare `claude-…`, `gpt-…`, `gemini-…` |
| `hosts`, `endpoints` | `http(s)://` URLs; endpoints are the ones in code, outside comments |
| `env_names` | `os.getenv`, `os.environ`, `process.env`, `import.meta.env`, Dart `fromEnvironment`, `.env.example` |
| `routes` | Flask, FastAPI and Express routes, and what protects each one |
| `packages` | `requirements*.txt`, `pyproject.toml`, `package.json`, `pubspec.yaml` |
| `public_files` | files under `static/`, `public/`, `www/` |
| `sensitive_files` | `.env*` (not examples), keys, certificates, keystores, databases, backups, dumps |

### When a route counts as protected

| Framework | Recognised |
|---|---|
| Flask | a decorator below the route (`@login_required`), a blueprint `before_request` that can reject |
| FastAPI | `Depends(...)` / `Security(...)` in parameters, `Annotated` types and their aliases (also from another file), `dependencies=[...]` on the route, router, app or `include_router` |
| Express | middleware on the route, `router.use(...)` before it, `.route().all(...)`, middleware where the router is mounted, also in another file |
| all | a check that is the first statement: `if not allowed():` followed by a 401/403 |

When in doubt a route is **open**. These do not count: a login decorator above the route decorator (Flask never
runs it for the request), a check that lets anonymous callers through (`required=False`, `auto_error=False`,
`optional`), a check further down in the function, a router that is protected in one place and mounted openly
in another.

**Secrets are never stored.** Only names of environment variables are kept, real `.env` files are never
opened, and values in `.env.example` are dropped. A test enforces this.

## Limits

- It reads text, it does not run your code. A protected route can show up as open: record an intent.
- A decorator is recognised by its name. golden-tape sees that a login check is there, not that it works.
- Express routers mounted in a loop or built by a factory show up as open. So do FastAPI dependencies whose
  own dependency does the login check, and ASGI middleware.
- Django, Next.js, Fastify, NestJS and Rails routes are not read. The other checks (secrets, hosts, models,
  environment variables) work for them too.
- It complements security scanners and tests; it does not replace them.

## Liveness

- `provider/model` must be on the public OpenRouter list.
- `claude-…` is looked up in Anthropic's public model status table: retired, about to be retired (with the
  date) and unknown names are problems. Other bare names are not checked.
- Hosts must answer HTTPS; any status below 500 is alive. If a list can't be read, the result is
  "unknown", never "dead".

To watch several repos from one server, list them in `~/.golden-tape/config.json` and run
`golden-tape live --alert` from cron. Mail goes out only when something breaks or recovers, with a reminder
every 72 hours:

```json
{
  "repos": ["~/app-one", "~/app-two"],
  "ignore_hosts": [],
  "alert": {"method": "smtp-env", "env_file": "~/app-one/.env"}
}
```

That `.env` provides `MAIL_SERVER`, `MAIL_PORT`, `MAIL_USERNAME`, `MAIL_PASSWORD` and `ADMIN_EMAIL`.

## Tests

```bash
python3 -m unittest -v
```

## License

MIT
