# Learning OS — Architecture & Contracts

Single-user, local-only learning/job-search planner. Loop: **plan → execute/record → view effort → review → adjust plan**.
Stack: FastAPI (Python 3.12) + SQLite (stdlib `sqlite3`, raw SQL, no ORM) + React/TS/Vite. Binds `127.0.0.1` only.
This file is the shared contract between modules. If you must deviate, edit this file in the same change and say why.

## 1. Repository layout

```
learning-os/
  README.md  Makefile  .gitignore
  scripts/            setup.sh start.sh stop.sh open.sh dev.sh test.sh demo.sh e2e-server.sh gen_schemas.sh  (see §9)
  backend/
    pyproject.toml  uv.lock  .python-version
    app/
      main.py           create_app(cfg=None) -> FastAPI ; static SPA serving ; router registry
      config.py         Config dataclass (paths, host, port, dev flag, demo flag) from env
      constants.py      CATEGORIES, EFFORT defaults, day types, heat thresholds, budget groups
      db.py             connect(), migrate(), tx(), get_conn dependency
      timeutil.py       clock, UTC string codec, tz helpers, day splitting
      errors.py         AppError + FastAPI handlers (uniform error JSON)
      security.py       principals, login key/tickets + session cookie + session epoch, health proof, origin/CSRF, API token, Host check, body limit
      migrations/       NNN_name.sql (applied in order, recorded in schema_migrations)
      seed/default_template.json
      schemas/          pydantic models (ops.py, proposal.py, api models per area)
      services/         settings audit planread template plan budget records timer effort daylog
                        context_export proposals backup
      routers/          system settings plan days today records timer effort ai backup   (each exports `router`)
      cli.py            python -m app.cli ...
    tests/              pytest, real SQLite in tmp dirs (never mock storage/business logic)
  frontend/             Vite + React + TS (src/api src/components src/pages src/lib src/styles), e2e/ (Playwright)
  docs/                 ARCHITECTURE.md AGENT_API.md
  examples/             context.example.json proposal.example.json ...
  schemas/              proposal.schema.json context.schema.json (generated from pydantic, tested for drift)
  data/                 (gitignored, 0700) learning_os.sqlite3, backups/, api_token, login_key, server_secret, session_epoch, logs/
```

Data dir: `LEARNING_OS_DATA_DIR` (default `<repo>/data`). Demo mode (`LEARNING_OS_DEMO=1`) uses `<data>/demo/` — a completely separate DB — and the API reports `demo: true` so the UI shows a permanent banner.
Ports: production `127.0.0.1:8765` (backend serves built `frontend/dist`, same origin). Dev: backend 8765 + Vite 5173 proxying `/api`.

## 2. Conventions

* **Instants**: UTC strings, fixed format `YYYY-MM-DDTHH:MM:SS.ffffffZ` (`timeutil.to_utc_str/parse_utc`). String order == time order.
* **Local dates/times**: `YYYY-MM-DD` / `HH:MM` in the IANA tz from settings (default `America/Chicago`). Never hard-code UTC offsets. Weeks start Monday; weekday index 0=Mon..6=Sun.
* **Clock**: services call `timeutil.utcnow()` only; tests freeze it with `timeutil.freeze(dt)` (context manager / fixture).
* **DST**: local wall-clock → UTC conversion goes through `timeutil.local_to_utc(date, time, tz, fold=None)` which raises `AppError('nonexistent_local_time')` in a spring-forward gap and `AppError('ambiguous_local_time')` in a fall-back overlap unless `fold` (`0`=first occurrence, `1`=second) is given. Never silently guess.
* **Day splitting**: `timeutil.split_by_local_date(start_utc, end_utc, tz) -> list[(date_str, seconds)]` splits at local midnight (23/24/25-hour days handled).
* **Durations** kept in float seconds internally; sum first, round only for display (minutes).
* **IDs**: template-block plan IDs are deterministic `b_YYYYMMDD_<slot_key with '-'→'_'>` (e.g. `b_20270104_mon_A`) so re-materialization is idempotent; custom blocks `b_<12 hex>`; records `r_<12 hex>`; timers `t_<12 hex>`.
* **Errors**: every non-2xx body is `{"error": {"code": str, "message": zh-CN explanation of what is wrong, "hint": zh-CN how to fix, "details": {...}}}`. `AppError(code, message, hint=None, status=400, details=None)`. FastAPI validation errors are converted to the same shape (`code: "validation_error"`, status 422, `details.errors`).
* **Transactions**: one `BEGIN IMMEDIATE … COMMIT` per mutating request via `db.tx(conn)`; any error → full rollback. No partial success.
* **SQLite**: per-request connection, `PRAGMA foreign_keys=ON; journal_mode=WAL; busy_timeout=5000`, `isolation_level=None`, `row_factory=sqlite3.Row`.
* **Text safety**: user text is plain text end-to-end (React escapes; never `dangerouslySetInnerHTML`). Output links must be `http(s)://` URLs or empty.
* **Limits**: JSON bodies ≤ 512 KB (proposal/backup import ≤ 5 MB for backup, 256 KB proposal); date ranges ≤ 400 days per query; ≤ 200 operations per proposal; text fields ≤ 2000 chars, titles ≤ 200.
* **Categories** (single primary category per record/block; no double counting): `coding coursework engineering open_source personal_project ai_application resume_website job_search interview_soft_skills review`. Budget groups = categories, except `ai_application` counts in `personal_project`.
* **Effort levels** (settings key `effort_levels`): `deep 1.0 深度投入`, `normal 0.5 普通投入`, `low 0.25 低投入`, `rest 0 休息/纯等待`. Keys are fixed; labels/weights editable. Level `rest` never counts toward raw minutes. Each record stores `weight_snapshot` at save time; changing weights never rewrites old records.
* **Day types**: `focus | class | recovery`. Default by weekday: Mon/Tue/Fri/Sat/Sun=focus; Wed/Thu=class (上课/恢复日). `day_logs.day_type_override` wins ("explicit rest day" = `recovery`).

## 3. Domain rules

