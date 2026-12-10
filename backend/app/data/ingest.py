"""Streaming importers for CSV, XLSX and JSON.

Uploaded files are untrusted. They are read in bounded chunks (never whole), checked against their claimed
format, and written as all-text Parquet parts; types are then inferred over the full data (see ``infer``).
Nothing is dropped silently: every repair (short rows, extra cells, renamed headers, skipped blank lines,
formulas without a saved result) is counted and reported as an import note.
"""

from __future__ import annotations

import codecs
import csv
import io
import json
import math
import re
import time
import zipfile
from collections import Counter
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import date, datetime
from datetime import time as dtime
from decimal import Decimal
from pathlib import Path
from typing import IO, Any

import polars as pl

from app.config import MB, get_settings
from app.data import infer
from app.data.frames import ROW_GROUP, DataError, collect, columns_meta, is_pattern, scan, sink
from app.data.infer import ColumnStats, note

FORMATS = ("csv", "xlsx", "json")
ENCODINGS = ("auto", "utf-8", "utf-16", "windows-1250", "windows-1251", "windows-1252")
DELIMITERS = {"auto": None, "comma": ",", "semicolon": ";", "tab": "\t", "pipe": "|"}
OVERFLOW = "_extra_cells"
MAX_HEADER_CHARS = 200
MAX_JSON_EVENTS_PER_RECORD = 20_000
MAX_JSON_LINE = 4 * MB
MAX_JSON_DEPTH = 100
MAX_JSON_KEY = 10_000

Progress = Callable[[int, str], None]


@dataclass
class ImportOptions:
    has_header: bool = True
    encoding: str = "auto"
    delimiter: str = "auto"
    sheet: str | None = None

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ImportOptions:
        known = {k: data[k] for k in ("has_header", "encoding", "delimiter", "sheet") if k in data}
        return cls(**known)


@dataclass
class ImportResult:
    path: Path
    columns: list[dict[str, str]]
    row_count: int
    notes: list[dict[str, Any]] = field(default_factory=list)


# --------------------------------------------------------------------------- upload-time validation

_BINARY_SIGNATURES = (
    (b"PK\x03\x04", "a ZIP/Office file"),
    (b"\xd0\xcf\x11\xe0", "an old Office (.xls/.doc) file"),
    (b"%PDF", "a PDF"),
    (b"MZ", "a Windows program"),
    (b"\x7fELF", "a program"),
    (b"\x1f\x8b", "a gzip archive"),
    (b"Rar!", "a RAR archive"),
    (b"7z\xbc\xaf", "a 7-Zip archive"),
    (b"\x89PNG", "an image"),
    (b"\xff\xd8\xff", "an image"),
    (b"GIF8", "an image"),
    (b"PAR1", "a Parquet file"),
    (b"SQLite format 3", "a SQLite database"),
)


def format_for(filename: str) -> str:
    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    if ext in ("csv", "tsv", "txt"):
        return "csv"
    if ext in ("xlsx", "json"):
        return ext
    if ext in ("ndjson", "jsonl"):
        return "json"
    if ext == "xls":
        raise DataError("Old .xls workbooks are not supported. Save the file as .xlsx and upload it again.")
    if ext == "xlsm":
        raise DataError("Macro-enabled workbooks (.xlsm) are not accepted. Save the file as .xlsx first.")
    raise DataError("Unsupported file type. Upload a CSV, XLSX or JSON file.")


def validate_file(path: Path, file_format: str) -> None:
    """Check that the content matches the claimed format before anything parses it."""
    size = path.stat().st_size
    if size == 0:
        raise DataError("The file is empty.")
    with path.open("rb") as fh:
        head = fh.read(65_536)
    if file_format == "xlsx":
        _validate_xlsx_container(path)
        return
    for signature, label in _BINARY_SIGNATURES:
        if head.startswith(signature):
            raise DataError(f"This looks like {label}, not a {file_format.upper()} file.")
    utf16 = head.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE))
    if b"\x00" in head and not utf16:
        raise DataError(f"This file contains binary data and is not a valid {file_format.upper()} file.")
    if file_format == "json":
        if utf16:
            raise DataError("JSON files must be UTF-8 encoded.")
        stripped = head.removeprefix(codecs.BOM_UTF8).lstrip()
        if not stripped.startswith((b"[", b"{")):
            raise DataError("This is not a JSON dataset: it must start with “[” or “{”.")


