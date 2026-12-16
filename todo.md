# TODO — remaining work (consolidated 2026-12-15, numbered)

> Single numbered list of unfinished items, to work through in order
> (dependencies noted per item). Consolidated from `issues.md`, `plan.md`,
> the old phase-based `todo.md`, and the former §5 separation roadmap —
> duplicates between those sections are merged into single items below.
> Pre-consolidation copies: `/tmp/opencode/docs-backup-20261215/`.
> Operations (start/stop/logs) are documented in `AGENTS.md`, not repeated here.
>
> **Done already (not listed below):** frontend/backend split via proxy-side
> assembly (Option 3 — no fake registry), 9090 boots without `-d`, local
> login + file sessions, locally generated bundles, backend `web/static/`
> removed, startup static-sync, smoke test 11/11, frontend cleanup
> (331 MB → 49 MB), backend cleanup (191 MB → ~14 MB), `AGENTS.md` + root
> `.gitignore`, unused `odoo19_frontend` DB dropped, git remote
> (`origin` → `github.com:lucyjones2059/odoo19`) configured and pushed
> (`main` in sync). Both tiers share the existing setup as-is otherwise.

---

## Hardening — before any non-local exposure

- [x] **1. Fail-closed `FRONTEND_API_SECRET`** — **Done 2026-12-15.**
      Hardcoded default `odoo19-frontend-dev-secret` removed from both
      sides (`frontend/frontend_proxy.py`, `frontend_api` `api.py`,
      including the `frontend_api.secret` DB fallback): frontend exits
      at startup when unset, backend `/api/*` returns 403. Secret (and
      `PGPASSWORD`/`ODOO_ADMIN_PASSWD`/`PGUSER`/`PGHOST`/`PGPORT`/
      `ODOO_BACKEND_URL`, removed from tracked `console.conf` files)
      now live in the gitignored workspace `.env`, sourced into the
      launching shell (`set -a; source .env; set +a` — see
      `.env.example` + `AGENTS.md`); both services inherit it at launch.
      Rotation: edit `.env`, restart both. Verified: unset → frontend
      refuses to start; wrong/no secret → 403, correct → 200; smoke
      11/11. Note: old DB/admin passwords remain in git history — rotate
      `PGPASSWORD`/`ODOO_ADMIN_PASSWD` when convenient.

- [x] **2. Stop shipping `database.secret` in `/api/boot-data`** —
      **Done 2026-12-15.** Boot-data no longer returns any
      `ir.config_parameter` values (no `config` key; `registry_hash` now
      hashes module names only), so the frontend boot cache no longer
      holds `database.secret` at rest. Backend mints CSRF tokens itself
      (`frontend_api` `_mint_csrf_token`, mirroring `odoo.http`):
      `/api/authenticate` and `/api/session/validate` return
      `csrf_token`; the frontend stores it in its session file at login,
      refreshes it via validate when missing/expired
      (`_backend_sid`), and injects the stored token into the webclient
      shell. The frontend's own login-form CSRF now keys off
      `FRONTEND_API_SECRET` only. Verified: boot-data response/cache
      contain no `database.secret`; wrong secret still 403; missing and
      expired stored tokens refresh on page load; backend accepts the
      minted token on a CSRF-protected route (400 wrong → 303 correct);
      smoke 11/11.