### 3.1 Plan (owner: plan service)
* Template sets are versioned by local `effective_from`; active set for date d = active set with max `effective_from <= d`. Template blocks are keyed by stable `slot_key`.
* Plan blocks are **materialized** per date from the template (`plan.ensure_materialized(conn, start, end)`), idempotent (`UNIQUE(date, slot_key)`, deterministic ids, `INSERT OR IGNORE`). Never regenerated on page load beyond idempotent extension; existing rows are never overwritten by materialization.
* Course (kind=`class`, protected) blocks materialize only inside `settings.course_range` `{valid_from, valid_until, confirmed}` when set. While `confirmed=false`, API responses carry `course_range_confirmed:false` and UI shows "课表为待确认模板". Never invent school holidays.
* Blocks are never hard-deleted: cancelling = `status='cancelled'`. Records keep `block_id` (`ON DELETE SET NULL` as a backstop only).
* **Plan version**: every accepted plan mutation (add/update/cancel/template/course-range/stable-phase/undo) creates exactly one `plan_versions` row plus `plan_changes` rows (entity, before/after JSON, reason). Execution state (done/partial/skipped status, annotations note/output_link, day logs, records) is NOT a plan version but is audited in `audit_log`.
* **Undo** = new version (`source='undo'`, `undo_of_version=N`) applying the inverse of the most recent version that is not a seed, not an undo and not already undone. Never touches records/logs. Inverse of create = soft-cancel. Marks `undone_by_version`.
* **One code path**: web edits, proposals, stable-phase, undo all go through `plan.apply_operations(...)`. The API cannot do anything the UI can't and vice versa.
* **Operation types** (identical JSON for UI and AI proposals; `extra="forbid"`; unknown keys such as `override` are rejected):
  * `add_block {op,date,start_time,end_time,title,category,definition_of_done?,depth?,reason}`
  * `update_block {op,block_id,changes:{title?,category?,definition_of_done?,depth?,date?,start_time?,end_time?},reason}`
  * `cancel_block {op,block_id,reason}`
  * `update_template {op,effective_from,changes:[{slot_key,set:{title?,category?,definition_of_done?,depth?,start_time?,end_time?}} | {add:{slot_key,weekday,start_time,end_time,kind:'work',title,category,definition_of_done?,depth?}} | {remove:slot_key}],budget?:{group:minutes},reason}` — `effective_from` must be a local date strictly after today; only future materialized blocks that are template-origin, not customized, status `planned`, and unrecorded are updated (in place, ids stable); customized/recorded ones are left as-is and reported.
* `note` / `output_link` are private annotations: editable by the user only (not by proposals).
* **Validation (all reported, none silent)**: schema; `base_plan_version == current` (`stale_plan_version`, 409); dates within `[today, today+400d]` and inside proposal `allowed_range` if given (`out_of_range`); no operation on dates < today (`past_date`); no op on `protected` blocks by proposals ever (`protected_block`); proposals cannot touch blocks with status done/partial/skipped or recorded time (`block_has_history`); title/category/time validity; `end > start`, same day.
* **Conflicts**: among non-cancelled `work|class|break` blocks on one date, overlap is an **error** (`time_conflict`, details list both blocks); adjacent (`end == start`) is fine. `flex` blocks yield: placing a non-flex block over flex trims/splits/cancels the flex remainder (never double counted). 
* **Warnings** (require explicit acknowledgement, never auto-fixed): `outside_window` (outside settings `day_window`, default 09:00–21:00; nothing is moved to late night), `class_day_load` (> 60 non-class work minutes on a `class`/`recovery` day). Manual edit endpoint: warnings not listed in `acknowledge_warnings` → 422 `warnings_require_ack` with the list. Proposal apply: every warning code with `ack_required` must be in `acknowledged_warnings` sent by the *browser* apply call — never read from the proposal JSON.
* `actor='proposal'` can never set `allow_protected`; only browser manual endpoints may (`confirm_protected:true`) to edit a course block.
* Preview == apply: `apply_operations(dry_run=True)` executes the same code inside a SAVEPOINT, collects before/after + load deltas, and rolls back.
* Budget: a template set carries `budget_json` (minutes/week per budget group). Default: coding 450, coursework 630, engineering 90, open_source 180, personal_project 180, resume_website 120, job_search 300, interview_soft_skills 90, review 60 (= 2100 min = 35 h). Class time (8h20m = 500 min) and flex capacity (max 600 min) are reported separately; breaks are never counted as work. "Scheduled" = sum of non-cancelled `work` blocks (flex/break/class excluded).
* "进入稳定阶段": user picks effective date → preview → confirm; implemented as an `update_template` op (Monday slot `mon-D` → title `求职批处理`, category `job_search`; budget `resume_website`→30, `job_search`→390). Tuesday 17:00–17:30 resume/website slot stays. Never edits past plan.

### 3.2 Records & timer (owner: records/timer services)
* Effort record = one primary category, one level, `weight_snapshot`, ≥1 active **segments** (pauses excluded). `duration_seconds = Σ segments`. Overlap between any two non-deleted records' segments is rejected (`record_overlap`, details list the conflicting records); adjacency ok. Negative/zero duration, `end<=start`, and any segment ending later than now+60s (future) are rejected (`future_record`).
* Manual input: local `date`, `start_time`, `end_time` (`end_time <= start_time` ⇒ crosses midnight into next day; explicit `end_date` optional), optional `fold` for DST ambiguity, `level`, `category`, optional `block_id` (unlinked ad-hoc work is allowed), `title`, `tags`, `note`, `output_link`, `is_class`. Edits/deletes are audited in `audit_log` (before/after JSON); delete is a soft delete requiring `confirm:true`.
* Completing a block never creates a record; recording time never completes a block; plan edits never touch records.
* **Timer** state lives in SQLite (`timers`, `timer_segments`), never only in the browser. States: `running → paused ⇄ running → pending (stopped, awaiting confirm) → confirmed|discarded`. DB unique index guarantees one active (running|paused) timer across tabs/restarts; a second `start` → 409 `timer_already_active` with the active timer in `details`. Elapsed = Σ closed segments + open segment (now − start): computed server-side from timestamps; pauses never count. Heartbeat `POST /timer/heartbeat` updates `last_seen_utc`; timer is `stale` when `now − last_seen > settings.timer_stale_minutes` (default 20). Stopping a stale timer produces a draft whose segments are truncated at `last_seen_utc` (+ heartbeat grace), with the remainder reported as `uncertain` (`{start_utc,end_utc,seconds}`); it counts only if the user explicitly includes it in the confirm form. `confirm` takes editable fields (category, level, title, note, link, tags, optional replacement `segments`) and runs the same validation as manual records. Pending drafts never appear in statistics.
* Class time counts only if the user records/confirms it (`is_class=1`); stats take `include_class` (default from settings, true).

