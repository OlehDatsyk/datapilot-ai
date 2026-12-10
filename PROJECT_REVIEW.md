# DataPilot AI - Project Review

Review date: 2026-12-10 · Version 1.0.0

## Verdict

A working, well-tested MVP. Import, profiling, cleaning, charts, questions, reports, exports and team features
are complete and were tested automatically, through a running container and in a browser. The audit compared
results with an independent calculation and found several serious bugs that the first round of unit tests had
missed. All of them are fixed and have regression tests.

It should not be called production-ready without further work. It has had no external security review, no
long-running load test and no real use by a team; the AI providers were only tested with simulated responses;
and it has not been deployed to a public server.

## How it was verified

| Check | Result |
|---|---|
| Backend tests (pytest, PostgreSQL 17, AI simulated, network blocked) | 234 passed |
| Frontend tests (Vitest, Testing Library) | 28 passed |
| Ruff, mypy, Bandit (medium and above), ESLint, TypeScript, production build | clean |
| Migrations up, down and up again; models match migrations | passed |
| pip-audit, npm audit (production dependencies) | no known vulnerabilities on the review date |
| Smoke test against the Docker stack and the simulated Render container | passed |
| Independent oracle (below) | no differences |
| Workspace isolation: every object route with foreign ids, 58 requests | all refused |
| Hostile files, names, formulas, searches and chart settings | refused or handled, no crash |
| Browser walkthrough: registration, sign-in, upload, all pages, all downloads, dark theme, mobile width | works after the fixes below |

**Independent oracle.** A separate script, using only Python's standard library, generated random messy files
(1 to 5,000 rows, missing values, duplicates, Unicode, quotes, formula-like text) and calculated the expected
results itself. It compared row, missing and duplicate counts, sum, mean, median, standard deviation, grouped
sums, monthly sums, filter counts, the top group from the analyst, and a CSV round trip with the API's answers.
The known-answer tests in `backend/tests` use values worked out by hand.

**Performance.** Measured on a desktop PC in a container with the settings of `render.yaml`, limited to 512 MB
of memory without swap and half a CPU core. Render's own hardware will differ.

| File | Import incl. profile | Apply 3 cleaning steps | Report | XLSX export | Peak process memory |
|---|---|---|---|---|---|
| CSV, 7.1 MB, 200,000 rows | 9.9 s | 4.1 s | 2.2 s | 29.1 s | 181 MB |
| XLSX, 4.9 MB, 150,000 rows | 44.5 s | 4.0 s | 1.6 s | 17.8 s | 203 MB |
| JSON, 8.3 MB, 95,000 rows | 9.6 s | 2.3 s | 1.6 s | 11.6 s | 178 MB |
| CSV, 9.4 MB, 14,500 rows × 99 columns | 17.8 s | 8.0 s | 2.1 s | 18.9 s | 260 MB |

Six users who uploaded and analysed 40,000 rows each at the same moment all got correct results. Without the
container limits, a 34 MB CSV with 600,000 rows was imported in 5.2 seconds.

## Audit findings, all fixed

| Severity | Finding | Fix |
|---|---|---|
| Critical | Every Excel upload failed in the running app. The unit tests imported from `a.xlsx`, but the job reads a stored file without an extension, which openpyxl refuses. | The importer passes an open file. The whole path is now covered by an API test and the smoke test. |
| High | 100 KB of nested JSON brackets used up all memory and stopped the server. | A constant-memory check of nesting depth and key length runs before parsing. |
| High | With database storage, a few simultaneous uploads could block each other until they failed. Each held one database connection while waiting for a second. | No connection is held while a file is stored; an exhausted pool now returns "busy" (503). |
| High | A column named like a selector pattern (`*` or `^n.*$`) could stand for other columns. | Such headers are put in brackets and reported; cleaning steps refuse such names. |
| High | Importing a file failed if a text column was called `rank`, `n`, `main` or `variants`, because helper columns used the same names. | Helper columns can no longer collide with dataset columns. |
| Medium | "south has the lowest revenue" was shown without a hint that "South" was a separate group. | Charts and answers point out groups that differ only by case or spaces. |
| Medium | On a database error, the log contained the values of the failed statement. | Parameters are hidden. |
| Medium | The data preview showed the year 2025 as "2,025" and rounded long decimals. | Dataset values are shown exactly as stored. |
| Low | File names longer than 200 characters caused a server error. | Names are shortened. |
| Low | Notifications covered the buttons at the top of the page. | They appear at the bottom right. |
| Low | Weak contrast and a light notification in the dark theme; raw JSON in the audit log. | Corrected. |

## Findings by area

- **Data correctness.** Types are decided on the whole column. Leading zeros, long integers, ambiguous dates and
  decimal commas are not converted silently. Rows that a chart or a calculation cannot use are counted and shown.
- **AI reliability.** Tests cover invented figures, figures attached to the wrong group, invalid operations and
  columns, instructions hidden in column names and cells, refusals, timeouts, rate limits, cut-off output and
  oversized context. In each case the answer falls back to computed facts. How well a real model words answers
  has not been measured.
- **Security.** See [SECURITY.md](SECURITY.md), including its list of known gaps.

## Known limitations

- **AI has not been tested with real providers**, to avoid charges. Test your own key before you rely on it.
- The built-in analyst understands common English question patterns. It refuses others, and its refusal is
  general rather than specific.
- The grounding checks cannot detect every misleading sentence.
- Questions and charts use one dataset at a time. There are no joins between datasets.
- Excel: only `.xlsx`, one sheet per upload. Cells with formulas use the last result saved by Excel.
- XLSX files are the slowest to import and export. Large ones are better converted to CSV.
- Calculations use 64-bit floating-point numbers for decimals. Exact decimal accounting is not supported.
- Formulas cannot use columns with square brackets in their names. Rename such columns first.
- "Unusual values" uses the 1.5 × IQR rule, which flags many values in skewed columns. The app says so.
- With database storage on Render's free plan, files share the 1 GB of the database, which expires after 30 days.
- Email verification, password reset by email and two-factor authentication are missing.
- `Start App (Mac).command` was written for macOS but could only be checked by reading it, not run.
- Only Chromium-based browsers were tested. There was no test with a screen reader.

## Useful next steps

1. Deploy the Blueprint and run the smoke test against the public URL.
2. Try each AI provider with a small budget and compare the answers with the computed facts.
3. Add email for verification and password reset.
4. Move rate limits to shared storage before running more than one web instance.