def _validate_xlsx_container(path: Path) -> None:
    limit = get_settings().max_xlsx_uncompressed_mb * MB
    try:
        with zipfile.ZipFile(path) as zf:
            infos = zf.infolist()
            names = {i.filename for i in infos}
            if "[Content_Types].xml" not in names or not any(n.startswith("xl/workbook") for n in names):
                raise DataError("This is not a valid .xlsx workbook.")
            if len(infos) > 5_000:
                raise DataError("This workbook contains too many internal files.")
            if any(n.lower().endswith("vbaproject.bin") for n in names):
                raise DataError("Workbooks with macros are not accepted. Save a copy without macros.")
            total = sum(i.file_size for i in infos)
            if total > limit:
                raise DataError(
                    f"This workbook expands to more than {limit // MB} MB. Split it or export the sheet as CSV."
                )
            for i in infos:
                # Real sheets compress 5-20x; a ratio this high on a large part is a decompression bomb.
                if i.file_size > 20 * MB and i.file_size > 200 * max(i.compress_size, 1):
                    raise DataError("This workbook has a suspicious compression ratio and was rejected.")
                if i.flag_bits & 0x1:
                    raise DataError("Password-protected workbooks are not supported.")
    except zipfile.BadZipFile as exc:
        raise DataError("This is not a valid .xlsx workbook (it may be damaged).") from exc


# --------------------------------------------------------------------------- writing text parts


def clean_header(raw: list[str | None]) -> tuple[list[str], list[dict[str, Any]]]:
    """Trim, fill and de-duplicate column names. Every change is reported."""
    names: list[str] = []
    notes: list[dict[str, Any]] = []
    empty = 0
    renamed: list[str] = []
    reserved: list[str] = []
    used: set[str] = set()
    for i, value in enumerate(raw, start=1):
        name = re.sub(r"[\x00-\x1f\x7f]+", " ", value or "")
        name = " ".join(name.split())[:MAX_HEADER_CHARS]
        if not name:
            empty += 1
            name = f"column_{i}"
        if is_pattern(name):
            name = f"({name})"
            reserved.append(name)
        base, n = name, 2
        while name in used:
            name = f"{base}_{n}"
            n += 1
        if name != base and value:
            renamed.append(name)
        used.add(name)
        names.append(name)
    if empty:
        notes.append(note("info", f"{empty} column(s) had no name and were called column_N.", code="unnamed_columns", count=empty))  # fmt: skip
    if reserved:
        shown = ", ".join(f"“{r}”" for r in reserved[:5])
        notes.append(note("info", f"Column names that are reserved patterns were put in brackets: {shown}.", code="reserved_headers", count=len(reserved)))  # fmt: skip
    if renamed:
        shown = ", ".join(f"“{r}”" for r in renamed[:5])
        notes.append(note("warning", f"Duplicate column names were made unique: {shown}.", code="duplicate_headers", count=len(renamed)))  # fmt: skip
    return names, notes


