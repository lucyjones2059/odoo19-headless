# AGENTS.md — Odoo 19 workspace (backend/frontend split)

Guidance for any agent working in this repo. Verified 2026-12-15.

## ⚠️ Git state — read first

- Branch `master` has 1 commit (`cb8d7bf`: frontend + `.gitignore` +
  `AGENTS.md`). `backend/` is still untracked, so git cannot recover
  backend files until it is committed; frontend files are restorable via
  `git restore frontend/...`.
- Before editing a file you care about: check `git status`, and either
  make a backup copy (`cp file file.bak`) or make a commit first.
- Root `.gitignore` excludes `venv/`, logs, sessions, caches and generated
  dumps, but **not** `backend/` or `frontend/` (the two Odoo trees, ~14 MB
  and ~49 MB after the 2026-12-15 cleanups, excluding regenerated caches).

## Layout

The original single Odoo 19 tree was split into two working copies:

```
/home/kiserp/workspace/odoo19-headless/  <- workspace root, git repo
├── backend/                          <- port 8069, owns the database
│   ├── console.conf                  http_port=8069, db_list=True
│   ├── .env                          gitignored: PG*, ODOO_ADMIN_PASSWD, FRONTEND_API_SECRET
│   ├── odoo/                         trimmed Odoo 19 server tree (~14 MB):
│   │                                 framework Python + installed addons'
│   │                                 Python/data/views/security/static.
│   │                                 i18n/tests/test_* removed 2026-12-15
│   │                                 (restore from upstream 19.0 if needed —
│   │                                 see "Known limitations" below)
│   │   └── odoo-bin                  entry point (run from backend/)
│   ├── addons/                       custom addons (on addons_path)
│   │   ├── frontend_api/
│   │   └── simple_task/
│   └── theme_addons/                 MuK web theme (on addons_path, customized
│                                     2026-12-15: muk_web_chatter deleted [needs
│                                     mail], muk_web_refresh bus-stripped [manual/
│                                     timer refresh only, no bus/base_automation];
│                                     6 muk modules installed; pristine pre-customization
│                                     tarball no longer exists — see todo #9)
├── frontend/                         <- port 9090, no database
│   ├── console.conf                  http_port=9090, db_list=False
│   ├── .env                          gitignored: FRONTEND_API_SECRET, ODOO_BACKEND_URL
│   ├── frontend_proxy.py        static locally, API proxied to 8069
│   ├── _vendor/                      vendored JS transpiler (todo #14)
│   ├── odoo/                         trimmed addons tree — UI only (~44 MB,
│   │                                 no Odoo framework since #14): manifests +
│   │                                 static for web/base/rpc/... (frozen, #15)
│   │                                 i18n/tests/data and the duplicate package
│   │                                 base were removed 2026-12-15 (restore from
│   │                                 upstream 19.0 if needed — see below)
│   ├── scripts/smoke_test.sh         e2e smoke test (both services up)
│   ├── scripts/browser_check/        headless-Chromium browser checklist (todo #10)
│   ├── sessions/                     frontend session files (generated)
│   ├── static_sync/                  generated on proxy boot
│   └── .cache/boot-data.json         generated on proxy boot
├── venv/odoo-core/                   Python venv — backend (8069); full dep set
├── venv/odoo-client/                 Python venv — frontend (9090); trimmed dep set
└── AGENTS.md / .gitignore            this file / root ignore rules
    plan.md, todo.md, issues.md       working notes (untracked)
    odoo_client.json                  generated client dump (gitignored)
    backend.log, frontend.log         service logs (gitignored)
```

## Known limitations (accepted decisions)