### 3.3 Effort (owner: effort service)
* raw seconds = Σ segment seconds of records with level ≠ `rest`; weighted seconds = Σ segment seconds × `weight_snapshot`. Per local date via `split_by_local_date` over segments. Sum before rounding.
* Heatmap levels (fixed, weighted minutes): `0`, `(0,60)`, `[60,120)`, `[120,240)`, `≥240`. Same thresholds for raw mode. Not rescaled by max. Backend returns numbers; frontend maps to levels (`frontend/src/lib/heatmap.ts`). Days with no records stay empty; nothing is fabricated; future days are neutral; recovery/class days never red.
* Plan changes never change effort numbers; only record changes do.

### 3.4 AI channel (owner: ai services)
* Export = `context.json` + `context.md`: last 14 days summary (daily + per-category totals, block completion counts), next 14 days plan with stable block ids, current template, goals/constraints, plan version, effort definition + timezone, `allowed_range`, proposal schema/instructions, and a `shared_fields` manifest. Private text (block notes, record notes, day reviews, output links) excluded unless the browser user ticks options. Token clients can only get the default-privacy export. Never export tokens, env, sessions, other projects.
* Proposal JSON (`schema_version "1.0"`): `{schema_version, proposal_id (uuid), base_plan_version, timezone, summary, allowed_range?, operations[]}`. Stored in `proposals` (separate from plan). Same `proposal_id` + identical payload ⇒ returns existing (idempotent, `idempotent:true`); same id + different payload ⇒ 409 `proposal_id_conflict`. Apply twice ⇒ second call returns the already-applied result, creates nothing. Stale base version ⇒ apply refused (`stale_plan_version`) with hint to re-export/re-preview; `POST /ai/proposals/{id}/rebase` (browser) clones the ops to a new pending proposal on the current version and re-previews. Proposals cannot modify records, completed blocks, reviews, protection flags, or settings.
* Apply requires a browser principal + `confirm:true`; bearer tokens can only read context and submit proposals.

### 3.5 Security (owner: security module)
* Bind 127.0.0.1. `HostGuard`: `Host` must be `127.0.0.1|localhost|[::1]` (with the configured port, plus 5173 in dev) → blocks DNS rebinding. No wildcard CORS. Dev CORS: none (Vite proxy).
* **Principals.** `token`: a valid `Authorization: Bearer <api token>`; never ambient, so no CSRF; scopes **R** and **P** only. `browser`: no `Authorization` header; it must (1) be **logged in**, i.e. carry a valid session cookie, and (2) look like the app's own page (Origin rules, and CSRF double-submit on unsafe methods). The token is **not** a login credential and cannot mint a session.
* **Scopes** (FastAPI dependencies in `security.py`, same names for every router): `require_read` **R** browser (logged in) or token; `require_browser` **B** browser (logged in) only, a token gets `403 token_scope`; `require_propose` **P** browser (logged in) or token; `require_open` browser origin rules only, no login and no CSRF, a token gets `403 token_scope` (only `GET /session` and `POST /session/login`); `require_public` like R but no login (only `GET /health`, the probe the start scripts and `login-url --verify` use). Public without any dependency: `/api/docs`, `/api/openapi.json` and the SPA static files (the SPA index hands out a CSRF cookie only to a logged-in browser).
* **Why a login.** Origin, `Sec-Fetch-Site` and CSRF tell a malicious web page from the app's own page; any local script can set all of them. What authenticates the browser is a **login credential** that only a reader of the 0700 data directory can obtain, which is the trust boundary the rest of the design already assumes. There are two, both accepted by `POST /session/login {key}`:
  * the **login key**: `<data>/login_key` (`secrets.token_urlsafe(32)`, 0600, created at start-up, same alphabet check as the token, a different secret, re-read on every check so a CLI rotation applies at once, compared in constant time). It never expires until rotated. `login-key show|rotate` prints/replaces it; the login form accepts it pasted.
  * a **single-use login ticket**, what `python -m app.cli login-url` puts in the link `http://127.0.0.1:<port>/#login=<ticket>` (a URL fragment is never sent to a server; the SPA reads it, POSTs it and removes it from the address bar). Format `t1.<expires_unix>.<nonce>.<sig>`, `sig` = base64url(HMAC-SHA256(server_secret, `lo_ticket:v1:<port>:<expires>:<nonce>`)) without padding, lifetime **90 s** (`LOGIN_TICKET_LIFETIME_SECONDS`, app clock). The CLI mints it from the secret file without talking to the server (`security.mint_login_ticket(secret, port, *, now=None, lifetime_seconds=90)`). The signed port must be the server's own; in dev mode (`LEARNING_OS_DEV=1`) the Vite port 5173 is accepted too (`security.ticket_ports`, the same rule as the Origin and Host allow-lists), so `login-url --port 5173` opens the app on Vite and, with `--verify`, probes the server through Vite's `/api` proxy. The server checks the signature (constant time), then the expiry, then consumes the nonce: verification and consumption happen together under one lock in `TicketLedger.redeem` (`app.state.login_tickets`, the used-nonce set, in memory, pruned as entries expire), so two parallel logins with the same ticket yield exactly one session. A ticket minted for another port or another server secret has a bad signature. Why not the key in the link: the browser records the navigation in its history, so a link with the key would keep a permanent credential there (LO-RT-3); a ticket is worthless after 90 s and after one use. `login-url --permanent` still prints the key link; it is discouraged for exactly that reason.
  Neither credential appears in logs, exports, backups, OpenAPI, the frontend bundle, or error bodies (tests scan for both); the uvicorn access log drops query strings.