- [x] **3. Service identity for 8069 (frontend-only API access)** —
      **Done 2026-12-15 (shared-secret header, Option 2).** Backend data
      routes (same prefix/exact list as the #4 proxy allow-list,
      including `auth="public"` image/content) now require the
      `X-Frontend-Secret` header matching `FRONTEND_API_SECRET`
      (fail-closed, #1): `frontend_api` overrides
      `ir.http._authenticate_explicit` to 401 before session auth;
      the proxy injects the header on every forwarded request
      (overwriting browser-supplied values) and on its direct
      `get_session_info` call. Session cookie still proves the user.
      Direct stock-RPC clients to 8069 are intentionally rejected
      (use 9090 or in-process `odoo-bin shell`). Verified: cookie-only
      and wrong-header direct `call_kw` → 401 "frontend secret
      required" (JSON-RPC error envelope, no data), correct header →
      result; stock-login cookie alone likewise rejected; image
      401/200; smoke 11/11; browser checklist full PASS. JWT/mTLS
      deferred — revisit a signed user assertion only with #16
      (stateless sessions), where JWT becomes the mechanism instead
      of a second token beside sessions.

- [x] **4. Strict proxy allow-list on 9090** — **Done 2026-12-15.**
      `frontend_proxy_app` no longer falls through to the backend:
      only `PROXY_ALLOW_PREFIXES` (`/jsonrpc/`, `/web/dataset/`,
      `/web/action/`, `/web/rpc`, `/web/binary/`, `/web/image/`,
      `/web/export/`, `/web/content/`, `/web/webclient/`, `/web/pivot/`,
      `/report/`) and `PROXY_ALLOW_EXACT` (`/jsonrpc`,
      `/web/manifest.webmanifest`, `/web/domain/validate`,
      `/web/session/get_session_info|check|modules`) are proxied;
      everything else gets a logged 404 (normalized-path matching, so
      `//web//database` tricks still hit the explicit 403). Deliberate
      breakages: `/xmlrpc/*`, `/json/*` external APIs via 9090, stock
      `/web/session/authenticate`, `/web/filestore/*`, `/web/become`,
      `/web/tests*`, api_doc `/doc`, passkey `/.well-known/*`. Verified:
      smoke 11/11; denied routes return proxy 404 with zero hits in
      backend.log; allowed manifest/menus/session-info/translations/
      image return 200. Backend-side enforcement of the same list is
      #3 (scope: header injection + `ir.http` hook, later tranche).

## Decisions / accepted limitations to document

- [x] **5. Realtime (bus)** — **Decided 2026-12-15: accept "no
      realtime".** Bus was removed by user choice on both tiers (proxy
      also denies syncing `bus`); notifications/presence/discuss-realtime
      do not work. Bus-dependent modules — e.g. Sale via `mail → bus` —
      stay out of scope until/unless bus is reintroduced as a data-only
      backend service. Documented in `AGENTS.md` ("Known limitations").

