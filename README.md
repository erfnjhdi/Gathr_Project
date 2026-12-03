# Gathr

Gathr is a workshop enrolment backend. Instructors publish workshops with a fixed number of seats. Students enrol, and when a workshop is full they can join a waitlist. The core promise: **a seat is never double-booked, even when many students enrol at the same instant.**

Built for SOEN 387 by OmniTech.

> Status: Week 9 demo. This README covers what exists today (accounts, login, workshops, enrolment with waitlist). Sections marked "later" are placeholders and are filled in as the remaining steps land.

## What it does today

| Area | Behaviour |
|---|---|
| Accounts | Sign up as a student, log in, get a short-lived JWT (15 minutes). Passwords are stored as Argon2 hashes. |
| Roles | `student`, `instructor`, `admin`. Checked on every protected request and re-checked against the database before privileged actions. |
| Workshops | Instructors create workshops (title, start time, seats, waitlist capacity). Anyone can list and read them. Only counts are public, never student names. |
| Enrolment | A student enrols. If seats remain they are confirmed. If the workshop is full they get a clear 409, or, if they agreed with `accept_waitlist`, a waitlist spot with a position. |
| Errors | Every error is `application/problem+json` with a stable `type` and a `request_id`: validation (422), bad JSON (400), unknown path (404), wrong method (405), unexpected failures (500, no internals) and database down (503 with `Retry-After`). |
| Contract | The API is described by `openapi.json`, generated from the code and checked in CI-style tests. |

Not built yet (later): cancelling, promotion from the waitlist, idempotent replay, emails, rate limiting, containers for the API, the React console.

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
| `instructor@gathr.example.com` | instructor |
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

## Demo console (browser)

With the service running (`make run`), open **http://127.0.0.1:8000/demo/**. The page calls the real API over HTTP, same as any client.

1. Type the seed password (`SEED_PASSWORD` from your `.env`) in the top right. It is stored only in your browser.
2. **Demo script (automated)** tab: press **Run everything**. 28 scenarios run against the live service and are grouped by the four Week 9 criteria, each with a pass or fail counter:
   - **Published contract** (7): the OpenAPI document is served, public and secured routes match it, every error is `application/problem+json` with a request id, malformed JSON, unknown path, wrong method and missing `Idempotency-Key` are handled.
   - **Domain and data layers** (9): workshop creation and its validation rules, seat accounting, duplicates, full workshop with and without waitlist consent, waitlist order and position, waitlist full or disabled, unknown ids, and that public data shows counts only, never students.
   - **Contended resource** (3): a configurable crowd (default 30 students) races for 5 seats and a 5-place waitlist, ten students grab the last seat, and one student double-clicks Enrol ten times at once. Seats are never oversold.
   - **Authentication** (9): signup, no role escalation, duplicate email, weak password, JWT claims and lifetime, wrong password and unknown email look the same, missing token, tampered and forged tokens (including `alg: none`), and role checks for student, instructor and admin.
3. **Try it by hand** tab: log in as admin, instructor or a student with one click, create workshops, enrol, and watch the raw responses. The workshops table is public (every role and logged-out visitors see it) and lists the newest created first, so a workshop you just made is the first row. Try a student creating a workshop (403), an admin enrolling (403), or press "Corrupt my token" then act (401).
4. **Contract and evidence** tab: the saved 60-request concurrency proof (with and without the lock) and a live table of every operation in the contract.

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
| `make test` | Runs the whole suite (181 tests today). |
| `REQUIRE_DB=1 make test` | Same, but fails instead of silently skipping if PostgreSQL is down. Use this before a demo. |
| `make lint` | Style and common mistakes (ruff). |
| `make format` | Auto-formats the code. |
| `make openapi-check` | Fails if `openapi.json` is out of date. Run `make openapi` to regenerate it. |
| `make migrate-check` | Fails if the models and the migrations disagree. |
| `make run-unsafe` | Demo only: the service with the row lock off, on port 8001 (see Demo console). |
| `make concurrency` | The 60-request concurrency proof, with and without the lock (see below). |

Run one file: `cd backend && ../.venv/bin/pytest tests/test_enrolments_api.py -q`.

What the suites cover:

- `test_enrolments_api.py`: seats, waitlist order, full and waitlist-full, duplicates, roles, closed workshops, emails queued in the same transaction, the workshop row really being locked.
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

## Project layout

```
Gathr/
  backend/
    app/
      api/        routers, schemas, error handlers, middleware
      services/   use cases (auth, workshops, enrolments)
      domain/     pure rules, errors, roles
      data/       models, repositories, session, seed
      core/       settings, password hashing, JWT
    migrations/   Alembic migrations
    scripts/      export_openapi.py, seed.py, concurrency_check.py
    tests/
  openapi.json    the published API contract (generated)
  evidence/       saved outputs of `make concurrency`
  docker-compose.yml   PostgreSQL for development
  Makefile        every command above
  frontend/       demo console (index.html, no build step)
```

## Configuration

All settings come from environment variables or `.env` (see `.env.example`). `DATABASE_URL` and `JWT_SECRET` are required, the service refuses to start without them.

## Known limits today

- Retrying an enrolment is not idempotent yet: the `Idempotency-Key` header is required but not stored, so a retry returns `409 already_enrolled`.
- Emails are queued in the `outbox` table but nothing sends them yet.
- Login attempts are not rate limited yet.
- The 405 and 503 responses are real but not yet declared in `openapi.json`.
- Only the database runs in Docker; the API runs from your virtualenv.