* **Server identity (LO-RT-2).** A local program can listen on the port the real server would use (while it is stopped, or on a `--port` the user passes) and answer `GET /health` with `{"status":"ok"}`. Nothing that holds a credential may be sent to whatever answers, so `GET /api/v1/health?challenge=<16-64 chars of [A-Za-z0-9_-]>` returns `{status, version, proof}`: `proof` is `null` without a challenge, otherwise base64url(HMAC-SHA256(server_secret, `lo_health:v1:` + challenge)) without padding. Only a process that holds `<data>/server_secret` can produce it. The endpoint stays public and data-free, and the proof reveals nothing usable: every MAC in the code base goes through one helper (`security._mac`) under a registered domain prefix (`lo_csrf:`, `lo_login_key:`, `lo_session:v1:`, `lo_ticket:v1:`, `lo_health:v1:`), no prefix is a prefix of another, and the challenge alphabet has no `:` or `.`, so a proof for a caller-chosen string is never a valid CSRF value, session signature, key fingerprint or ticket signature (tested). A malformed challenge is `422 validation_error`. The access log redacts the query string. `login-url --verify` sends a fresh random challenge in a plain GET (no credential, no cookie, no proxy, no redirect), recomputes the proof from the secret file, compares in constant time, and only then mints and prints the link; anything else is exit code 5 with a message that names the case (nothing listens / no answer / an answer without proof / a proof of another secret, i.e. another data directory or an impostor). `submit-proposal --port N` runs the same probe on the preview port and warns on stderr when the answer has no valid proof.
* **Session cookie** `lo_session_<port>`: the port is in the NAME because cookies are host-scoped, not port-scoped, so the demo server on another port cannot log the real instance out. `HttpOnly; SameSite=Strict; Path=/; Max-Age=2592000` (30 days); not `Secure` (plain http on loopback); no `Domain`. Value `v1.<expires_unix>.<nonce>.<sig>`, `sig` = HMAC-SHA256 (server secret, domain `lo_session:v1:`) over port, expiry, nonce, an HMAC fingerprint of the CURRENT login key and the CURRENT **session epoch**. Rotating the login key, changing the server secret, or logging out therefore invalidates every session; a cookie minted for another port never verifies. Expiry is checked against the app clock (`timeutil.utcnow`), verification is constant-time and junk cookies are simply invalid (never a 500). No per-session state is stored.
* **Logout revokes every session (LO-RT-6).** `<data>/session_epoch` (0600, one integer, git-ignored, one of the app's own data-dir entries) is created at start-up and re-read on every session check, like `login_key`. `POST /session/logout` increments it atomically (one process-wide lock around read-modify-write, temp file + rename), so every cookie issued before, including a copy made earlier, stops verifying: 退出登录 signs out ALL browsers (the login screen and the settings copy have to say so). A restart keeps the epoch, so browsers stay logged in. A missing or corrupt file is replaced at start-up by a fresh random value (which also ends the sessions of the lost one), and reads as "no epoch" at request time: every session check fails closed (`401 login_required`) and a login answers `500 session_epoch_missing` (the login key's twin is `500 login_key_missing`) with the hint to restart, without using up a ticket. Upgrading from a version without an epoch signs everyone out once.
* **Endpoints** (`routers/system.py`). `GET /health` (public, above). `GET /session` (open): `{authenticated, demo, app_version, csrf_token, timezone, plan_version, initialized}`; without a valid session only `authenticated=false`, `demo` and `app_version` are filled, the rest is `null` and NO cookie is set; with one, everything is filled and `lo_csrf` is (re)issued. `POST /session/login` (open) `{key}` (login key or ticket, ≤ 256 chars): the origin rules of a browser write (allowed `Origin`, or `Sec-Fetch-Site: same-origin`; cross-site refused), no session and no CSRF needed; success sets `lo_session_<port>` and `lo_csrf` and returns the authenticated `SessionOut`. `POST /session/logout` (B): moves the epoch, clears both cookies, returns the unauthenticated `SessionOut`.
* **Login error codes** (all zh-CN message + hint, nothing echoed): `401 invalid_login_key` (wrong key, or anything malformed or with a bad signature, including tickets for another port or secret); `401 login_ticket_expired` (valid signature, past its 90 s) and `401 login_ticket_used` (valid, already consumed), both hinting to run `make open` again; `429 login_throttled` (with `Retry-After` and `details.retry_after_seconds`); `403 origin_rejected`; `403 token_scope`; `422 validation_error`; `500 login_key_missing` / `500 session_epoch_missing`.
* **Throttle semantics (LO-RT-4, LO-RT-5).** `POST /session/login` verifies the presented credential FIRST. A correct key or valid ticket is never refused because of the throttle (a 256-bit key cannot be guessed at this rate, and a loopback client that sends five wrong keys a minute must not be able to lock the owner out). Only WRONG credentials are counted: `LoginThrottle.register_failure()` checks and records under one lock, so `LOGIN_FAILURE_LIMIT` = 5 wrong attempts within `LOGIN_FAILURE_WINDOW_SECONDS` = 60 are answered `401`, and every further wrong attempt is `429 login_throttled` (a refused attempt is not counted, so the lock does not slide forward) until the oldest counted failure is 60 s old; a parallel burst of 120 wrong attempts yields exactly 5 401s and 115 429s (tested in process and against a real server). A success resets the counter. A ticket with a valid signature that is expired or used is not a guess: it is not counted and is answered with its own code even while locked. Origin, token and validation refusals are not counted either. The counter is in memory, per process.
* **Gate order** for a browser principal (`_resolve`/`_browser_gate`): (0) an `Authorization` header that is present but not the valid token is always `401 invalid_token`, on every scope; a valid token on a **B**/open route is `403 token_scope`. Then (1) repeated `Origin`/`Sec-Fetch-Site`, `Sec-Fetch-Site: cross-site`, an `Origin` outside the allow-list, or an unsafe method with neither an allowed `Origin` nor `Sec-Fetch-Site: same-origin` → `403 origin_rejected` (these also apply to reads); (2) no valid session cookie → `401 login_required` (reads included); (3) unsafe methods: CSRF double-submit (`X-CSRF-Token` equals the HMAC-signed `lo_csrf` cookie, SameSite=Strict) → else `403 csrf_failed`. The session is checked before CSRF on purpose: a client without a login learns `login_required` whatever it forged and nothing about which CSRF values would pass. Open routes stop after (1). Tokens are only accepted in the `Authorization` header, never in a query string or cookie.
* **API token**: `secrets.token_urlsafe(32)` generated on first start, stored in `<data>/api_token` (0600), rotated via `POST /api/v1/settings/api-token/rotate` (browser only; returns the new token once) or `python -m app.cli token rotate`. Constant-time compare, re-read on every bearer request. Never logged, never in bundles/exports/backups.
* Also in `security.py`, installed by `main.py`: `BodyLimitMiddleware` (413 `payload_too_large` above 512 KB, 5 MB under `/api/v1/backup`; by `Content-Length`, and by buffering the body up to limit + 1 byte BEFORE the application is called and replaying it, so an oversize chunked upload is never executed and then answered 413), `SecurityHeadersMiddleware` (`nosniff` everywhere, `Cache-Control: no-store` on `/api/*`, the SPA CSP on non-API paths), `HostGuard`.
* **`/api/docs` is the one page that needs the internet**: FastAPI's Swagger UI loads its JS/CSS from a CDN (`cdn.jsdelivr.net`), so it is blank offline. This is disclosed in the OpenAPI description and in `docs/AGENT_API.md`; offline, use `/api/openapi.json`. Nothing else, and no daily use, depends on it.
* **Honest boundary.** The credentials defend against malicious web pages, DNS rebinding, and any client that can only reach the loopback port. A process that can read the data directory (the same OS user, or root) can read `login_key`, `server_secret`, `session_epoch`, `api_token` and the database and is not defended against. Another local user without file access can reach the port but can do nothing beyond `/health`, the (empty) unauthenticated `/session`, and login attempts, which are throttled.
* **Residual risks (accepted, documented).**
  * **Other local listeners receive the session cookie (LO-RT-1).** Cookies are scoped to a host, not a port, and `SameSite=Strict` treats different ports of `127.0.0.1` as the same site, so the browser sends `lo_session_<port>` and `lo_csrf` to ANY other service on `127.0.0.1` that you visit while logged in, and that service can replay them (with a forged `Origin` and the CSRF value it also received) against this server. Not fixed in code on purpose: a cookie cannot be port-scoped, and moving the credential into per-origin storage read by script would give up the HttpOnly protection against script injection and redo the login. Mitigation: do not browse untrusted local listeners (other dev servers, unknown `127.0.0.1:<port>` pages) while logged in; 退出登录 revokes every session, including a leaked copy; a process that can read the data directory can read `login_key` and `api_token` anyway.
  * **The permanent key link lives in the browser history.** `login-url --permanent` puts the never-expiring key in a URL that the browser records (omnibox suggestions, extensions with history access, sync). The default ticket link does not: a ticket in the history is expired after 90 s and dead after one use. A key that did leak stays valid until `login-key rotate`.
  * **A restart forgets consumed tickets.** The used-nonce set is in memory, so a ticket that was already used could be replayed if the server restarts within the rest of its 90 s and someone holds the link. Needs the link and a restart in that window.
  * **The health proof is not bound to a port.** A squatter that relays the challenge to the real server (running on another port) obtains a valid proof, so `--verify` accepts it; the link then carries a ticket signed for the squatter's port, which the real server rejects, so the relay gains nothing usable.
  * **The throttle is per process and in memory**: a restart clears it. It only limits wrong credentials, and a correct one is never refused.