class PartWriter:
    """Collects rows and writes them as numbered all-text Parquet parts of at most ``ROW_GROUP`` rows."""

    def __init__(self, directory: Path, deadline: float) -> None:
        self.directory = directory
        self.deadline = deadline
        self.rows = 0
        self.parts: list[Path] = []
        self.blank_cells = 0
        s = get_settings()
        self.max_rows, self.max_cell = s.max_rows, s.max_cell_chars

    def write(self, data: dict[str, list[str | None]], height: int) -> None:
        if not height:
            return
        if time.monotonic() > self.deadline:
            raise DataError("Importing took too long and was stopped. Split the file and try again.")
        self.rows += height
        if self.rows > self.max_rows:
            raise DataError(f"The file has more than {self.max_rows:,} rows, the limit on this server.")
        df = pl.DataFrame(data, schema={k: pl.String for k in data}, strict=False)
        longest = (
            df.select(pl.max_horizontal(pl.all().str.len_chars().max().fill_null(0))).item() if data else 0
        )
        if (longest or 0) > self.max_cell:
            raise DataError(f"A cell has more than {self.max_cell:,} characters. This does not look like tabular data.")  # fmt: skip
        # Whitespace-only cells carry no information: they are missing values (empty ones already are in CSV).
        blank = pl.all().str.strip_chars() == ""
        nonempty_blank = (pl.all().str.len_chars() > 0) & blank
        self.blank_cells += int(df.select(pl.sum_horizontal(nonempty_blank.sum())).item() or 0)
        df = df.with_columns(pl.when(blank).then(None).otherwise(pl.all()).name.keep())
        path = self.directory / f"part-{len(self.parts):05d}.parquet"
        df.write_parquet(path, compression="zstd", compression_level=1)
        self.parts.append(path)

    def scan(self, columns: list[str]) -> pl.LazyFrame:
        if not self.parts:
            return pl.LazyFrame(schema={c: pl.String for c in columns})
        frames = [scan(p) for p in self.parts]
        lf = pl.concat(frames, how="diagonal") if len(frames) > 1 else frames[0]
        present = set(lf.collect_schema().names())
        return lf.select(
            [pl.col(c) if c in present else pl.lit(None, dtype=pl.String).alias(c) for c in columns]
        )


def _check_width(width: int) -> None:
    limit = get_settings().max_columns
    if width > limit:
        raise DataError(f"The file has {width:,} columns; the limit is {limit:,}.")


# --------------------------------------------------------------------------- CSV


def detect_encoding(path: Path, requested: str) -> tuple[str, list[dict[str, Any]]]:
    if requested != "auto":
        python_name = {"utf-8": "utf-8-sig"}.get(requested, requested)
        _try_decode(path, python_name, f"The file is not valid {requested} text. Try another encoding.")
        return python_name, []
    with path.open("rb") as fh:
        head = fh.read(4)
    if head.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return "utf-16", []
    try:
        _try_decode(path, "utf-8-sig", "")
        return "utf-8-sig", []
    except DataError:
        pass
    _try_decode(
        path, "windows-1252", "The text encoding could not be detected. Choose it in the import options."
    )
    return "windows-1252", [
        note(
            "warning",
            "The file is not UTF-8 and was read as Windows-1252. If letters look wrong, upload it again and choose the encoding.",
            code="encoding",
        )
    ]


def _try_decode(path: Path, encoding: str, message: str) -> None:
    decoder = codecs.getincrementaldecoder(encoding)(errors="strict")
    try:
        with path.open("rb") as fh:
            while chunk := fh.read(MB):
                if b"\x00" in chunk and not encoding.startswith("utf-16"):
                    raise DataError("This file contains binary data and is not a valid CSV file.")
                decoder.decode(chunk)
            decoder.decode(b"", final=True)
    except UnicodeError as exc:
        raise DataError(message or "encoding mismatch") from exc


def detect_delimiter(sample: str) -> str:
    lines = sample.splitlines()
    if len(lines) > 1:
        lines = lines[:-1]  # the last line may be cut off
    text = "\n".join(lines[:200])
    best, best_score = ",", 0.0
    for candidate in (",", ";", "\t", "|"):
        try:
            widths = [len(r) for r in csv.reader(text.splitlines(), delimiter=candidate) if r]
        except csv.Error:
            continue
        if not widths:
            continue
        width, count = Counter(widths).most_common(1)[0]
        if width < 2:
            continue
        score = count / len(widths) * 100 + min(width, 50) / 100
        if score > best_score:
            best, best_score = candidate, score
    return best


