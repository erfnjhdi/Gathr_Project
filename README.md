# Gathr

**Company:** OmniTech. **Product:** Gathr. **Founder:** Erfan Jahedi (solo), SOEN 387, Section F, Fall 2026.

Gathr is a workshop enrolment backend. Instructors publish workshops with a fixed number of seats. Students enrol, and when a workshop is full they can join a waitlist. A cancelled seat is offered to the longest-waiting student automatically. The core promise: **a seat is never double-booked, even when many students enrol at the same instant.**

It is an API, not a hosted site: its clients are programs (an instructor's own landing page, a partner platform, the demo console in `frontend/`). The contract is `openapi.json`.

**Tech stack:** Python 3.10, FastAPI, SQLAlchemy 2, Alembic, PostgreSQL 16, Argon2 and JWT, structlog, pytest, Schemathesis, Docker Compose, GitHub Actions. Email goes through Mailgun in production and MailHog locally.

**Documents:** the project report is `docs/Gathr_Report.docx`, the AI assistant log is `AI_LOG.md`.

**Quick start:** `make venv`, `cp .env.example .env` (set `JWT_SECRET` and `SEED_PASSWORD`), `make up`, `make seed`. Details under "Setup" and "Run the service".

## What it does today

| Area | Behaviour |
|---|---|
| Accounts | Sign up as a student, log in, get a short-lived JWT (15 minutes). Passwords are stored as Argon2 hashes. |
| Roles | `student`, `instructor`, `admin`. Checked on every protected request and re-checked against the database before privileged actions. |
| Workshops | Instructors with an active subscription create workshops (title, start time, seats, waitlist capacity, and optionally the offer window). Anyone can list and read them. Only counts are public, never student names. |
| Enrolment | A student enrols. If seats remain they are confirmed. If the workshop is full they get a clear 409, or, if they agreed with `accept_waitlist`, a waitlist spot with a position. |
| Cancel and promote | A student (or the workshop's instructor) cancels an enrolment. The freed seat is offered to the longest-waiting student in the same transaction, with a deadline of the workshop's offer window or the time left before the workshop, whichever is shorter. The offer window is 12 hours unless the instructor chose another value (1 to 24 hours) when creating the workshop. |
| Confirm an offer | The promoted student confirms with `POST /enrolments/{id}/confirmation`. If they do not before the deadline, the sweep expires the offer and offers the seat to the next student. |
| Manage workshops | The owning instructor (with an active subscription) edits the title and waitlist capacity, cancels the workshop (cancels every enrolment and queues emails) and reads the roster. Anyone else gets 404. The offer window is fixed at creation and cannot be edited. |
| Subscriptions | An instructor needs an active subscription to create and edit workshops, and reads it with `GET /subscription`. An admin records the end date with `PUT /admin/instructors/{id}/subscription`. Cancelling, rosters and everything students do never depend on it, so a lapse never strands students. Billing is only recorded: no payment is processed. |
| Safe retries | `Idempotency-Key` on enrol and confirm: repeating the same request returns the original result with 200 instead of acting twice. |
| Errors | Every error is `application/problem+json` with a stable `type` and a `request_id`: validation (422), bad JSON (400), unknown path (404), wrong method (405), unexpected failures (500, no internals) and database down (503 with `Retry-After`). |
| Contract | The API is described by `openapi.json`, generated from the code and checked in CI-style tests. |

Not built: card payments (an admin records subscriptions by hand). The only frontend is the demo console in `frontend/`, a single HTML page.

## How it works

```
HTTP request
   |
api/        thin routers, request and response schemas, error handlers
   |
services/   one use case per method, takes the caller (Actor), owns the transaction
   |
domain/     pure rules (seat maths, who may do what). No framework imports
data/       SQLAlchemy models, repositories, migrations
```

`tests/test_architecture.py` fails if a layer imports something it should not.

### How a seat is protected

Enrolling is one database transaction:

1. Lock the workshop row with `SELECT ... FOR UPDATE`. This is a per-workshop mutex: two enrolments for the same workshop run one after the other, while different workshops never wait on each other.
2. Check the student is not already enrolled, then count seats.
3. Insert the enrolment (confirmed or waitlisted) and an outbox row for the email.
4. Commit once, which releases the lock.

Database unique indexes sit behind this as a safety net, not as the main mechanism.

Cancelling, confirming an offer and the sweep use the same lock, so a freed seat reaches the waitlist head exactly once, whoever freed it.

### The waitlist refill

```
cancel (or an offer expires)  ->  seat freed  ->  head of the waitlist becomes "offered"
offered  --confirm before the deadline-->  confirmed
offered  --deadline passes-->  expired (the sweep)  -->  next student is offered the seat
```

- An offered seat still counts as taken, so nobody else can grab it while the offer is open.
- How long the student has is the workshop's own offer window: chosen by the instructor when creating it (1 to 24 hours), the service default of 12 hours (`OFFER_WINDOW_HOURS`) if left out, and never editable afterwards. Changing the default later does not change existing workshops.
- If less than 2 hours remain before the workshop, no offer is made: the seat stays free and the instructor is told.
- The sweep runs inside `make worker` (every 30 seconds) or alone with `make sweep` (one tick). It is safe to run twice at once: each expiry re-checks its state under the workshop lock.

### Email

Every email is first written to the `outbox` table in the same transaction as the change that caused it. `make worker` sends them (SMTP to MailHog locally, Mailgun when `MAIL_BACKEND=mailgun`).

- Rows are claimed with `FOR UPDATE SKIP LOCKED` and committed as `in_flight` before sending, so no lock is held during the network call and two workers never send the same row.
- A failed send is retried quickly, then rescheduled with exponential backoff and jitter. After `MAIL_MAX_ATTEMPTS` the row is `dead`, an ALERT line is logged, and `GET /admin/outbox/dead` lists it. A permanent error (bad address, unknown template) goes dead at once.
- If a dead email was a promotion offer, the offer is expired and the next student is offered the seat, so a seat never stays held for someone who was never told.
- Rows left `in_flight` by a crashed worker are reclaimed on the next tick, including at boot.
- Each message carries a stable `Message-Id` and `X-Gathr-Idempotency-Key` (the outbox id). Delivery is at least once: a crash between sending and recording it can send twice, and the stable id lets the provider or mail client spot the copy. Mailgun does not dedupe by itself.
- See sent mail at http://127.0.0.1:8025 (`make mail-up` starts MailHog).

### Limits on requests

- A request body over 64 KiB is refused with `413 payload_too_large` before anything parses it. Chunked uploads are counted too.
- Text fields are trimmed, and control characters (including NUL, which would crash PostgreSQL) are refused with 422. Numbers and booleans must be real JSON numbers and booleans (`"5"` and `true` are not seat counts). A workshop cannot start more than 3 years out, and its offer window is 1 to 24 hours. `offset` is capped at 100000 and an `Idempotency-Key` is printable ASCII.
- Signup and login allow 10 requests a minute per client address, enrolling allows 30 a minute per user. Past that the answer is `429 rate_limited` with a `Retry-After` header. The counters live in each process's memory, so running several API processes multiplies the limit, and behind a proxy the address is the proxy's unless forwarded headers are trusted. Tune with `RATE_LIMIT_*` (see `.env.example`) or turn it off with `RATE_LIMIT_ENABLED=false`. The demo console signs up many students from one address, and logs each one in, so for local demos set `RATE_LIMIT_SIGNUP_PER_MINUTE=300` and `RATE_LIMIT_LOGIN_PER_MINUTE=300` in your `.env` (the console otherwise waits out each 429, so a full run takes ten minutes or more). Keep the enrol limit: the console's rate-limit scenario uses it. Never raise the login limit on a real deployment, it is what slows password guessing.

### Idempotency

Send a unique `Idempotency-Key` with each enrol or confirm. The key is stored with a fingerprint of the request and the response, in the same transaction as the change.

| Retry | Result |
|---|---|
| same key, same request | `200` with the original response, nothing changes |
| same key, different request (other body, other workshop, other operation) | `422 idempotency_key_reuse` |
| same key used by two different users | independent, never shared |
| earlier attempt failed (for example 409 full) | not remembered, so the retry is evaluated again |

Keys older than 24 hours are purged by the sweep.

Seat maths: `seats_remaining = seats_total - confirmed - offered`. A waitlist position is never stored, it is computed from arrival order when read.

## Requirements

- Python 3.10 or newer
- Docker Desktop (for PostgreSQL 16)
- `make`

## Setup (first time)

```bash
cd Gathr
make venv                       # creates .venv and installs dependencies
cp .env.example .env            # then edit .env, see below
make db-up                      # starts PostgreSQL in Docker
make migrate                    # creates the tables
make seed                       # creates demo accounts
```

In `.env` set at least:

- `JWT_SECRET`: 32 or more characters. Generate one with `python3 -c "import secrets; print(secrets.token_urlsafe(48))"`.
- `SEED_PASSWORD`: the password for the demo accounts (if left empty, a random one is printed once by `make seed`).

Demo accounts created by `make seed` (all use `SEED_PASSWORD`):

| Email | Role |
|---|---|
| `admin@gathr.example.com` | admin |
| `instructor@gathr.example.com` | instructor (starts with a one-year subscription) |
| `student1@gathr.example.com` | student |
| `student2@gathr.example.com` | student |

## Run the service

```bash
make db-up      # if the database is not already running
make run        # http://127.0.0.1:8000  (demo console at /demo/)
```

- Interactive docs (try requests in the browser): http://127.0.0.1:8000/api/docs
- All endpoints live under `/api`.

Stop it with `Ctrl+C`. `make db-down` stops PostgreSQL and keeps the data. `make db-reset` wipes the database and rebuilds it (then run `make seed` again).

### The whole stack in containers

```bash
make up         # builds the image, starts database, api, worker and MailHog
make logs       # follow the api and worker logs
make down       # stop everything (the data stays in its volume)
```

The api listens on http://127.0.0.1:8000 and the MailHog inbox is at http://127.0.0.1:8025. The api applies the migrations when it starts and the worker waits until the api reports ready. Both run as a non-root user from one image and print JSON logs. `JWT_SECRET` must be in `.env`. Stop the containers before using `make run`, they share port 8000. For a real deployment set `ENV=production`, which also stops serving the demo console.

### Health and logs

- `GET /healthz` says the process is up and touches nothing else. `GET /readyz` also checks the database and that the schema is at the latest migration (503 with the failing check when not). Both are outside `/api` and the contract.
- Every request writes one log line (method, path, status, duration, request id). The request id is also in the `X-Request-ID` header and in every error body, and lines the worker writes about an email carry the id of the request that queued it, so one id finds the whole story. `LOG_JSON=true` gives JSON lines, the default is readable text. Query strings and headers are never logged.

## Demo console (browser)

With the service running (`make run`), open **http://127.0.0.1:8000/demo/**. The page calls the real API over HTTP, same as any client.

1. Type the seed password (`SEED_PASSWORD` from your `.env`) in the top right. It is stored only in your browser.
2. **Demo script (automated)** tab: press **Run everything**. 44 scenarios run against the live service in six groups, each with a pass or fail counter. Groups 1 to 4 are the original Week 9 criteria, groups 5 and 6 cover everything built after:
   - **Published contract** (7): the OpenAPI document is served, public and secured routes match it, every error is `application/problem+json` with a request id, malformed JSON, unknown path, wrong method and missing `Idempotency-Key` are handled.
   - **Domain and data layers** (9): workshop creation and its validation rules, seat accounting, duplicates, full workshop with and without waitlist consent, waitlist order and position, waitlist full or disabled, unknown ids, and that public data shows counts only, never students.
   - **Contended resource** (3): a configurable crowd (default 30 students) races for 5 seats and a 5-place waitlist, ten students grab the last seat, and one student double-clicks Enrol ten times at once. Seats are never oversold.
   - **Authentication** (9): signup, no role escalation, duplicate email, weak password, JWT claims and lifetime, wrong password and unknown email look the same, missing token, tampered and forged tokens (including `alg: none`), and role checks for student, instructor and admin.
   - **Waitlist, offers and retries** (7): cancelling a seat offers it to the waitlist head with a `promotion_deadline` that matches the workshop's offer window, the offer window itself (chosen at creation, bounds, locked afterwards, drives the deadline), confirming an offer and retrying the confirmation, someone else's enrolment looking exactly like an unknown one (404), idempotent enrol (replay, key reuse, per-user keys), cancelling twice and instructor cancel, and students reading only their own enrolments.
   - **Management and operations** (9): owner-only workshop edit, the roster, cancelling a workshop, the `instructor_id` filter, the instructor subscription (ending it blocks creating and editing but not students, cancelling or the roster, then renewing it), the admin dead-email list, hostile input (413, NUL bytes, wrong types), rate limiting (429 with `Retry-After`) and the health probes.
3. **Try it by hand** tab: log in as admin, instructor or a student with one click, create workshops (with an optional offer window), enrol, check or record an instructor subscription, and watch the raw responses. The workshops table is public (every role and logged-out visitors see it) and lists the newest created first, so a workshop you just made is the first row. Try a student creating a workshop (403), an admin enrolling (403), or press "Corrupt my token" then act (401).
4. **Contract and evidence** tab: the saved 60-request concurrency proof (with and without the lock), the contract diff against v1, and a live table of every operation in the contract.

On the **Try it by hand** tab, a student can also see **My enrolments** (status, waitlist position, the deadline of an offer) with Cancel and Confirm buttons, and the workshops table can be filtered by instructor. To watch the main story: log in as Student 1, enrol in a one-seat workshop, log in as Student 2 and join its waitlist, switch back and cancel, then switch to Student 2 and confirm the offer.

To watch the concurrency scenarios fail on purpose, start the lock-less server in a second terminal with `make run-unsafe`, open **http://127.0.0.1:8001/demo/**, enter the seed password and run the concurrency group: seats get oversold (for example 6 confirmed in 5 seats) and requests fail with 500. Never run this mode outside a demo.

Notes: a browser sends at most about 6 requests at once to one server, so the in-page race is real but gentler than `make concurrency` (60 simultaneous requests). The scenarios create workshops and `demo-...@example.com` students in the dev database; `make db-reset` clears them.

## Try it by hand (curl)

```bash
B=http://127.0.0.1:8000/api

# 1. log in as the instructor and create a workshop
IT=$(curl -s -X POST $B/auth/token -H 'content-type: application/json' \
  -d '{"email":"instructor@gathr.example.com","password":"<SEED_PASSWORD>"}' \
  | python3 -c 'import sys,json;print(json.load(sys.stdin)["access_token"])')

curl -s -X POST $B/workshops -H "Authorization: Bearer $IT" -H 'content-type: application/json' \
  -d '{"title":"Pottery basics","starts_at":"2027-01-15T18:00:00Z","seats_total":2,"waitlist_capacity":2}'

# 2. anyone can list workshops (no token) and copy an id
curl -s $B/workshops

# 3. log in as a student and enrol
ST=$(curl -s -X POST $B/auth/token -H 'content-type: application/json' \
  -d '{"email":"student1@gathr.example.com","password":"<SEED_PASSWORD>"}' \
  | python3 -c 'import sys,json;print(json.load(sys.stdin)["access_token"])')

curl -s -X POST $B/workshops/<WORKSHOP_ID>/enrolments \
  -H "Authorization: Bearer $ST" -H 'Idempotency-Key: any-unique-string' \
  -H 'content-type: application/json' -d '{}'
```

Things worth trying:

- Enrol twice with the same student: `409 already_enrolled`.
- Fill all seats with different students: the next one gets `409 workshop_full`. Send `{"accept_waitlist": true}` to join the waitlist instead (you get a `waitlist_position`).
- Use the instructor token to enrol: `403`. Send no token: `401`.
- Sign up a new student with `POST /auth/signup` (name, email, password of 8 or more characters).

## Tests

PostgreSQL must be running (`make db-up`). Tests create and use their own databases (`gathr_test` and `gathr_test_migrations`), so your dev data is never touched.

| Command | What it does |
|---|---|
| `make test` | Runs the whole suite (582 tests today). |
| `REQUIRE_DB=1 make test` | Same, but fails instead of silently skipping if PostgreSQL is down. Use this before a demo. |
| `make lint` | Style and common mistakes (ruff). |
| `make format` | Auto-formats the code. |
| `make openapi-check` | Fails if `openapi.json` is out of date. Run `make openapi` to regenerate it. |
| `make migrate-check` | Fails if the models and the migrations disagree. |
| `make run-unsafe` | Demo only: the service with the row lock off, on port 8001 (see Demo console). |
| `make contract-diff` | Proves `openapi.json` only adds to the frozen v1 contract (see Contract evolution). |
| `make conformance` | Schemathesis against the running service, once per caller (see Conformance). |
| `make concurrency` | The 60-request concurrency proof, with and without the lock (see below). |
| `make worker` | The background worker: sends queued emails and runs the deadline sweep. |
| `make worker-once` | One email tick, then exit. |
| `make sweep` | One sweep tick, then exit. |
| `make mail-up` / `make mail-down` | Start or stop MailHog (inbox at http://127.0.0.1:8025). |

Run one file: `cd backend && ../.venv/bin/pytest tests/test_enrolments_api.py -q`.

What the suites cover:

- `test_enrolments_api.py`: seats, waitlist order, full and waitlist-full, duplicates, roles, closed workshops, emails queued in the same transaction, the workshop row really being locked.
- `test_workshop_management_api.py`: edit, cancel a workshop, roster, owner-only rules, lowering the waitlist capacity never evicts.
- `test_cancel_confirm_api.py`: cancel and promote, the offer deadline and floor, confirm, and foreign ids getting 404.
- `test_idempotency_api.py`: replay, key reuse, per-user keys, concurrent identical requests, losing a race rolls everything back.
- `test_sweep.py`: expiring overdue offers, one promotion per freed seat, two overlapping sweeps, key purge.
- `test_authorization_api.py`: reading your own enrolments, foreign ids giving 404, the roster and workshop owner rules, and every protected route against missing, forged and expired tokens and stale accounts.
- `test_input_safety.py`: oversized and odd bodies, NUL bytes, huge numbers, far-future dates, bad ids and query values, odd headers.
- `test_rate_limit.py`: the limiter on a fake clock, then 429 on login, signup and enrol.
- `test_races.py`: real concurrent requests for the last waitlist slot, a cancellation against new enrolments, double cancels, and confirm against cancel (they fail when the row lock is removed).
- `test_observability.py`: health probes, JSON logs with request ids (including the worker's), the production switch for the demo console.
- `test_mail.py`: templates, the Mailgun and SMTP senders, error classification, header injection, the API key staying out of logs.
- `test_outbox.py`: claiming, two workers never double-send, retries, dead-letter, compensation, stale reclaim, crashes mid-send and after send.
- `test_admin_outbox_api.py`: the admin dead-email list and its access rules.
- `test_workshops_api.py`, `test_auth_api.py`, `test_security.py`: creation rules, public reads, signup, login, token tampering.
- `test_repositories.py`, `test_constraints.py`, `test_migrations.py`: the data layer and migrations (including upgrade then downgrade).
- `test_domain.py`: pure business rules.
- `test_error_model.py`: every error path uses the same shape, never leaks internals or submitted values, and the database-down case.
- `test_concurrency.py`: 60 simultaneous enrolments against the running service, with and without the lock.
- `test_demo_page.py`: the demo console and evidence are served and stay out of the contract.
- `test_contract.py`, `test_architecture.py`: the published contract and the layering rules.

### Concurrency proof

```bash
make concurrency
```

Starts the real service on a throwaway database (`gathr_concurrency`), creates 60 students, and sends 60 enrolments at the same instant for a workshop with 10 seats and a waitlist of 10. It runs twice and saves the output to `evidence/`:

| Run | Row lock | Expected and observed |
|---|---|---|
| `evidence/concurrency_protected.txt` | on (normal) | exactly 10 confirmed, 10 waitlisted, 40 rejected with 409, no errors |
| `evidence/concurrency_unprotected.txt` | off | breaks: seats oversold (for example 16 confirmed in 10 seats) and 500 errors |

The unprotected run uses `UNSAFE_DISABLE_WORKSHOP_LOCK=true`, which exists only for this demo and makes the service refuse to start when `ENV=production`. Both runs are also part of `make test` (`tests/test_concurrency.py`), and the exit code of each run says whether it behaved as expected for its mode. Run one mode by hand: `cd backend && ../.venv/bin/python scripts/concurrency_check.py --mode protected` (or `unprotected`).

### Conformance

```bash
make conformance
```

Starts the real service on a throwaway database (`gathr_conformance`, rate limits off) and runs [Schemathesis](https://schemathesis.readthedocs.io) against `openapi.json` four times: anonymous, student, instructor and admin. It generates thousands of requests (valid and invalid) and checks status codes, response bodies, content types, `Allow` headers and that nothing ever returns a 5xx. Output is saved to `evidence/conformance.txt`. `--examples N` (default 40) sets how many cases per operation.

Settings are in `backend/schemathesis.toml`. Two things are deliberate: the stateful phase is off (DELETE here cancels and the record stays readable, and a reused `Idempotency-Key` is a designed 422, both covered by their own tests), and a few operations may answer 422 to a valid-looking body, because the rule depends on the clock or on earlier requests (a start time in the past, a reserved email domain, a reused key).

### Contract evolution (v1 to the current contract)

`backend/contract/openapi_v1.json` is the frozen first contract. Two rounds of additive changes followed and nothing else. v1.1:

- `GET /workshops` takes an optional `instructor_id` filter (same `usr_` id format, 422 if malformed, unknown id gives an empty page, `total` follows the filter).
- Enrolment responses carry an optional `promotion_deadline`: the time by which an offered seat must be confirmed. It is present only while the status is `offered`, otherwise null.

v1.2:

- `POST /workshops` takes an optional `offer_window_hours` (1 to 24). Workshop responses carry it. It cannot be edited: `PATCH` refuses it with a 422.
- `GET /subscription` (instructor) and `PUT /admin/instructors/{id}/subscription` (admin) are new operations.

`make contract-diff` compares the two files and exits 1 on anything that could break a v1 client: a removed path, operation, parameter, response status or property, a changed type or constraint, or a new required request field. Its output is saved to `evidence/contract_diff.txt` (16 additions, 0 breaking changes). `tests/test_contract_evolution.py` also tries seven deliberate breakages to prove the checker catches them, and replays an idempotency record stored before the field existed. The Schemathesis run is unchanged and still passes.

### Continuous integration

`.github/workflows/ci.yml` runs on every push and pull request: lint, the contract and migration checks, the whole suite, the concurrency proof, the Schemathesis run, and a job that builds and starts the compose stack and waits for `/readyz`.

## Project layout

```
Gathr/
  backend/
    app/
      api/        routers, schemas, error handlers, middleware
      services/   use cases (auth, workshops, enrolments, promotion, billing, idempotency)
      worker/     email worker and deadline sweep (python -m app.worker.main)
      domain/     pure rules, errors, roles
      data/       models, repositories, session, seed
      core/       settings, password hashing, JWT
    migrations/   Alembic migrations
    contract/     openapi_v1.json, the frozen first contract
    scripts/      export_openapi.py, contract_diff.py, conformance_check.py, concurrency_check.py, seed.py
    tests/
  openapi.json    the published API contract (generated)
  evidence/       saved outputs of the concurrency proof, conformance run and contract diff
  docs/           the project report (Word file) and the architecture diagram
  Dockerfile, docker-compose.yml   the image, and database, api, worker and MailHog
  Makefile        every command above
  frontend/       demo console (index.html, no build step)
```

## Configuration

All settings come from environment variables or `.env` (see `.env.example`). `DATABASE_URL` and `JWT_SECRET` are required, the service refuses to start without them.

## Known limits today

- Subscriptions are recorded by an admin, not paid for online: there is no card payment, invoice or renewal reminder. A payment provider would call the same service after a successful charge.
- A subscription date is stored in UTC and limited to the years 2000 to 2100; an earlier or later date is stored as the nearest limit.
- `GET /enrolments` is not paginated (a student has few enrolments).
- A confirm that arrives after the deadline but before the sweep runs is refused with `409 offer_not_available`; the offer is expired on the next sweep tick (30 seconds by default).
- No reminder email before a workshop starts.
- Rate limits are per process (see Limits on requests).
- The 405 and 503 responses are real but not yet declared in `openapi.json`.
- The worker has no health check of its own (it has no port); watch its logs.