- **en_US only (todo #8, decided 2026-12-15).** `i18n/` and `tests/` were
  trimmed from both Odoo trees, and only `en_US` is active in the DB
  (`en_US` needs no translation files). Activating another language or
  running `odoo-bin --test-*` on upstream addon tests first requires
  restoring those folders **from upstream Odoo 19.0** (`github.com/odoo/odoo`,
  branch `19.0`; the `/tmp/opencode/*backup*.tar.gz` pre-cleanup tarballs
  no longer exist): restore `i18n/<lang>.po` for installed addons only
  (backend `odoo/odoo/addons/base`, `odoo/addons/*`; frontend equivalents),
  then activate the language. See todo #15 for generating trimmed trees by
  script with a refs/assets audit — manual trimming broke startup twice on
  2026-12-15 (dangling `ir.module.category` records; Bootstrap `js/dist/`
  swallowed by the root `.gitignore` `dist/` rule).
- **No realtime (todo #5, decided 2026-12-15).** The bus (and `mail`) were
  removed from both tiers by choice — the frontend proxy also refuses to
  sync `bus` (`DENY_SYNC_MODULES`). There are no push notifications,
  presence, or realtime discuss updates, and modules depending on
  `mail`/`bus` (e.g. Sale via `mail → bus`) are out of scope until/unless
  bus is reintroduced as a data-only backend service.
- **Restart 9090 after module installs (todo #7, decided 2026-12-15).**
  Static sync and boot-data are fetched only at frontend startup
  (manifest/bundle caches are in-process), so after installing or
  upgrading a module on 8069, restart the 9090 frontend (see
  Start/stop above) for its assets to sync. Hot sync (polling
  `registry_hash` and invalidating caches) is deferred until installs
  become frequent.
- **Dynamic assets not synced (todo #12, deferred 2026-12-15).** The
  frontend bundler builds bundles from disk files only; `ir.asset` /
  `ir.attachment` dynamic assets (e.g. customized MuK colors saved via
  Settings) are invisible to it — saving theme colors is currently a
  visual no-op. Trigger to implement substitution in the bundler +
  `/api/assets` content delivery: the first dynamic asset exists
  (`ir_asset` count > 0; boot-data `assets_count`, currently 0).
- **Hardcoded webclient shell (todo #13, deferred 2026-12-15).**
  Backend QWeb `webclient_bootstrap` extensions are bypassed by the
  proxy's HTML shell (only the `sidebar_type` body class is injected
  from `session_info`). Known cosmetic gaps: MuK `theme-color`
  override, dark-mode bundle selection, `browser_cache_secret`,
  `?debug=` mode. Trigger to generalize (data-driven shell first,
  rendered fragments if markup is needed): dark mode actually used, a
  module shipping a bootstrap extension beyond body-class/theme-color,
  or a `?debug=` workflow need.
- **Data contract pinned: stock RPC (todo #6, decided 2026-12-15).**
  No versioned `/api/v1` will be built. The frontend↔backend contract
  is stock Odoo RPC (`call_kw` semantics, domains/contexts,
  `session_info`, view archs/loads, menus, binary/image/content/report
  routes) on Odoo 19.0 both sides; custom `/api/*` covers only
  auth/boot-data/session-validation/static-sync/CSRF issuance.
  Breaking changes go through boot-data `protocol_version` bumps
  (#11). Smoke + browser-check harnesses are the coverage baseline.
- **File-backed frontend sessions (todo #16, deferred 2026-12-15).**
  The frontend mirrors backend sessions in `frontend/sessions/` files
  and re-validates per request — accepted for single-host use.
  Stateless signed tokens (frontend-validatable, backend-down read-only
  shell) deferred until triggered by: frontend on another
  machine/instance, multiple frontend replicas, or backend-down
  degradation becoming a real requirement.
- **Frozen frontend tree, no Odoo updates (todo #15, closed
  2026-12-15).** We do not follow upstream Odoo updates: `frontend/`
  (its Odoo framework copy was removed under #14; addon trees remain)
  is a frozen, git-tracked snapshot — git is the source of
  truth, no tree-generation script exists or is needed. Revisit only
  if the no-update policy changes. Frontend/backend separation is
  maintained as-is (frontend owns its assets; backend serves data).

## Environment

| Item | Value |
|---|---|
| Workspace root | `/home/kiserp/workspace/odoo19-headless` |
| Python venv | `./venv/odoo-core` (backend, 8069; full dep set) + `./venv/odoo-client` (frontend, 9090; trimmed dep set: Werkzeug, MarkupSafe, lxml, libsass, rjsmin — since #14 the frontend needs no Odoo framework). Pinned deps: `backend/requirements.txt` (56), `frontend/requirements.txt` (5). Unused packages (gevent stack, ldap, iot, ofxparse…) were removed 2026-12-15 |
| Venv python | backend: `/home/kiserp/workspace/odoo19-headless/venv/odoo-core/bin/python3` · frontend: `/home/kiserp/workspace/odoo19-headless/venv/odoo-client/bin/python3` |
| PostgreSQL | `127.0.0.1:5432` (stays up independently) |
| DB user / password | via `PGUSER`/`PGPASSWORD` in `backend/.env` (gitignored, local dev only) |
| Database | `odoo19_backend` |
| Admin password | via `ODOO_ADMIN_PASSWD` in `backend/.env` (gitignored, local dev only) |
| Backend | port **8069**, `backend/console.conf` |
| Frontend | port **9090**, `frontend/console.conf` + `frontend_proxy.py` |
| Web UI entry point | `http://127.0.0.1:9090/web` (use 9090, not 8069) |
| Login (smoke test) | `admin` / `123`, db `odoo19_backend` |

> ⚠️ The `console.conf` files contain local-dev credentials. Do not push
> them to a public remote as-is.

> ⚠️ `.env` is now split per service — `backend/.env` (PG*, `ODOO_ADMIN_PASSWD`,
> `FRONTEND_API_SECRET`) and `frontend/.env` (`FRONTEND_API_SECRET`,
> `ODOO_BACKEND_URL`). Source each from its own service folder before
> launching. `FRONTEND_API_SECRET` must match on both sides or the frontend
>↔backend auth gate returns 403.

> ⚠️ Venv path trap: backend uses `venv/odoo-core`, frontend uses
> `venv/odoo-client` — **not** `venv/odoo19` / `venv/frontend19`.

## Deploy (first-time setup)

Prereqs: Python 3.12, PostgreSQL reachable (default `127.0.0.1:5432`),
`wkhtmltopdf` on PATH (PDF reports). Network only needed for pip installs
(and the optional Playwright browser download for `browser_check`).

**1. Virtualenvs** (skip creation if they already exist):

```bash
cd /home/kiserp/workspace/odoo19-headless
python3 -m venv venv/odoo-core && venv/odoo-core/bin/pip install -r backend/requirements.txt
python3 -m venv venv/odoo-client && venv/odoo-client/bin/pip install -r frontend/requirements.txt
```

**2. Secrets/settings** — two gitignored `.env` files, one per service,
sourced from each service's own folder before launching (see Start below):

```bash
# backend/.env: PGUSER/PGHOST/PGPORT/PGPASSWORD, ODOO_ADMIN_PASSWD, FRONTEND_API_SECRET
cp backend/.env.example backend/.env && chmod 600 backend/.env   # if an example exists; otherwise create manually
# frontend/.env: FRONTEND_API_SECRET (same value as backend), ODOO_BACKEND_URL
cp frontend/.env.example frontend/.env && chmod 600 frontend/.env  # if an example exists; otherwise create manually
```

**3. Database (first deploy only).** Ensure the PG role exists (with
`CREATEDB`, or pre-create DB `odoo19_backend` owned by it), then initialize
from a `.env`-sourced shell:

```bash
cd /home/kiserp/workspace/odoo19-headless/backend
set -a; source .env; set +a
/home/kiserp/workspace/odoo19-headless/venv/odoo-core/bin/python3 ./odoo/odoo-bin \
  -c console.conf -d odoo19_backend \
  -i base,web,frontend_api,simple_task,muk_web_theme --stop-after-init
# fresh DB admin user defaults to admin/admin — set your local login
# (smoke test expects admin/123):
printf "env['res.users'].search([('login','=','admin')]).write({'password':'123'})\nenv.cr.commit()\n" \
  | /home/kiserp/workspace/odoo19-headless/venv/odoo-core/bin/python3 \
      ./odoo/odoo-bin shell -c console.conf -d odoo19_backend
```

**4. Start both services** (next section), then verify:
`http://127.0.0.1:9090/health` shows `"protocol_version": 1`, and
`bash frontend/scripts/smoke_test.sh` passes 11/11. Optional full UI
check: `cd frontend/scripts/browser_check && npm install && npx playwright install chromium && node browser_check.mjs`.

**Split-host deployment:** same steps per machine. Backend host `backend/.env`
carries the `PG*`/`ODOO_ADMIN_PASSWD`/`FRONTEND_API_SECRET` keys; frontend
host `frontend/.env` carries only `FRONTEND_API_SECRET` (same value!) +
`ODOO_BACKEND_URL=http://<backend-host>:8069`. Restrict 8069 ingress to
the frontend host (firewall/security group). Rotate secrets by editing
`.env` on both hosts and restarting both.

## Start / stop / logs

Run each service **from its own folder** — `console.conf` uses relative
paths (`./addons`, `./odoo/addons`), so cwd matters.

```bash
# activate venv (optional; commands below use the venv python directly)

# ---- Backend (8069) — source backend/.env from backend/ ----
cd /home/kiserp/workspace/odoo19-headless/backend
set -a; source .env; set +a
nohup /home/kiserp/workspace/odoo19-headless/venv/odoo-core/bin/python3 \
  ./odoo/odoo-bin -c console.conf -d odoo19_backend \
  > /home/kiserp/workspace/odoo19-headless/backend.log 2>&1 &

# ---- Frontend (9090) — start after backend is listening ----
# source frontend/.env from frontend/ (separate shell; each service loads its own .env)
cd /home/kiserp/workspace/odoo19-headless/frontend
set -a; source .env; set +a
nohup /home/kiserp/workspace/odoo19-headless/venv/odoo-client/bin/python3 \
  frontend_proxy.py -c console.conf \
  > /home/kiserp/workspace/odoo19-headless/frontend.log 2>&1 &
```

Stop:

```bash
# by PID (find with: ss -tlnp | grep -E '8069|9090')
kill <backend-pid> <frontend-pid>
# or by port:
fuser -k 8069/tcp   # backend
fuser -k 9090/tcp   # frontend
```

Check state:

```bash
ss -tlnp | grep -E '8069|9090'          # listening?
tail -f /home/kiserp/workspace/odoo19-headless/backend.log
tail -f /home/kiserp/workspace/odoo19-headless/frontend.log
bash frontend/scripts/smoke_test.sh     # needs both services up
```

Odoo shell (backend):

```bash
# note: `shell` is a subcommand and comes FIRST (not after -d)
cd /home/kiserp/workspace/odoo19-headless/backend
set -a; source .env; set +a
/home/kiserp/workspace/odoo19-headless/venv/odoo-core/bin/python3 \
  ./odoo/odoo-bin shell -c console.conf -d odoo19_backend
```

## Frontend ↔ backend communication

- Browser → **9090** (`frontend_proxy.py`):
  - `/web/static/*` served locally from `frontend/odoo/addons/web/static`
  - allow-listed data routes proxied to the backend (see bullet below)
    (`ODOO_BACKEND_URL` from `.env`, default `http://127.0.0.1:8069`;
    `FRONTEND_API_SECRET` env also required. Frontend config intentionally
    has no `db_*` settings — it has no database)
  - no `-d` database needed; sessions/data live on the backend
  - on boot it fetches boot data from the backend and syncs static files
    into `frontend/static_sync/` + `frontend/.cache/boot-data.json`
    (boot-data carries `protocol_version`; frontend refuses to start on
    mismatch — deploy matching tiers, todo #11)
  - proxies **only allow-listed data routes** to 8069
    (`PROXY_ALLOW_PREFIXES`/`PROXY_ALLOW_EXACT` in `frontend_proxy.py`,
    todo #4); everything else is denied 404. New backend routes are
    denied by default — allow-list them deliberately.
  - backend data routes additionally require the `X-Frontend-Secret`
    header (todo #3, enforced in `frontend_api`'s `ir.http` hook;
    proxy injects it on every forwarded request). Direct RPC to 8069
    is intentionally rejected — use 9090 or `odoo-bin shell`.
- Backend (8069) is a stock Odoo server: the web client talks JSON-RPC 2.0
  over HTTP POST, e.g. `POST /web/dataset/call_kw/<model>/<method>` handled
  by `odoo/service/model.py:call_kw`, routes in `backend/odoo/addons/web/controllers/`.
- Access the UI via 9090; hit 8069 directly only for backend debugging.

## Where to edit what

| Change | Edit in |
|---|---|
| Business logic / Python models | `backend/odoo/odoo/...` (upstream copy) or preferably a custom addon in `backend/addons/<module>/` (`frontend_api`, `simple_task`) |
| Backend addons path | `backend/console.conf`: `addons_path = ./addons,./odoo/addons` |
| Frontend JS / OWL / static assets | `frontend/odoo/addons/web/static/...` (served locally by the proxy) |
| Proxy behaviour | `frontend/frontend_proxy.py` |
| Ports / DB settings | `backend/console.conf`, `frontend/console.conf` (restart that service after) |

There are **two full Odoo copies** (`backend/odoo/` and `frontend/odoo/`).
Do not assume a fix in one tree appears in the other — check which service
serves the asset/behaviour before editing, and restart the affected service
afterwards (Python changes need a backend restart; proxy changes need a
frontend restart).

## Conventions for agents

1. Check `git status` before editing; there is no commit history yet.
2. Never edit `venv/odoo-core/` or `venv/odoo-client/` or generated dirs
   (`frontend/sessions/`, `frontend/.cache/`, `frontend/static_sync/`,
   `*.log`, `odoo_client.json`).
3. Keep commands' cwd and relative paths as documented above.
4. After restarting services, verify with `ss -tlnp` + log tails, and run
   `frontend/scripts/smoke_test.sh` when both are up.
5. Do not commit secrets to a public remote; the credentials above are
   local-dev only.