def import_csv(
    path: Path, work: Path, options: ImportOptions, progress: Progress, deadline: float
) -> _Parsed:
    encoding, notes = detect_encoding(path, options.encoding)
    with path.open("r", encoding=encoding, newline="") as fh:
        sample = fh.read(65_536)
    delimiter = DELIMITERS.get(options.delimiter) or detect_delimiter(sample)
    size = path.stat().st_size
    csv.field_size_limit(max(get_settings().max_cell_chars * 2, 131_072))
    writer = PartWriter(work, deadline)
    short = long_rows = blank_lines = 0
    columns: list[str] = []
    width = 0
    buffer: list[list[str]] = []

    def flush() -> None:
        nonlocal buffer
        if buffer:
            overflow = [r[width] if len(r) > width else None for r in buffer] if long_rows else None
            data: dict[str, list[str | None]] = {}
            for i, name in enumerate(columns):
                data[name] = [r[i] for r in buffer]
            if overflow is not None and any(overflow):
                data[OVERFLOW] = overflow
            writer.write(data, len(buffer))
            buffer = []

    with path.open("rb") as raw, io.TextIOWrapper(raw, encoding=encoding, newline="") as fh:
        reader = csv.reader(fh, delimiter=delimiter, strict=True)
        try:
            for row in reader:
                if not row:
                    blank_lines += 1
                    continue
                if not columns:
                    width = len(row)
                    _check_width(width)
                    if options.has_header:
                        columns, header_notes = clean_header(list(row))
                        notes += header_notes
                        continue
                    columns = [f"column_{i}" for i in range(1, width + 1)]
                if len(row) != width:
                    if len(row) < width:
                        short += 1
                        row = row + [""] * (width - len(row))
                    else:
                        extra = row[width:]
                        row = row[:width]
                        if any(c.strip() for c in extra):
                            long_rows += 1
                            row.append(delimiter.join(extra))
                buffer.append(row)
                if len(buffer) >= ROW_GROUP:
                    flush()
                    progress(min(60, int(60 * raw.tell() / size)), f"Reading rows ({writer.rows:,})")
        except csv.Error as exc:
            if "field larger than field limit" in str(exc):
                raise DataError(f"Line {reader.line_num:,} has an extremely long value. Check for an unclosed quotation mark.") from exc  # fmt: skip
            raise DataError(f"The CSV structure is broken near line {reader.line_num:,}: {exc}. Fix the quotation marks and upload again.") from exc  # fmt: skip
    flush()
    if not columns:
        raise DataError("The file contains no data.")
    if OVERFLOW in columns and long_rows:
        raise DataError(f"The column name “{OVERFLOW}” is reserved. Rename it and upload again.")
    if blank_lines:
        notes.append(note("info", f"{blank_lines:,} blank line(s) were skipped.", code="blank_lines", count=blank_lines))  # fmt: skip
    if short:
        notes.append(note("warning", f"{short:,} row(s) had fewer cells than the header; the missing cells are empty.", code="short_rows", count=short))  # fmt: skip
    if long_rows:
        notes.append(note("warning", f"{long_rows:,} row(s) had more cells than the header; the extra cells were kept in the column “{OVERFLOW}”.", code="long_rows", count=long_rows))  # fmt: skip
        columns = [*columns, OVERFLOW]
    return _Parsed(writer, columns, notes, {})


@dataclass
class _Parsed:
    writer: PartWriter
    columns: list[str]
    notes: list[dict[str, Any]]
    native: dict[str, ColumnStats]


# --------------------------------------------------------------------------- typed cells (JSON, XLSX)

_NUMERIC_TEXT = re.compile(infer.NUM_RE)


class _NumberText(str):
    """A JSON number kept exactly as written."""

    __slots__ = ()