## 4. Python module contracts (signatures are binding)

```python
# db.py
def connect(path: Path) -> sqlite3.Connection
def migrate(conn) -> list[int]                 # idempotent; applies migrations/NNN_*.sql in order
@contextmanager
def tx(conn)                                   # BEGIN IMMEDIATE / COMMIT / ROLLBACK
def get_conn(request) -> Iterator[sqlite3.Connection]   # FastAPI dependency; DB path from request.app.state.cfg

# timeutil.py
def utcnow() -> datetime; def freeze(dt) -> ctx; def to_utc_str(dt) -> str; def parse_utc(s) -> datetime
def tz(name) -> ZoneInfo; def local_today(tzname) -> str; def local_to_utc(date, time, tzname, fold=None) -> datetime
def utc_to_local(dt, tzname) -> datetime; def split_by_local_date(start, end, tzname) -> list[tuple[str, float]]
def week_start(date_str) -> str; def daterange(start, end) -> list[str]

# services/settings.py       get(conn, key, default=None); set(conn, key, value, actor='user'); all(conn) -> dict
#   typed: timezone(conn), effort_levels(conn), day_window(conn), timer_stale_minutes(conn), course_range(conn), goals(conn), include_class_default(conn)
# services/audit.py          log(conn, entity, entity_id, action, actor, before=None, after=None, note=None)
# services/planread.py       (read-only) current_plan_version(conn)->int ; get_block(conn,id)->dict|None ;
#                            list_blocks(conn,start,end,include_cancelled=False)->list[dict] ; day_type(conn,date)->str
#   block dict keys: id date start_time end_time kind title category definition_of_done depth protected(bool) course_code location
#                    note output_link status origin slot_key customized(bool) duration_minutes
# services/plan.py
def init_plan(conn, start_date, weeks=6, course_range=None) -> dict          # 409 already_initialized if done
def ensure_materialized(conn, start, end) -> int
def apply_operations(conn, ops, *, actor, source, reason=None, base_version=None, acknowledged_warnings=(),
                     allow_protected=False, proposal_id=None, dry_run=False, now=None) -> ApplyResult
def set_block_status(conn, block_id, status, note=None, actor='user') -> dict
def set_annotations(conn, block_id, note=..., output_link=..., actor='user') -> dict
def undo_last(conn) -> ApplyResult ; def list_versions(conn, limit=20) -> list ; def get_version(conn, v) -> dict
def get_day(conn, date) -> dict ; def get_week(conn, week_start) -> dict ; def set_course_range(conn, valid_from, valid_until, confirmed) -> ApplyResult
def stable_phase_ops(conn, effective_from) -> list[dict]
# services/records.py        create_manual, update, delete, list, validate_segments ...
# services/timer.py          get_state, start, pause, resume, stop, heartbeat, confirm, discard
# services/effort.py         summary(conn,start,end,include_class,category), day_detail(conn,date), record_day_parts(...)
# services/daylog.py         get_log, put_log, today_view(conn)
# services/context_export.py build_context(conn, options, principal_kind) -> dict ; render_markdown(ctx) -> str
# services/proposals.py      create, get_with_preview, apply, reject, rebase, list
# services/backup.py         export_backup(conn) -> dict ; inspect_backup(obj) -> summary ; restore_backup(conn, obj, cfg, confirm)
```
```python
# config.py       Config(data_dir, port=8765, dev=False, demo=False, static_dir, host='127.0.0.1')  # frozen; host must be loopback
#                 .db_path .token_path .login_key_path .secret_path .backups_dir .logs_dir .allowed_hosts .allowed_origins ; Config.from_env(env=None)
# constants.py    APP_VERSION CATEGORIES CATEGORY_KEYS BUDGET_GROUP_OF() BUDGET_GROUPS DEFAULT_EFFORT_LEVELS DEFAULT_BUDGET_MINUTES
#                 HEAT_THRESHOLDS heat_level(minutes) WEEKDAY_DEFAULT_DAY_TYPE DAY_LABELS DEFAULT_SETTINGS default_setting(key) MAX_* limits
# errors.py       AppError(code, message, hint=None, status=400, details=None, *, headers=None) ; install_error_handlers(app)
# security.py     Principal(kind) .actor ('user'|'api') ; require_read / require_browser / require_propose / require_open / require_public
#                 ensure_token(cfg|path) rotate_token(cfg|path) read_token verify_token ; ensure_login_key rotate_login_key read_login_key verify_login_key
#                 ensure_server_secret read_server_secret ; ensure_session_epoch read_session_epoch bump_session_epoch
#                 mint_login_ticket(secret, port, *, now=None, lifetime_seconds=90) check_login_ticket(secret, port, value, now=None) TicketLedger.redeem(secret, ports, value, now=None) check_login_ticket_for ticket_ports(cfg)
#                 authenticate_login(request, presented) ; LoginThrottle.register_failure() -> int|None, .reset() ; health_proof(secret, challenge) new_health_challenge() MAC_DOMAINS
#                 issue_csrf(request, response) ; make_session_value is_valid_session_value has_session issue_session clear_session (clear_session also bumps the epoch)
# timeutil.py     also: freeze(dt) handle (.set/.advance/.stop) + unfreeze(); now_utc_str(); is_utc_str; parse_date/parse_hhmm/minutes_of_day;
#                 add_days; weekday_of; check_range(start,end); local_day_bounds(date,tz); is_valid_timezone
# services/settings.py   also: has(conn,key); set() returns bool (False = unchanged, nothing written) and audits every real change
# services/audit.py      log(...) -> id ; recent(conn, limit=50, entity=None, entity_id=None) -> newest-first dicts with parsed before/after
# services/planread.py   also: row_to_block(row), BLOCK_COLUMNS
```
Test fixtures (backend/tests/conftest.py, documented in its docstring): `cfg app conn client token_client anon_client forged_client login_key api_token live_server freeze mount_router` + `make_client(app, cfg, kind)`; `client` is logged in through the real `POST /session/login`.

