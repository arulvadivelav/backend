# Easy Company FastAPI backend

Local-development backend for the Easy Company mobile prototype. It uses FastAPI,
PostgreSQL, SQLAlchemy async, Alembic, and file-backed PDF storage.

## Start with Docker Compose

1. Copy `.env.example` to `.env` and keep its values local:

   ```powershell
   Copy-Item .env.example .env
   ```

2. From this `backend` directory, start the services:

   ```powershell
   docker compose up --build -d
   ```

   The API applies the initial Alembic migration before starting. Check
   `http://localhost:8000/health/ready` and open `http://localhost:8000/docs`.

3. Use this local demo token for protected endpoints:

   ```text
   local-demo-token-change-before-use
   ```

   Send it as `Authorization: Bearer <token>`. For example:

   ```powershell
   Invoke-RestMethod http://localhost:8000/api/v1/master-data `
     -Headers @{ Authorization = "Bearer local-demo-token-change-before-use" }
   ```

   The demo business starts with no workers, places, or work types. Create a
   place and work type through `/api/v1/master-data/places` and
   `/api/v1/master-data/work-types` before recording work.

Stop containers without deleting local database/PDF data with
`docker compose down`. The named volumes retain PostgreSQL and uploaded PDFs.
To intentionally remove that demo data, run `docker compose down -v`.

## Local Python development

Start the PostgreSQL service from this directory, then run the API locally:

```powershell
docker compose up -d postgres
uv sync --group dev
uv run alembic upgrade head
uv run uvicorn backend.main:app --app-dir src --reload
```

The local database is available at `localhost:5433`; set `DATABASE_URL`,
`DEMO_TOKEN`, and `AUTH_SECRET` in `.env` if you use different local connection
details. Use `uv run pytest` and
`uv run ruff check` to validate changes.

To use Supabase, set `SUPABASE_DATABASE_URL` in `backend/.env` to the
PostgreSQL connection URI from Supabase. This setting takes precedence over
`DATABASE_URL` for the API and Alembic migrations, both in Docker Compose and
when running the API directly on the host. The URI may use `postgresql://` and
`sslmode=require`; the backend converts these to the asyncpg driver and SSL
option it needs. Keep the URI private and restart the API with
`docker compose up --build -d api`.

## API outline

- `POST /api/v1/auth/register` creates an owner and company; `POST
  /api/v1/auth/login` authenticates an owner. `GET /api/v1/owner/profile`
  returns the authenticated owner and company information.
- `GET/POST /api/v1/workers`; `GET /api/v1/workers/{id}`; update status with
  `PATCH /api/v1/workers/{id}/status`.
- `GET/POST /api/v1/master-data/places`,
  `GET/POST /api/v1/master-data/work-types`, and
  `GET /api/v1/master-data`; status updates are available under each master
  data item.
- `GET/POST /api/v1/salary-rates` lists and records work-type rates effective
  from a date.
- `GET/POST /api/v1/work` records work sessions and snapshots the applied rate.
- `GET/POST /api/v1/advances`; `DELETE /api/v1/advances/{id}` soft-deletes an
  advance. Advances and payments can optionally reference a work place.
- `GET/POST /api/v1/payments`; `POST /api/v1/payments/{id}/reverse?reason=...`
  records a linked negative reversal instead of deleting the original.
- `GET/POST /api/v1/adjustments`, `GET/POST /api/v1/expenses`, and
  `GET /api/v1/dashboard`.
- `POST /api/v1/statements/preview` previews filtered totals,
  `POST /api/v1/statements/generate` creates a basic PDF, and
  `POST /api/v1/statements/upload` stores a PDF exported by the mobile app.
  `GET /api/v1/statements` lists saved documents and
  `GET /api/v1/statements/{id}/pdf` downloads one.

API responses are read directly from PostgreSQL without a cache. PDF bytes live
under `PDF_STORAGE_PATH`; only document metadata and a relative storage path
are kept in PostgreSQL.

## Business rules and known limits

- Pending balance follows the mobile app's current calculation:
  `earned + bonuses/corrections - advances - work deductions - net payments -
  salary deductions`. Reversal rows are negative payments and therefore net
  against the original payment.
- The workflow documents leave salary-rate precedence unresolved. The current
  proposed behavior is: an explicit rate on a work entry wins; otherwise the
  latest applicable work-type rate is used; otherwise the worker's default
  rate is used. Work entries retain a rate snapshot. Confirm this assumption
  before using the backend for real payroll.
- Payroll settlement semantics are unresolved in the source workflows, so
  settlement automation is not implemented. Corrections can be positive or
  negative. Overpayments and deductions greater than earnings require an
  explicit confirmation flag.
- Statement payment-status filtering remains unimplemented; the workflows
  leave payment-status rules open.
- Place/work-type filters narrow work entries. New advances and payments can
  be assigned to a place; existing ledger records and unassigned new records
  remain unassigned. Adjustments remain worker-wide.
- Owner passwords are PBKDF2-hashed and owner access tokens are signed using
  `AUTH_SECRET`. The static demo bearer token remains available for local
  development. This starter has no roles, refresh tokens, password-reset
  workflow, or production token revocation; configure secret storage, HTTPS,
  secure client token storage, and production authorization before deployment.
- Generated PDFs use ReportLab's built-in font unless `PDF_FONT_PATH` points to
  a Unicode TTF font. The built-in-font output labels money as `INR`; configure
  a suitable font for the rupee symbol and Tamil/non-Latin business or worker
  names. Alternatively upload the mobile app's PDF, which preserves its own
  font handling. PDF uploads are capped at 15 MiB and checked for a PDF
  signature.
- This is a development starter. Before deployment, replace demo credentials,
  use a secret manager, implement real user/business authorization, review
  retention/backups and file access, configure TLS and trusted CORS origins,
  and apply production migrations and monitoring.

The Expo app in `../easy-company-app/` is wired to these endpoints when
`EXPO_PUBLIC_API_URL` and `EXPO_PUBLIC_DEMO_TOKEN` are configured. Its API URL
must be reachable from the device running Expo; use `10.0.2.2` for an Android
emulator, `localhost` for web/iOS simulator, or the development computer's LAN
address for a physical phone. See the app README for setup details.