def cell_text(value: Any, stats: ColumnStats) -> str | None:
    """Represent a typed cell as text without losing information, remembering its native type."""
    if value is None:
        return None
    if isinstance(value, bool):
        stats.native_bools += 1
        return "true" if value else "false"
    if isinstance(value, _NumberText):
        stats.native_numbers += 1
        return str(value)
    if isinstance(value, int):
        stats.native_numbers += 1
        return str(value)
    if isinstance(value, float):
        stats.native_numbers += 1
        return str(int(value)) if value.is_integer() and abs(value) < 1e15 else repr(value)
    if isinstance(value, Decimal):
        stats.native_numbers += 1
        return str(value)
    if isinstance(value, datetime):
        stats.native_dates += 1
        return value.isoformat(sep=" ")
    if isinstance(value, date | dtime):
        stats.native_dates += 1
        return value.isoformat()
    if isinstance(value, str):
        if _NUMERIC_TEXT.fullmatch(value.strip()):
            stats.numeric_strings += 1
        return value
    try:
        return json.dumps(_plain(value), ensure_ascii=False)
    except RecursionError as exc:
        raise DataError("A JSON record is too large or too deeply nested to be a table row.") from exc


def _plain(value: Any) -> Any:
    """Nested JSON with ordinary numbers; a number a float cannot hold exactly stays text."""
    if isinstance(value, list):
        return [_plain(v) for v in value]
    if isinstance(value, dict):
        return {k: _plain(v) for k, v in value.items()}
    if isinstance(value, Decimal | _NumberText):
        number = float(value)
        return number if math.isfinite(number) and Decimal(repr(number)) == Decimal(value) else str(value)
    return value


# --------------------------------------------------------------------------- JSON


def _flatten(record: dict[str, Any], prefix: str = "", depth: int = 0) -> Iterator[tuple[str, Any]]:
    for key, value in record.items():
        name = f"{prefix}{key}"
        if isinstance(value, dict) and value and depth < 5:
            yield from _flatten(value, f"{name}.", depth + 1)
        else:
            yield name, value


def _flat_record(record: dict[str, Any]) -> dict[str, Any]:
    """Flatten nested objects. {"a.b": 1, "a": {"b": 2}} keeps both values ("a.b" and "a.b_2")."""
    flat: dict[str, Any] = {}
    for name, value in _flatten(record):
        unique, n = name, 2
        while unique in flat:
            unique = f"{name}_{n}"
            n += 1
        flat[unique] = value
    return flat


def _json_lines(fh: IO[bytes]) -> Iterator[Any]:
    def reject(token: str) -> Any:
        raise ValueError(f"{token} is not valid JSON")

    number = 0
    while line := fh.readline(MAX_JSON_LINE + 1):
        number += 1
        if len(line) > MAX_JSON_LINE:
            raise DataError(f"Line {number:,} is longer than {MAX_JSON_LINE // MB} MB.")
        if number == 1:
            line = line.removeprefix(codecs.BOM_UTF8)
        if not line.strip():
            continue
        try:
            yield json.loads(line, parse_float=_NumberText, parse_constant=reject)
        except (ValueError, RecursionError) as exc:
            raise DataError(f"Line {number:,} is not valid JSON.") from exc


def _check_json_structure(path: Path) -> None:
    """Refuse extreme nesting before the real parse. ``ijson.parse`` keeps the full path of every open level, so
    its memory grows with the square of the depth: 100 KB of "[" would need gigabytes. This pass uses the
    low-level events, which need no path and therefore constant memory."""
    import ijson

    depth = 0
    with path.open("rb") as fh:
        _skip_bom(fh)
        for event, value in ijson.basic_parse(fh, use_float=False):
            if event in ("start_map", "start_array"):
                depth += 1
                if depth > MAX_JSON_DEPTH:
                    raise DataError(f"The JSON file is nested more than {MAX_JSON_DEPTH} levels deep.")
            elif event in ("end_map", "end_array"):
                depth -= 1
            elif event == "map_key" and len(value) > MAX_JSON_KEY:
                raise DataError(f"The JSON file has a key longer than {MAX_JSON_KEY:,} characters.")


