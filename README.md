# DataPilot AI

Upload a CSV, Excel or JSON file, see what is wrong with it, clean it without losing the original, chart it,
ask questions in plain language, and export the data or a PDF report. Every figure is calculated from your
rows by a fixed analysis engine, never written by a language model.

![CI](https://github.com/OlehDatsyk/datapilot-ai/actions/workflows/ci.yml/badge.svg)

> **Status: v1.0.0, a tested portfolio/MVP project.** The AI providers have only been tested with simulated
> responses, and no public deployment exists yet. [PROJECT_REVIEW.md](PROJECT_REVIEW.md) lists what was
> tested, what the audit found and the known limitations.

![Data profile with a data-quality score of 99 out of 100](docs/screenshots/profile.png)

## What it does

**Datasets**
- CSV, XLSX and JSON (an array of objects, one object per line, or an object that contains such an array).
  Encoding, delimiter and column types are detected; you can override the first two.
- Types come from the **whole** column, not from a sample. Anything that had to be changed or could not be
  read is reported in the import notes.
- The uploaded file is kept byte for byte. Each cleaning run creates a new, immutable version, and you can
  return to an earlier one at any time.
- Preview with paging, search, sorting and column selection, even for large files.

**Profile and cleaning**
- Missing values, duplicates, invalid values, spelling variants, unusual values and statistics per column.
- A data-quality score out of 100 that shows how each part is calculated.
- Remove duplicates, handle missing values, change types, filter, sort, rename or remove columns,
  calculated columns, normalise text or numbers, replace values. A preview on the full dataset says how many
  cells or rows each step changes before anything is saved.

**Charts**
- Bar, line, pie, scatter, histogram and time series, with filters. Download as PNG, SVG or CSV.
- Below each chart: how many rows it is based on and how many were excluded, and why. Incomplete first or
  last periods, combined "Other" groups, gaps and groups that differ only in spelling are pointed out.

![Bar chart with a note about inconsistent spellings](docs/screenshots/charts.png)

**Analyst**
- Ask about totals, rankings, trends, gaps, distributions, correlations or unusual values. A question becomes
  a plan of operations from an allowlist; the engine runs it and shows the answer with its table and chart.
- If the dataset cannot answer the question, it says so instead of guessing.
- **Works without an AI key**: a built-in planner understands common question patterns. With a key for
  Anthropic, OpenAI or Google Gemini, freer wording is understood.

![Answer to "Which region has the highest revenue?"](docs/screenshots/analyst.png)

**Reports and exports**
- Reports with calculated facts, tables and charts, plus an optional, separately labelled AI interpretation.
  PDF download.
- Data as XLSX or CSV. The default CSV neutralises values that a spreadsheet would run as formulas; an
  exact variant is available too.

**Teams**
- Workspaces with owner, admin and member roles, an audit log, and usage limits per workspace. Other
  workspaces' data always returns 404.

## How AI is kept in check

The model receives column names, types and summary statistics, never the file. It can only choose from fixed
operations, and each plan is validated before it runs. When it words the result, each statement is checked
against the computed results, and statements with figures that do not match are dropped. An admin can stop
text values from being sent or turn AI off. No generated code is ever executed. See
[SECURITY.md](SECURITY.md#ai).

## Quick start

**Docker (Windows or macOS):** install Docker Desktop and double-click **`Start App.bat`** or
**`Start App (Mac).command`**. It creates a `.env` with random secrets, builds the image and opens
http://localhost:8098. Create an account and click **Try sample data**.

Manual equivalent:

```bash
cp .env.example .env    # then set JWT_SECRET_KEY and POSTGRES_PASSWORD to random values
docker compose up --build
```

Development without Docker, AI keys, configuration and deployment are covered in
[INSTRUCTION.md](INSTRUCTION.md).

## Deploy to Render

[`render.yaml`](render.yaml) is a Blueprint for Render's **free** plan: one Docker web service (web UI, API
and worker) and one PostgreSQL database that also stores the files. In the Render Dashboard choose
**New → Blueprint** and connect this repository. If your free database is already in use, deploy
[`render-external-db.yaml`](render-external-db.yaml) with an external PostgreSQL. Steps and free-plan limits:
[INSTRUCTION.md](INSTRUCTION.md#deploy-to-render).

The Blueprint has not been deployed yet. Its exact settings were tested locally in a container limited to
512 MB of memory.

## Architecture

```
React + TypeScript + Vite + Tailwind (Radix, Recharts, TanStack Query)
        │  same origin; access token in memory, rotating httpOnly refresh cookie
FastAPI (Pydantic 2, SQLAlchemy 2, Alembic) ── PostgreSQL: accounts, metadata, audit log, job queue
        │                                  └─ files: private directory, PostgreSQL or S3-compatible bucket
Worker (thread in the web process, or `python -m app.worker`): imports, cleaning, reports
        │
Polars on Parquet (lazy and streaming): profile, transformations, charts, analysis engine
        │
Optional AI provider (Anthropic, OpenAI, Gemini): plans and wording only
```

| Path | Contents |
|---|---|
| `backend/app/data` | import, type detection, profiling, cleaning, charts, analysis engine, exports |
| `backend/app/ai` | built-in planner, AI providers, plan validation, grounding checks |
| `backend/app/routers`, `services` | HTTP API, jobs, storage, reports, limits, audit log |
| `backend/app/samples` | the synthetic sample dataset (no real people or orders) |
| `backend/tests` | pytest suite (real PostgreSQL, AI simulated) |
| `frontend/src` | React app |
| `Dockerfile`, `docker-compose.yml`, `render*.yaml` | deployment |

## Quality

- Backend: 234 tests against PostgreSQL, including hand-calculated expected results, plus Ruff, mypy, Bandit,
  pip-audit and an Alembic drift check. Frontend: 28 tests, ESLint, TypeScript, build and npm audit.
- CI runs all of this and an end-to-end smoke test of the Docker stack. It needs no credentials and never
  calls a paid AI service.

## Documentation

- [INSTRUCTION.md](INSTRUCTION.md): setup, usage, configuration, deployment, operations
- [SECURITY.md](SECURITY.md): security model and how to report a vulnerability
- [PROJECT_REVIEW.md](PROJECT_REVIEW.md): audit results and known limitations
- [CHANGELOG.md](CHANGELOG.md)

## License

[MIT](LICENSE)