Routers: each `app/routers/<name>.py` exports `router = APIRouter(prefix="/api/v1/...")`; `main.py` includes every module listed in `ROUTER_MODULES` that exists. Route handlers are thin: parse → auth dep → `db.tx` → service → response.

## 5. HTTP API (/api/v1) — scope R/B/P/open/public as in §3.5

Every R/B/P route needs a login for a browser principal (`401 login_required` otherwise, reads included); a token skips the login but only passes R and P. `open` and `public` need none.

| Method & path | Scope | Purpose |
|---|---|---|
| GET /health | public | `{status, version, proof}`; `?challenge=<16-64 of [A-Za-z0-9_-]>` fills `proof` (server identity, §3.5), otherwise `proof` is null; `422` for a malformed challenge |
| GET /session | open | `{authenticated, demo, app_version, csrf_token, timezone, plan_version, initialized}`; logged out: only `authenticated=false`, `demo`, `app_version`, no cookie; logged in: everything, and `lo_csrf` is (re)issued |
| POST /session/login | open | `{key}` = login key or single-use login ticket; sets `lo_session_<port>` + `lo_csrf`; `401 invalid_login_key` / `login_ticket_expired` / `login_ticket_used`, `429 login_throttled` (only for wrong credentials), `500 login_key_missing` / `session_epoch_missing` |
| POST /session/logout | B | moves the session epoch (every session of every browser ends) and clears both cookies |
| GET/PUT /settings | B | settings (timezone, effort levels weights, day_window, timer_stale_minutes, include_class_default, goals) |
| POST /settings/api-token/rotate | B | rotate token, returns once |
| GET /plan/status | R | `{initialized, plan_version, plan_start_date, horizon_end, course_range, course_range_confirmed}` |
| POST /plan/init | B | `{start_date, weeks=6, course_valid_from?, course_valid_until?}` |
| PUT /plan/course-range | B | `{valid_from, valid_until, confirmed}` (creates a plan version) |
| POST /plan/extend | B | `{through_date}` idempotent materialization |
| GET /plan/template | R | all sets + blocks + budgets + resolved active set |
| GET /plan/days/{date} | R | blocks, day_type, totals (planned_work/class/flex/break minutes) |
| GET /plan/weeks/{week_start} | R | 7 days + weekly totals by budget group vs budget target, class total, flex total |
| POST /plan/operations | B | `{operations[], reason?, acknowledge_warnings?, confirm_protected?, dry_run?, base_version?}` → ApplyResult |
| POST /plan/blocks/{id}/status | B | `{status: planned|done|partial|skipped, note?}` |
| PATCH /plan/blocks/{id}/annotations | B | `{note?, output_link?}` |
| POST /plan/undo | B | undo latest plan change (new version) |
| GET /plan/versions, GET /plan/versions/{v} | R | change log with reasons/sources/changes |
| POST /plan/stable-phase/preview, /apply | B | `{effective_from}` |
| GET /today | B | composite today view (date, weekday, day_type, plan_version, blocks, current/next block ids, focus ids, planned/actual/effort totals, unfinished blocks, active timer, log) |
| GET/PUT /days/{date}/log | B | `{done_text, blocked_text, tomorrow_text, focus_block_ids(≤3), day_type_override}` |
| GET/POST /records, PATCH/DELETE /records/{id} | B | list `?start&end&block_id`; manual create; edit; delete (`confirm:true`) |
| GET /records/{id}/audit | B | audit trail |
| GET /timer | B | `{active, pending[], server_now}` |
| POST /timer/start /pause /resume /stop /heartbeat | B | see §3.2 |
| POST /timer/{id}/confirm, /discard | B | finalize/discard a pending draft |
| GET /effort/summary | R | `?start&end&include_class&category` → `{days:[{date,raw_seconds,effort_seconds,by_category,planned_work_minutes,blocks_done,blocks_partial,blocks_skipped,day_type,is_future,has_review}], totals}` |
| GET /effort/day/{date} | B | plan blocks, records (day parts), by-category, done/partial blocks, review |
| GET /ai/context | R | default-privacy context (token allowed) |
| POST /ai/context/export | B | `{days_back,days_forward,include_notes,include_links,include_reviews}` → `{context, markdown, shared_fields}` |
| GET /ai/schema/proposal, /ai/schema/context | R | JSON Schemas |
| GET /ai/prompt | R | prompt text |
| POST /ai/proposals | P | submit proposal (validates, stores pending, returns preview) |
| GET /ai/proposals, GET /ai/proposals/{id} | R | list / detail + fresh preview |
| POST /ai/proposals/{id}/apply | B | `{confirm:true, acknowledged_warnings[]}` |
| POST /ai/proposals/{id}/reject, /rebase | B | |
| GET /audit | B | recent audit rows |
| GET /backup/export | B | full logical JSON backup (no tokens/sessions) |
| POST /backup/inspect | B | validate + summary |
| POST /backup/restore | B | `{backup, confirm:true}`; auto-backs-up current DB first |
| GET /backup/list | B | files in `<data>/backups` |