def _json_layout(path: Path) -> tuple[str, str]:
    """Return ("lines", "") or ("array", ijson prefix of the records)."""
    import ijson

    with path.open("rb") as fh:
        head = fh.read(MB).removeprefix(codecs.BOM_UTF8).lstrip()
    if head.startswith(b"["):
        _check_json_structure(path)
        return "array", "item"
    first, _, rest = head.partition(b"\n")
    try:
        one = json.loads(first)
    except (ValueError, RecursionError):
        one = None
    if isinstance(one, dict) and rest.strip().startswith(b"{"):
        return "lines", ""
    # A wrapper object such as {"data": [{...}, ...]}: use the first array of objects at the top level.
    _check_json_structure(path)
    candidate = None
    with path.open("rb") as raw:
        _skip_bom(raw)
        for events, (prefix, event, _value) in enumerate(ijson.parse(raw)):
            if event == "start_array" and prefix and "." not in prefix:
                candidate = prefix
            elif event == "start_map" and candidate and prefix == f"{candidate}.item":
                return "array", prefix
            elif event == "end_array" and prefix == candidate:
                candidate = None
            if events > 5_000_000:
                break
    if isinstance(one, dict) and not rest.strip():
        return "lines", ""
    raise DataError("The JSON file has no table in it. Use an array of objects, one object per line, or an object containing such an array.")  # fmt: skip


def _skip_bom(fh: IO[bytes]) -> None:
    if fh.read(3) != codecs.BOM_UTF8:
        fh.seek(0)


def _json_array(fh: IO[bytes], prefix: str) -> Iterator[Any]:
    """Yield records one at a time with a cap on the size of each, so a single giant record cannot fill memory."""
    import ijson
    from ijson.common import ObjectBuilder

    events = ijson.parse(fh, use_float=False)
    for current, event, value in events:
        if current != prefix or event in ("end_map", "end_array", "map_key"):
            continue
        if event in ("start_map", "start_array"):
            builder = ObjectBuilder()
            builder.event(event, value)
            end = event.replace("start", "end")
            for count, (inner, inner_event, inner_value) in enumerate(events):
                if count > MAX_JSON_EVENTS_PER_RECORD:
                    raise DataError("A JSON record is too large or too deeply nested to be a table row.")
                builder.event(inner_event, inner_value)
                if inner == prefix and inner_event == end:
                    break
            yield builder.value
        else:
            yield value


def import_json(
    path: Path, work: Path, options: ImportOptions, progress: Progress, deadline: float
) -> _Parsed:
    import ijson

    writer = PartWriter(work, deadline)
    columns: dict[str, None] = {}
    native: dict[str, ColumnStats] = {}
    buffer: list[dict[str, Any]] = []
    size = path.stat().st_size
    nested = 0
    max_columns = get_settings().max_columns

    def flush() -> None:
        nonlocal buffer
        if buffer:
            data = {c: [cell_text(r.get(c), native[c]) for r in buffer] for c in columns}
            writer.write(data, len(buffer))
            buffer = []

    try:
        layout, prefix = _json_layout(path)
        with path.open("rb") as fh:
            if layout == "lines":
                records = _json_lines(fh)
            else:
                _skip_bom(fh)
                records = _json_array(fh, prefix)
            for index, record in enumerate(records, start=1):
                if not isinstance(record, dict):
                    raise DataError(f"Record {index:,} is not an object. Every record must be like {{\"column\": value}}.")  # fmt: skip
                flat = _flat_record(record)
                for key, value in flat.items():
                    if isinstance(value, list | dict):
                        nested += 1
                    if key not in columns:
                        if len(columns) >= max_columns:
                            _check_width(len(columns) + 1)
                        columns[key] = None
                        native[key] = ColumnStats()
                buffer.append(flat)
                if len(buffer) >= 20_000:
                    flush()
                    progress(min(60, int(60 * fh.tell() / size)), f"Reading records ({writer.rows:,})")
    except ijson.JSONError as exc:
        raise DataError("The file is not valid JSON (it may be cut off or have a syntax error).") from exc
    except UnicodeError as exc:
        raise DataError("JSON files must be UTF-8 encoded.") from exc
    except RecursionError as exc:
        raise DataError("A record in the JSON file is too deeply nested.") from exc
    flush()
    if not columns:
        raise DataError("The JSON file contains no records.")
    raw = list(columns)
    names, notes = clean_header(list(raw))
    if names != raw:
        # Rename inside the parts so that the cleaned names are the only ones used from here on.
        mapping = {r: n for r, n in zip(raw, names, strict=True) if r != n}
        for part in writer.parts:
            df = pl.read_parquet(part, glob=False)
            df.rename({k: v for k, v in mapping.items() if k in df.columns}, strict=False).write_parquet(part)
        native = {mapping.get(k, k): v for k, v in native.items()}
    if nested:
        notes.append(note("info", f"{nested:,} nested list value(s) were kept as JSON text.", code="nested_json", count=nested))  # fmt: skip
    return _Parsed(writer, names, notes, native)


