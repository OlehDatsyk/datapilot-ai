# DataPilot AI - Instructions

Contents: [Run with Docker](#run-it-with-docker-recommended) · [Local development](#local-development) ·
[Tests and checks](#tests-and-checks) · [Using the app](#using-the-app) · [Enable AI](#enable-ai) ·
[Configuration](#configuration) · [Deploy to Render](#deploy-to-render) · [Operations](#operations) ·
[Troubleshooting](#troubleshooting)

Requirements: Docker Desktop for the one-click start. For development without Docker for the app:
Python 3.12+, Node.js 22+ and PostgreSQL 14+ (a Docker container is easiest).

## Run it with Docker (recommended)

Double-click **`Start App.bat`** (Windows) or **`Start App (Mac).command`** (macOS; the first time,
right-click → Open). The script:

1. checks that Docker is running,
2. creates `.env` with a random `JWT_SECRET_KEY` and `POSTGRES_PASSWORD`, only if `.env` does not exist yet,
3. runs `docker compose up -d --build` (the first build takes a few minutes), and
4. opens http://localhost:8098 once the app is ready.

Stop with `docker compose down`. Accounts are kept in the `pgdata` volume and uploaded files in the `files`
volume. `docker compose down -v` **deletes both**. To use another port, set `DP_PORT` in `.env`.

To run imports and reports in a separate container, set `EMBEDDED_WORKER=false` in `.env` and start with
`docker compose --profile worker up -d --build`.

## Local development

```bash
# 1. PostgreSQL on 127.0.0.1:5464 (matches .env.example and the tests)
docker run -d --name datapilot-db -e POSTGRES_USER=datapilot -e POSTGRES_PASSWORD=datapilot \
  -e POSTGRES_DB=datapilot -p 127.0.0.1:5464:5432 postgres:17-alpine
docker exec datapilot-db createdb -U datapilot datapilot_test

# 2. Backend (http://localhost:8000, API docs at /api/docs in development)
cd backend
python -m venv .venv
.venv\Scripts\activate            # Windows
# source .venv/bin/activate       # macOS / Linux
pip install -e ".[dev,s3]"
alembic upgrade head
uvicorn app.main:get_app --factory --reload --port 8000

# 3. Frontend (http://localhost:5173, proxies /api to port 8000)
cd frontend
npm ci
npm run dev
```

Without a `.env` the backend uses development defaults, including an insecure JWT secret that is **refused
when `APP_ENV=production`**. Copy `.env.example` to `.env` to change anything.

## Tests and checks

```bash
cd backend
pytest -q                     # needs the datapilot_test database (or TEST_DATABASE_URL); AI is simulated
ruff check . && ruff format --check .
mypy app
bandit -r app -ll -q
alembic check                 # models and migrations agree
pip-audit --skip-editable

cd ../frontend
npm run lint && npm run typecheck && npm test && npm run build
npm audit --omit=dev
```

Smoke-test a running deployment. The script registers a throwaway account, uploads small CSV, Excel and JSON
files with known results, checks every main feature and deletes its workspace. It never uses AI.

```bash
python backend/scripts/smoke_test.py http://localhost:8098
```

## Using the app

1. **Create an account.** You get your own workspace as its owner.
2. **Upload a file**, or click *Try sample data* on the Datasets page for a synthetic dataset with deliberate
   errors. *Import options* sets the delimiter, encoding or sheet if the detection is wrong.
3. **Profile** shows problems per column and how the quality score is calculated.
4. **Clean**: add suggested steps or your own, click *Preview result*, then *Apply as new version*. Under
   **History** you can make any version current again.
5. **Charts**: choose a type and columns, add filters, then save or download the chart.
6. **Analyst**: ask a question. Examples that work without AI:
   - *Which region has the highest revenue?*
   - *How did revenue change per month?*
   - *Which columns have missing values?*
   - *Are there unusual values in unit_price?*
   - *What are the top 5 products by quantity?*
7. **Reports**: pick a dataset and a title. The report page offers the PDF.
8. **Export** on the dataset page: Excel, CSV that is safe for spreadsheets, CSV with exact values, or the
   original file.
9. **Team**: Settings → Members. Add people who already have an account.

| Action | Member | Admin | Owner |
|---|:-:|:-:|:-:|
| View, upload, clean, chart, ask, report, export | ✓ | ✓ | ✓ |
| Delete datasets, charts, conversations and reports | own | ✓ | ✓ |
| Workspace settings (name, AI), members, audit log | | ✓ | ✓ |
| Manage admins and owners, delete the workspace | | | ✓ |

**Formulas** in calculated columns use column names, numbers, text in quotes and `+ - * / ^`, comparisons,
`and`, `or`, `not`. Put names with spaces in brackets: `[unit price] * quantity`. The editor lists the
functions, for example `round`, `if`, `coalesce`, `year`, `days_between`.

## Enable AI

AI is optional and **billed by the provider**. Set one key (or several) in `.env` or on Render:

```
AI_PROVIDER=auto            # auto = first provider with a key; or anthropic / openai / gemini / none
ANTHROPIC_API_KEY=...       # model: ANTHROPIC_MODEL (default claude-opus-5-5)
OPENAI_API_KEY=...          # model: OPENAI_MODEL (default gpt-4.1-mini)
GEMINI_API_KEY=...          # model: GEMINI_MODEL (default gemini-2.5-flash)
AI_REQUESTS_PER_DAY_PER_WORKSPACE=60
```

Restart the app. Settings → Usage & limits then shows the provider. In Settings → Workspace an admin can turn
AI off, or stop it from receiving text values and value ranges. Column names, types, counts and computed
numbers are still sent. If a request to the provider fails, the built-in analyst answers and the answer says
so.

## Configuration

`.env.example` documents the most important variables. All limits are environment variables.

| Variable | Default | Meaning |
|---|---|---|
| `DATABASE_URL` | local development database | PostgreSQL connection |
| `JWT_SECRET_KEY` | none in production | random, at least 32 characters |
| `STORAGE_BACKEND` | `local` | `local`, `database` or `s3` |
| `STORAGE_DIR` | `./data/storage` | private directory for `local`; must be persistent |
| `S3_BUCKET`, `S3_REGION`, `S3_ENDPOINT_URL`, `S3_ACCESS_KEY_ID`, `S3_SECRET_ACCESS_KEY` | empty | private bucket for `s3` |
| `MAX_UPLOAD_MB`, `MAX_ROWS`, `MAX_COLUMNS` | 50, 2,000,000, 300 | size of one dataset |
| `MAX_CONCURRENT_QUERIES` | 3 | analyses at the same time; more wait, then get "busy" |
| `MAX_STORAGE_MB_PER_WORKSPACE` | 2048 | originals and all versions together |
| `EMBEDDED_WORKER`, `WORKER_CONCURRENCY` | true, 1 | worker in the web process |
| `REGISTRATION_ENABLED` | true | `false` closes sign-up |

## Deploy to Render

`render.yaml` describes one Docker web service (`plan: free`) that serves the web UI and API and runs the
worker, plus one free PostgreSQL database. The free plan has no persistent disk, so uploaded files are stored
**in the database**. Redis is not needed: the job queue is in PostgreSQL too.

1. Sign in at https://dashboard.render.com.
2. **New → Blueprint** → connect the `datapilot-ai` repository → Blueprint path `render.yaml`.
3. Render lists the service `datapilot-ai` and the database `datapilot-db`, both **Free**. The AI keys are
   optional; leave them empty for a free deployment. Click **Apply**.
4. Wait for the first build. Render generates `JWT_SECRET_KEY`. The app uses Render's own URL, and the
   container applies the database migrations when it starts.
5. Open the URL that Render shows, create an account and try the sample data, or run
   `python backend/scripts/smoke_test.py https://<service>.onrender.com`.
6. Set `REGISTRATION_ENABLED=false` under **Environment** once your accounts exist, unless you want open
   sign-up.

**Free-plan limits** (https://render.com/docs/free): the service sleeps after 15 minutes without traffic and
then needs about a minute to wake up. The free database expires 30 days after creation, holds 1 GB, and each
account can have one. The Blueprint lowers the upload limits to 10 MB and 200,000 rows to fit into 512 MB of
memory.

If your free database is already in use, or the data should last longer, choose the Blueprint path
**`render-external-db.yaml`** and paste the SSL connection string of an external PostgreSQL, for example from
Neon or Supabase.

**On a paid plan:** upgrade the database, then either set `STORAGE_BACKEND=s3` with a private bucket, or add a
Render disk and set `STORAGE_BACKEND=local` with `STORAGE_DIR` on that disk. Raise the limits to match the
memory. Existing files are not moved when you change the backend, so switch before you upload data. A separate
Render *Background Worker* uses the same image with the start command `/app/start.sh worker`. It needs
`database` or `s3` storage, because a Render disk belongs to one service.

## Operations

- **Health**: `/api/health` (liveness) and `/api/health/ready` (database, migration, queued jobs, storage, AI).
- **Migrations** run when the container starts. Set `SKIP_MIGRATIONS=true` on extra workers.
- **Backups**: back up PostgreSQL and, with `local` or `s3` storage, the files. They belong together.
- **Jobs** survive restarts. A job whose worker disappeared is picked up again, at most three times.
- **Several web instances** need `database` or `s3` storage. Rate limits are counted per instance.

## Troubleshooting

| Symptom | Fix |
|---|---|
| The app refuses to start in production | Set a random `JWT_SECRET_KEY` with at least 32 characters. |
| Port 8098 is in use | Set `DP_PORT` in `.env`. |
| Everything is in one column after a CSV import | Upload again and choose the delimiter under *Import options*. |
| Letters such as ł or ї are wrong | Choose the encoding under *Import options*, often Windows-1250 or Windows-1251. |
| "formula cell(s) have no saved result" | Open the workbook in Excel, save it and upload it again. |
| Old `.xls` file is refused | Save it as `.xlsx` or CSV. |
| Datasets stay queued | The worker is not running: check `EMBEDDED_WORKER`, or start `python -m app.worker`. |
| "The server is busy" | Too many analyses at once. Try again, or raise `MAX_CONCURRENT_QUERIES` if memory allows. |
| A formula cannot find a column with `[` or `]` in its name | Rename the column first. |