- [x] **6. Data contract: pin stock RPC or build a versioned API** —
      **Decided 2026-12-15: pin stock RPC; do not build a versioned
      API.** The contract is stock Odoo RPC (`call_kw` semantics,
      domains/contexts, `session_info`, view archs/loads, menus,
      binary/image/content/report routes), coupled to Odoo 19.0 on
      both tiers by design; custom `/api/*` endpoints cover only
      auth/boot-data/session-validation/static-sync/CSRF issuance.
      Breaking changes are managed via boot-data `protocol_version`
      bumps (#11) plus the #3/#4 route gates. Existing smoke +
      browser-check harnesses are the de facto contract coverage
      baseline. Documented in `AGENTS.md` ("Known limitations").

- [x] **7. Module lifecycle: startup-only sync** — **Decided
      2026-12-15: accept restart-on-install.** Installing/upgrading a
      module on 8069 requires restarting 9090 (boot-time static sync +
      `registry_hash` boot-data fetch; `_MANIFESTS`/`_BUNDLE_CACHE` are
      in-process). Hot sync (poll `registry_hash`, re-fetch statics,
      invalidate caches) is deferred until module installs become
      frequent enough to hurt. Documented in `AGENTS.md` ("Known
      limitations"); sync itself is done and verified.

- [x] **8. Trimmed trees / translations** — **Decided 2026-12-15
      (Option C): accept en_US-only.** `i18n/` and `tests/` stay removed
      from both tiers; only `en_US` is active in the DB (`en_US` needs
      no translation files). The pre-cleanup tarballs that were here
      before (`/tmp/opencode/*backup*.tar.gz`) no longer exist — restore
      source is upstream Odoo **19.0** (`github.com/odoo/odoo`, branch
      `19.0`; proven 2026-12-15 restoring Bootstrap JS). Before
      activating another language, restore `i18n/<lang>.po` (plus
      frontend equivalents) for the installed addons only from upstream,
      then activate the language; restore `tests/` only if upstream
      test suites are needed. Documented in `AGENTS.md` ("Known
      limitations"). Lesson for #15: manual trimming broke startup
      twice on 2026-12-15 (dangling `ir.module.category` records;
      Bootstrap `js/dist/` swallowed by root `.gitignore` `dist/`) —
      future trims need a refs/assets audit.

## Cleanup leftovers

- [x] **9. Persist the cleanup backups** — **Closed 2026-12-15 as
      superseded.** The pre-cleanup tarballs (`frontend-backup-…`,
      `backend-backup-…`, `theme_addons-pristine-…` in `/tmp/opencode/`)
      no longer exist, and git + upstream Odoo 19.0 are accepted as
      sufficient recovery sources (trimmed trees are fully tracked;
      missing files restore from `github.com/odoo/odoo` branch `19.0` —
      proven 2026-12-15 restoring Bootstrap JS and `i18n` guidance in
      #8). No durable-copy action remains; see #15 for generating trees
      by script so backups stop being load-bearing.

## Verification left

- [x] **10. Human clean-browser test (full checklist, recorded)** —
      **Done 2026-12-15** via headless Chromium (Playwright
      chromium-headless-shell 160.0.8195.19, script
      `frontend/scripts/browser_check/browser_check.mjs`): login →
      Simple Tasks list → create + form save (persisted after reload) →
      photo upload rendered + `/web/image/simple.task/<id>/photo` 200 →
      document upload/download via widget (contents match) → xlsx
      export download → Print → Task Report PDF response (%PDF) →
      UI logout. Zero console errors / failed requests. The harness
      immediately caught real bugs curl tests missed: #4 allow-list
      missing exact-parent routes `/web/content` (binary download) and
      `/web/image` (avatar/company images), and the proxy's 30s timeout
      killing ~60s wkhtmltopdf report generation (now 180s for
      `/report/`; generation is slow in the trimmed backend — follow-up
      only if it matters). `simple_task` gained photo/document binary
      fields + a qweb-pdf report as permanent fixtures for this test.

## Perfect frontend/backend separation — remaining roadmap

> Target: independently deployable tiers, versioned contract, no shared
> filesystem/secrets/processes, graceful degradation. Absolute separation
> is impossible (the UI inherently needs backend data); items below close
> the remaining couplings not already covered by #1–#8.

- [x] **11. Boot-data protocol version** — **Done 2026-12-15.**
      `/api/boot-data` now returns `protocol_version: 1` plus
      `odoo_version` (diagnostic). The frontend refuses to start on
      mismatch — including a stale/mismatched cached boot-data —
      instead of failing obscurely after a tier skew; `/health`
      exposes `protocol_version`. Bump policy (commented at both
      definition sites): breaking shape/semantics changes bump the
      version, additive fields do not. `registry_hash` remains the
      module-change signal (#7), distinct from protocol compatibility.
      Verified: boot-data fields present, temporary expectation=999
      startup refuses with a clear mismatch error, restored → smoke
      11/11. (Chosen over deferring: the contract being versioned is
      our own tier API, which changed in #2/#3 — independent of Odoo
      itself staying pinned at 19.0.)

- [x] **12. Dynamic asset sync** — **Deferred 2026-12-15 until
      triggered.** Settings-generated assets (e.g. MuK color attachments
      from `muk_web_colors` ColorAssetsEditor) are `ir.attachment` +
      `ir.asset` (directive=replace) contents the static frontend
      bundler cannot see; only static defaults apply today. Trigger to
      implement: the first dynamic asset exists (`ir_asset` count > 0,
      boot-data `assets_count` — currently 0), i.e. someone actually
      customizes theme colors or another module creates dynamic
      overrides. Then: extend `frontend_api` to deliver dynamic asset
      contents and teach the bundler to substitute them (generalisable
      beyond MuK). Until then, saving MuK colors in Settings is a
      silent no-op visually. Documented in `AGENTS.md` ("Known
      limitations").

- [x] **13. Template-extension generalization** — **Deferred
      2026-12-15 until triggered.** Backend QWeb `webclient_bootstrap`
      extensions are bypassed by the proxy's hardcoded HTML shell; the
      `sidebar_type` session_info injection is an ad-hoc fix for the
      one installed case (MuK appsbar). Current gaps are cosmetic/
      optional: MuK `theme-color` override, dark-mode bundle selection
      (`color_scheme` cookie ignored), `browser_cache_secret`, and
      `?debug=` asset mode. Triggers to implement: dark mode actually
      used, a new module shipping a `webclient_bootstrap` extension
      beyond body-class/theme-color, or a `?debug=` workflow need.
      Phase 1 then: data-driven shell (`theme_color` + dark bundle via
      `session_info`/cookie, ~30 lines); Phase 2 only if arbitrary
      head/body markup is needed: fetch rendered bootstrap fragments
      from the backend and substitute local bundle URLs. Documented
      in `AGENTS.md` ("Known limitations").

- [x] **14. Frontend without the Odoo framework** — **Done
      2026-12-15.** The frontend now runs on Werkzeug's threaded server
      with its own argparse/configparser (`-c` CLI and env precedence
      preserved); the Odoo JS transpiler is vendored verbatim in
      `frontend/_vendor/` with a local `OrderedSet`. Deleted:
      `frontend/odoo/odoo/` framework copy (5.7 MB),
      `frontend-core-code.patch`, `PACKAGE_ADDONS_DIR` lookups, and
      unnecessary features (prefork/gevent, dev-reload watcher, pidfile,
      phoenix, stop-after-init, DB auto-create). `frontend/requirements.txt`
      trimmed from 37 traced deps to 5 direct pins (Werkzeug, MarkupSafe,
      lxml, libsass, rjsmin) proven in a fresh venv
      (`venv/frontend19`). Parity verified: bundle URLs **and body
      SHA-256 identical** to the pre-change baseline for all bundles;
      smoke 11/11; browser checklist FULL PASS on the framework-free
      frontend. Frontend-owned assets stay in the frontend tree
      (separation preserved; backend has no `web/static`).

- [x] **15. Single-source frontend tree generation** — **Closed
      2026-12-15: not needed under the no-Odoo-update policy.** The
      trimmed `frontend/` tree is a frozen snapshot whose source of
      truth is git itself (fully tracked, including manual edits and
      the two `frontend-core-code.patch` framework tweaks, which are
      dormant while the tree never gets re-copied). No generator will
      be built. Revisit only if the policy changes to following Odoo
      updates — then generate from upstream/backend with the
      refs/assets audit gates this session used (XML refs-vs-defs,
      manifest asset existence; both caught real trim bugs on
      2026-12-15). If #14 (dump the framework) is ever done, it
      subsumes the remaining generation concern. Documented in
      `AGENTS.md` ("Known limitations").

- [x] **16. Stateless frontend sessions** — **Deferred 2026-12-15
      until triggered (too large for now).** Backend-session mirroring
      (file sessions in `frontend/sessions/` + per-request validation)
      is accepted for single-host use. Triggers to implement:
      frontend deployed on another machine/instance, multiple frontend
      replicas, or backend-down read-only degradation becoming a real
      requirement. Then: backend-issued signed tokens the frontend
      validates locally, removing per-request session-validation
      coupling (boot-data `protocol_version` #11 would carry it).
      Documented in `AGENTS.md` ("Known limitations").