## 6. Default weekly template (data, not code — `backend/app/seed/default_template.json`)

Focus-day skeleton (Mon/Tue/Fri/Sat/Sun): A 09:00–10:30 work/deep · brk1 10:30–10:45 break "休息" · B 10:45–12:15 work/deep · brk2 12:15–13:00 break "午饭 / 休息" · C 13:00–14:30 work/regular · brk3 14:30–14:45 break "休息" · D 14:45–16:15 work/regular · brk4 16:15–17:00 break "运动 / 生活事务" · E 17:00–18:00 work/regular · brk5 18:00–19:00 break "晚饭 / 休息" · flex 19:00–21:00 flex "机动容量" (slot_key `<day>-flex`; not scheduled work).
Work = 7 h, break = 3 h, flex = 2 h per focus day. Titles/categories (zh titles; `definition_of_done` are sensible defaults, all editable):

| day | slot | title | category |
|---|---|---|---|
| mon | A | 独立编码 / 算法 | coding |
| mon | B | Intermediate Python 作业 | coursework |
| mon | C | Python 作业与测试 | coursework |
| mon | D | 个人网站 / 简历建设 | resume_website |
| mon | E | 申请与记录 | job_search |
| tue | A | 独立编码 / 算法 | coding |
| tue | B | Intermediate Python 作业 | coursework |
| tue | C | 数据库作业 | coursework |
| tue | D | SWE 工程专题 | engineering |
| tue | E1 17:00–17:30 | 简历 / 网站资料维护 | resume_website |
| tue | E2 17:30–18:00 | 申请与记录 | job_search |
| fri | A | 独立编码 / 算法 | coding |
| fri | B | 开源贡献：读代码、复现、核心修改 | open_source |
| fri | C | 岗位筛选与精投 | job_search |
| fri | D | 开源贡献：测试、PR、处理反馈 | open_source |
| fri | E | 申请与定向联系 | job_search |
| sat | A | 限时编码模拟与复盘 | coding |
| sat | B | 个人主项目实现 | personal_project |
| sat | C | 主项目测试、发布或 AI 应用评估 | personal_project |
| sat | D | 英文项目讲解 / 行为面试模拟 | interview_soft_skills |
| sat | E | 申请与跟进 | job_search |
| sun | A | Intermediate Python 作业 | coursework |
| sun | B | 离散数学作业 | coursework |
| sun | C | 数据库 / 数学作业补齐 | coursework |
| sun | D | 编码变体与旧题复做 | coding |
| sun | E | 周复盘 | review |

Class blocks (kind `class`, protected, category coursework, slot keys `wed-51046`, `wed-53001`, `thu-50103`): Wed 14:00–17:00 "Intermediate Python Programming" MPCS 51046 线上; Wed 17:00–19:30 "Databases" MPCS 53001 线下 (note: 两门课连续，建议提前到学校上 Python 网课); Thu 11:00–13:50 "Discrete Mathematics" MPCS 50103 线下. Wed/Thu have no other blocks. Weekly totals: scheduled work 35 h (2100 min); class 8 h 20 m (500 min); flex 10 h (600 min); Σ per-group must equal the budget above.

