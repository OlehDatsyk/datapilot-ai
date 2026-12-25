# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses semantic versioning.

## [1.0.1] - 2026-12-25

### Security
- Require `pypdf>=7.2,<8`: pypdf before 7.2.0 could use excessive memory while parsing a crafted PDF's
  CMaps (CVE-2026-150312).

### Changed
- CI: `pip-audit` ignores only GHSA-rr9w-vmjp-9cg9 (Pillow 13.0.0, `ImageMath` division crash; no fixed
  release yet, and the project does not use `ImageMath`). Remove the flag once Pillow ships a fix.

## [1.0.0] - 2026-12-10

First public release.

### Added
- Import of CSV, XLSX and JSON with detection of encoding, delimiter and types over the whole column, import
  notes, size limits and background processing with progress.
- Originals kept byte for byte, immutable versions, version history and restore.
- Data profile with a transparent quality score, statistics per column and suggested cleaning steps.
- Eleven cleaning operations with a preview measured on the full dataset.
- Bar, line, pie, scatter, histogram and time series charts with filters, row accounting, saved charts, and PNG,
  SVG and CSV downloads.
- Analyst for questions in plain language: built-in planner, optional Anthropic, OpenAI and Gemini providers,
  validated operations, and checks of AI wording against computed results.
- Reports with computed facts, charts, an optional labelled AI interpretation and a PDF.
- XLSX and CSV export with protection against formula injection.
- Accounts, workspaces, owner, admin and member roles, audit log and usage limits.
- Local, PostgreSQL and S3-compatible file storage; job queue in PostgreSQL; embedded or separate worker.
- Docker image, Docker Compose, start scripts for Windows and macOS, Render Blueprints for the free plan,
  continuous integration without credentials, and an end-to-end smoke test.

### Fixed during the pre-release audit
- Excel uploads failed in the running application.
- Deeply nested JSON could exhaust the server's memory.
- Simultaneous uploads could block each other with database storage.
- Columns named like selector patterns or internal helper columns gave wrong results or failed imports.
- Groups that differ only in spelling were not pointed out in charts and answers.
- Database errors wrote user data to the log.

[PROJECT_REVIEW.md](PROJECT_REVIEW.md) describes the audit in full.