# --------------------------------------------------------------------------- XLSX

_UNSAVED_FORMULA = re.compile(rb"(?:</f>|<f[^>]*/>)(?:<v\s*/>|<v></v>)?</c>")


def _count_unsaved_formulas(path: Path, sheet_path: str) -> int:
    """Formulas without a cached result read as empty. Count them so that the user is told."""
    count = 0
    with zipfile.ZipFile(path) as zf, zf.open(sheet_path) as fh:
        tail = b""
        while chunk := fh.read(MB):
            data = tail + chunk
            matches = list(_UNSAVED_FORMULA.finditer(data))
            count += len(matches)
            last = matches[-1].end() if matches else 0
            tail = data[max(last, len(data) - 256) :]
    return count


def import_xlsx(
    path: Path, work: Path, options: ImportOptions, progress: Progress, deadline: float
) -> _Parsed:
    import openpyxl

    notes: list[dict[str, Any]] = []
    # An open file, not the path: openpyxl refuses paths without an Excel extension, and stored files have none.
    source = path.open("rb")
    try:
        wb = openpyxl.load_workbook(source, read_only=True, data_only=True, keep_links=False)
    except Exception as exc:
        source.close()
        raise DataError("The workbook could not be opened. It may be damaged or password-protected.") from exc
    try:
        names = [ws.title for ws in wb.worksheets]
        if not names:
            raise DataError("The workbook has no worksheets.")
        if options.sheet:
            if options.sheet not in names:
                raise DataError(
                    f"There is no sheet named “{options.sheet}”. Sheets: {', '.join(names[:20])}."
                )
            sheet = wb[options.sheet]
        else:
            visible = [ws for ws in wb.worksheets if ws.sheet_state == "visible"] or wb.worksheets
            sheet = next((ws for ws in visible if _has_cells(ws)), visible[0])
            if len(names) > 1:
                notes.append(note("info", f"Imported the sheet “{sheet.title}”. Other sheets were not imported: {', '.join(n for n in names if n != sheet.title)[:300]}.", code="other_sheets", count=len(names) - 1))  # fmt: skip
        parsed = _read_sheet(sheet, work, options, progress, deadline)
        unsaved = _count_unsaved_formulas(path, sheet._worksheet_path)
    except DataError:
        raise
    except Exception as exc:
        raise DataError("The worksheet could not be read. The workbook may be damaged.") from exc
    finally:
        wb.close()
        source.close()
    if unsaved:
        notes.append(note("warning", f"{unsaved:,} formula cell(s) have no saved result and were read as missing. Open the file in Excel, save it and upload again.", code="unsaved_formulas", count=unsaved))  # fmt: skip
    parsed.notes = notes + parsed.notes
    return parsed


def _has_cells(ws: Any) -> bool:
    ws.reset_dimensions()
    for i, row in enumerate(ws.iter_rows(values_only=True)):
        if any(v is not None for v in row):
            return True
        if i > 1_000:
            break
    return False