## 7. Frontend contract (`frontend/src`)
* React 19 + TS strict + Vite + react-router (routes `/` Today, `/week`, `/effort`, `/ai`), TanStack Query for server state, plain CSS variables (light/dark via `prefers-color-scheme` + manual toggle stored in localStorage as a *preference only*). zh-CN UI, technical category keys stay English (shown with zh label).
* `src/api/client.ts` wraps fetch (same-origin, credentials, `X-CSRF-Token` from cookie on unsafe methods, throws `ApiError{code,message,hint,details,status}`); `src/api/types.ts` is generated from the backend OpenAPI (`npm run gen:types`).
* **Login gate (§3.5).** `AuthGate` (`components/AuthGate.tsx`) wraps every route: a spinner until `GET /session` answers (no page query exists before that), `LoginGate` when `authenticated` is false, the app otherwise. `LoginGate` reads `#login=<credential>` once (a single-use ticket `t1.…`, about 80 characters with dots, or the permanent key; the value is not shape-checked, the server decides), POSTs it as `{key}` and removes the fragment with `history.replaceState`; a link pasted into the address bar of the same tab later only changes the fragment, so it is also consumed on `hashchange`. A typed or linked credential is trimmed and never stored, logged, put in a URL or rendered back. `401 login_ticket_expired` / `login_ticket_used` show the server's message and hint ("run `make open` again") under the title 登录链接不能再用了. `429 login_throttled` is informational only (a countdown text): the form is never disabled, because the server refuses only wrong credentials. `client.ts` calls every `onAuthLost` subscriber on any `401 login_required` (reads, writes, downloads); the gate then drops every cached query except `['session']` and shows `LoginGate`. Logout (`POST /session/logout`, button in AI 协作与设置 → 本机登录) ends the same way, and the copy there and on the login screen says that it signs out EVERY browser (§3.5). `make open` / `scripts/open.sh` print and open the `#login=<ticket>` link (§9 below the scripts contract: verified first, never POSTs anything).
* Never store records only in localStorage; never render user text as HTML.
* Tests: Vitest + Testing Library for logic/components; Playwright e2e (system Chrome, `channel:'chrome'`) against a real backend started with a temp data dir. `playwright.config.ts` creates a random per-run login key (`E2E_LOGIN_KEY`) and the server's data dir (`E2E_DATA_DIR`, `fs.mkdtempSync` under the temp root, named `learning-os-e2e.XXXXXX`, created once in the main process and inherited by workers); `scripts/e2e-server.sh` uses that dir (it refuses anything that is not such a dir, or is a symlink), writes the key to its `login_key` and deletes it on exit; `e2e/fixtures.ts` logs each browser context in through the real `POST /session/login`, and `mintLoginLink()` runs `python -m app.cli login-url --verify --port <port>` on the data dir to get a real single-use ticket link. One worker, one shared server: a logout ends every session of that server, so every test logs in for itself.
* Mobile: usable at 375 px width (nav collapses to bottom bar; quick-log form usable in ~30 s).

## 8. Testing requirements (all must be real tests over real SQLite)
Weekly totals (35 h / 500 min class / 600 min flex, breaks and flex never counted as work); fresh install has plans but zero records; 90 deep + 120 normal + 60 low → raw 270 / effort 165; done ≠ effort; timer pause/resume/refresh/multi-tab/restart persistence and single-active enforcement; midnight and DST splits (America/Chicago: spring-forward 2026-03-08 and 2027-03-14, fall-back 2026-11-01 and 2027-11-07); nonexistent/ambiguous local times; overlap + future rejection; plan edits never alter records; proposal idempotency; stale version, illegal field (`override`), protected-course conflicts rejected; token cannot apply; template init idempotent; backup round-trip without secrets; heatmap detail without fabricated data.

## 9. Scripts contract (`scripts/*.sh`, macOS bash 3.2 + BSD tools; tests: `backend/tests/test_scripts_*.py`, real scripts, real servers, temp data dirs)
* **Login link (LO-RT-2, LO-RT-3).** `open.sh`, `start.sh`, `demo.sh` and `dev.sh` get the link from `lo_open_login` (`_common.sh`), which runs `python -m app.cli login-url --verify --port <port>` and nothing else. The scripts never send a credential themselves (no `curl -X POST`, never the permanent key) and never print a link or open the browser for a listener that did not prove it holds `<data>/server_secret`. Exit code 5 (not verified), 2 (not set up) or 1: the CLI's zh-CN message plus a hint that names the retry command (`make open`, `make demo-open`, `bash scripts/open.sh --port 5173`) and, for 5, says not to type the login key into the page on that port. `open.sh` exits with that code. `start.sh` has already started the server by then: it keeps running, the reason is printed on stderr and the exit code stays 0 (get a link later with `make open`). `dev.sh` links to Vite (5173) and the probe goes through Vite's `/api` proxy (a dev backend accepts tickets signed for 5173). The link is single-use and valid for 90 seconds, so it is printed and opened in one go; `LEARNING_OS_NO_OPEN=1` only prints it.
* **Start lock and pid file (ops O1).** `start.sh` takes `<data>/start.lock` (a directory made with `mkdir`; it holds the holder's PID) before it looks at the pid file or the port. A second `start.sh` says which PID holds the lock and waits (up to 45 s); when it gets the lock and the first one has started the server it reports "输给了它", exits 0 and touches nothing. A lock whose PID is dead, or is alive but no longer a `start.sh` (recycled PID), is stale and is removed by renaming it first. `server.pid` is written only after `lo_wait_owned_listener` saw the process this script started (a) alive, (b) answering `/health`, and (c) as the only listener on the port (`lsof`; without `lsof` the health proof is used instead). A start whose process exits (the port was taken after all) or never becomes ready writes no pid file, stops what it started, tails the log and exits 1. The lock is released before the login link step and by the EXIT/INT/TERM trap; a start that is interrupted while waiting stops its own child. `stop.sh` mentions a start that is still in progress.
* **Log rotation (ops O9, log part).** Before a background start, `<data>/logs/server.log` bigger than 5 MB (5242880 bytes) becomes `server.log.1`, the older ones shift up, at most 3 old files stay (`LO_LOG_MAX_BYTES`, `LO_LOG_KEEP` in `_common.sh`). Backups are not touched.
* **`e2e-server.sh`** uses `E2E_DATA_DIR` (made by `playwright.config.ts`) when given, else makes its own; either way only a real directory directly under the temp root named `learning-os-e2e.XXXXXX` is accepted and removed at exit (§7).
