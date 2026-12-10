# Security

## Reporting a vulnerability

Please report vulnerabilities privately through GitHub: **Security → Report a vulnerability** on
https://github.com/OlehDatsyk/datapilot-ai. Do not open a public issue for security problems. Include steps
to reproduce and the impact you expect. Only the latest version on `main` receives fixes.

This is a portfolio project. It has been tested as described in [PROJECT_REVIEW.md](PROJECT_REVIEW.md), but it
has had no independent security review. Consider that before you store sensitive data in it.

## Security model

### Uploaded files are untrusted
- Only CSV, XLSX and JSON are accepted. The content must match the file extension; macro workbooks, programs,
  PDFs and empty files are refused.
- Limits apply to file size, rows, columns, cell length, import time, uncompressed workbook size, JSON nesting
  and record size. The body of a request is limited before it is read, and only signed-in users may send
  large bodies.
- Workbooks are read without macros, external links or formula evaluation; XML entities are refused
  (`defusedxml`).
- Files are stored under random keys. The original name is only displayed. No path is built from user input.
- Originals are always downloaded as attachments with `nosniff`, never shown inline.

### No code from users or models is executed
- Calculated columns use a small parser with a fixed list of functions. There is no `eval`, SQL or Python.
- Searches and filters treat text literally, not as patterns.
- Database access uses bound parameters. Datasets are never loaded into SQL tables.

### Exports
- Values that start with `=`, `+`, `-`, `@`, tab or carriage return can run as formulas in a spreadsheet. The
  default CSV prefixes such text with an apostrophe and reports how many cells changed. XLSX exports write
  text as text. The "exact values" CSV is not protected, and the menu says that it is not for Excel.

### AI
- The model receives column names, types, counts, and example values, followed by the computed results. It
  never receives the file. An admin can withhold example values and value ranges, in which case text groups
  are replaced by codes, or turn AI off.
- Column names and cell values may contain instructions. They are passed as marked data, and the output is not
  trusted: a plan must validate against the allowlist of operations and the dataset's real columns.
- Each statement is checked against the computed results. Wrong or misattributed figures, unsupported
  "highest" or "rose" claims, links and markup are dropped. These checks are mechanical and cannot catch every
  misleading sentence, so interpretations are labelled as AI text and the computed facts are always shown.
- There is a daily request limit per workspace, a timeout, limited retries and a context limit.
- If you use AI, your provider's data terms apply to what is sent.

### Accounts and sessions
- Argon2id password hashes; passwords of at least 10 characters from several character classes; the same
  response time for unknown accounts; temporary lockout and rate limits on sign-in.
- Access tokens last 15 minutes and are kept in memory only. The refresh token is an httpOnly,
  `SameSite=Strict` cookie that changes on each use; using an old one again revokes the whole session family.
- Cookie endpoints also require a custom header, which other sites cannot send (CSRF protection).
- Changing the password ends all other sessions.

### Workspace isolation
- Every query is limited to the current workspace and membership is checked on every request. Objects of other
  workspaces return 404. The audit called every object route with foreign ids, both through the foreign
  workspace and through the caller's own.
- Roles are checked on the server. The last owner cannot leave or be downgraded.

### Browser, network and logs
- Content Security Policy without inline scripts, no framing, `nosniff`, and HSTS in production. React escapes
  all dataset values.
- CORS allows only the configured addresses.
- Logs do not contain request bodies, cell values or statement parameters, and a filter redacts keys, tokens,
  passwords and connection strings. The audit log records actions, never secrets.
- The container runs as a non-root user and also works with a read-only root file system.

### Secrets
- All secrets come from environment variables. `.env` is ignored by Git; `.env.example` contains no secrets.
- The development JWT secret is public on purpose and is refused when `APP_ENV=production`.

## Known gaps

- No email verification, password reset by email, or two-factor authentication. The app cannot send email.
- Rate limits are kept in memory per web process, so several instances each count separately. They reset on a
  restart.
- Files are not scanned for malware. They are parsed, never executed, and originals are returned unchanged, so
  treat downloaded originals like any file from the person who uploaded them.
- Files are not encrypted by the application. Use encrypted disks, databases or buckets.
- A member who may view a dataset may also export it. There are no permissions per dataset.
- Parsing runs in the worker process, not in a separate sandbox.

## Checklist for a public deployment

- Set a random `JWT_SECRET_KEY`, use HTTPS, and keep the database private.
- Set `REGISTRATION_ENABLED=false` unless open sign-up is intended.
- Set spending limits at the AI provider in addition to `AI_REQUESTS_PER_DAY_PER_WORKSPACE`.
- Back up the database and files, and test a restore.