def _read_sheet(ws: Any, work: Path, options: ImportOptions, progress: Progress, deadline: float) -> _Parsed:
    ws.reset_dimensions()  # the stored dimensions can be wrong
    writer = PartWriter(work, deadline)
    notes: list[dict[str, Any]] = []
    columns: list[str] = []
    stats: list[ColumnStats] = []
    buffer: list[list[str | None]] = []
    blank = beyond = 0
    pending_blank = 0
    width = 0

    def flush() -> None:
        nonlocal buffer
        if buffer:
            writer.write({c: [r[i] for r in buffer] for i, c in enumerate(columns)}, len(buffer))
            buffer = []

    for index, row in enumerate(ws.iter_rows(values_only=True)):
        if index % 5_000 == 0 and time.monotonic() > deadline:
            raise DataError("Importing took too long and was stopped. Export the sheet as CSV and try again.")
        last = max((i for i, v in enumerate(row) if v is not None), default=-1)
        if last < 0:
            pending_blank += 1
            if pending_blank > 100_000:
                break  # only formatting below the data
            continue
        blank += pending_blank
        pending_blank = 0
        if not columns:
            blank = 0
            width = last + 1
            _check_width(width)
            if options.has_header:
                scratch = ColumnStats()
                columns, header_notes = clean_header([cell_text(v, scratch) for v in row[:width]])
                notes += header_notes
                stats = [ColumnStats() for _ in columns]
                continue
            columns = [f"column_{i}" for i in range(1, width + 1)]
            stats = [ColumnStats() for _ in columns]
        if last >= width:
            # Cells to the right of the header: add columns instead of dropping data.
            _check_width(last + 1)
            flush()
            for i in range(width, last + 1):
                name = f"column_{i + 1}"
                while name in columns:
                    name += "_2"
                columns.append(name)
                stats.append(ColumnStats())
            width = last + 1
            beyond += 1
        cells = list(row[:width]) + [None] * (width - len(row))
        buffer.append([cell_text(v, stats[i]) for i, v in enumerate(cells)])
        if len(buffer) >= 20_000:
            flush()
            progress(min(60, 5 + writer.rows // 10_000), f"Reading rows ({writer.rows:,})")
    flush()
    if not columns:
        raise DataError("The worksheet is empty.")
    if blank:
        notes.append(note("info", f"{blank:,} blank row(s) were skipped.", code="blank_lines", count=blank))
    if beyond:
        notes.append(note("warning", "Some rows have cells to the right of the header; they were kept in extra columns.", code="long_rows", count=beyond))  # fmt: skip
    return _Parsed(writer, columns, notes, dict(zip(columns, stats, strict=True)))


# --------------------------------------------------------------------------- entry point


def import_file(
    source: Path, file_format: str, work: Path, options: ImportOptions, progress: Progress | None = None
) -> ImportResult:
    """Parse ``source`` into a typed Parquet file inside ``work``."""
    report: Progress = progress or (lambda _p, _s: None)
    validate_file(source, file_format)
    deadline = time.monotonic() + get_settings().import_timeout_seconds
    parts = work / "parts"
    parts.mkdir(parents=True, exist_ok=True)
    importer = {"csv": import_csv, "json": import_json, "xlsx": import_xlsx}[file_format]
    report(2, "Checking the file")
    parsed = importer(source, parts, options, report, deadline)
    notes = parsed.notes
    if parsed.writer.blank_cells:
        n = parsed.writer.blank_cells
        notes.append(note("info", f"{n:,} empty-looking cell(s) contained only spaces and count as missing.", code="blank_cells", count=n))  # fmt: skip
    lf = parsed.writer.scan(parsed.columns)
    total = parsed.writer.rows
    decisions = []
    for i, name in enumerate(parsed.columns):
        if time.monotonic() > deadline:
            raise DataError("Importing took too long and was stopped. Split the file and try again.")
        report(60 + int(20 * i / len(parsed.columns)), "Detecting column types")
        decisions.append(infer.decide(lf, name, total, parsed.native.get(name)))
    infer.verify(lf, decisions)
    for d in decisions:
        notes += d.notes
    out = work / "typed.parquet"
    report(82, "Saving")
    sink(infer.typed_frame(lf, decisions), out)
    typed = scan(out)
    written = int(collect(typed.select(pl.len())).item())
    if written != total:
        raise DataError("The import was incomplete and was rolled back. Please try again.")
    if total == 0:
        notes.append(note("warning", "The file has column names but no rows.", code="no_rows"))
    return ImportResult(path=out, columns=columns_meta(typed), row_count=total, notes=notes)
