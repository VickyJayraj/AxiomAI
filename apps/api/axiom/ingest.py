import csv
import re
import unicodedata
import zipfile
from collections import Counter
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path, PurePosixPath

import duckdb
from openpyxl import load_workbook

from .config import MAX_CANONICAL
from .storage import digest

MAX_ROWS = 250_000
MAX_COLUMNS = 100
MAX_CELL = 16_384
INTEGER = re.compile(r"[+-]?(?:0|[1-9][0-9]{0,15})\Z")
DECIMAL = re.compile(r"[+-]?(?:0|[1-9][0-9]{0,15})\.[0-9]{1,8}\Z")
TYPES = {
    "boolean": "BOOLEAN", "integer": "BIGINT", "decimal": "DECIMAL(24,8)",
    "date": "DATE", "datetime": "TIMESTAMPTZ", "text": "VARCHAR",
}


def ident(name):
    if not re.fullmatch(r"[a-z_][a-z_0-9]{0,79}", name):
        raise ValueError("Invalid column identifier")
    return f'"{name}"'


def cell_kind(value):
    if value.lower() in ("true", "false"):
        return "boolean"
    if INTEGER.fullmatch(value):
        return "integer"
    if DECIMAL.fullmatch(value):
        return "decimal"
    try:
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
            date.fromisoformat(value)
            return "date"
        if re.match(r"\d{4}-\d{2}-\d{2}T", value):
            datetime.fromisoformat(value)
            return "datetime"
    except ValueError:
        pass
    return "text"


def combine(previous, current):
    if previous is None or previous == current:
        return current
    return "decimal" if {previous, current} == {"integer", "decimal"} else "text"


def cell_text(value):
    if value is None:
        return ""
    if isinstance(value, datetime):
        return value.astimezone(UTC).isoformat() if value.tzinfo else value.isoformat() + "+00:00"
    return str(value)


def canonical_headers(headers):
    used = Counter()
    result = []
    if not headers or len(headers) > MAX_COLUMNS:
        raise ValueError("Use between 1 and 100 columns")
    for index, header in enumerate(headers, 1):
        label = cell_text(header).strip()
        if not label or len(label.encode()) > 256:
            raise ValueError(f"Column {index} needs a header of at most 256 bytes")
        normalized = unicodedata.normalize("NFKD", label).encode("ascii", "ignore").decode().lower()
        base = re.sub(r"[^a-z0-9]+", "_", normalized).strip("_")[:60] or f"column_{index}"
        if base[0].isdigit():
            base = "column_" + base
        key = base
        while key in used:
            used[base] += 1
            key = f"{base}_{used[base]}"
        used[key] = 1
        result.append({"key": key, "label": label})
    return result


def workbook_rows(path, sheet):
    with zipfile.ZipFile(path) as archive:
        entries = archive.infolist()
        if len(entries) > 2000 or sum(item.file_size for item in entries) > MAX_CANONICAL:
            raise ValueError("Workbook exceeds archive limits")
        for item in entries:
            name = PurePosixPath(item.filename)
            if name.is_absolute() or ".." in name.parts or item.flag_bits & 1 or "vbaProject" in item.filename:
                raise ValueError("Encrypted or macro-enabled workbooks are unsupported")
    with path.open("rb") as source:
        workbook = load_workbook(source, read_only=True, keep_links=False)
        try:
            visible = [item.title for item in workbook.worksheets if item.sheet_state == "visible"]
            name = sheet or next(iter(visible), None)
            if name not in visible:
                raise ValueError("Choose a visible workbook sheet")
            selected = workbook[name]
            if selected.max_column and selected.max_column > MAX_COLUMNS:
                raise ValueError("Workbook has too many columns")
            if selected.max_row and selected.max_row > MAX_ROWS + 1:
                raise ValueError("Workbook has too many rows")

            def records():
                for cells in selected.iter_rows():
                    if any(cell.data_type in {"f", "e"} for cell in cells):
                        raise ValueError("Remove formulas and error cells before uploading this sheet")
                    yield [cell_text(cell.value) for cell in cells]

            yield name, records()
        finally:
            workbook.close()

def normalize(records, normalized, *, pad_trailing=False):
    iterator = iter(records)
    columns = canonical_headers(next(iterator, []))
    types = [None] * len(columns)
    count = 0
    with normalized.open("w", encoding="utf-8", newline="") as target:
        writer = csv.writer(target)
        for row in iterator:
            if not row or not any(row):
                continue
            count += 1
            if pad_trailing and len(row) < len(columns):
                row = [*row, *([""] * (len(columns) - len(row)))]
            if count > MAX_ROWS or len(row) != len(columns):
                raise ValueError("Row limit exceeded or row width differs from the header")
            for index, value in enumerate(row):
                if "\x00" in value or len(value.encode()) > MAX_CELL:
                    raise ValueError("A cell is too large or contains a NUL character")
                if value and types[index] != "text":
                    types[index] = combine(types[index], cell_kind(value))
            writer.writerow(row)
            if target.tell() > MAX_CANONICAL:
                raise ValueError("Expanded table exceeds the size limit")
    if not count:
        raise ValueError("The file has no data rows")
    for column, kind in zip(columns, types):
        column["type"] = kind or "text"
    return columns, count


def json_value(value):
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, int) and abs(value) > 2**53 - 1:
        return str(value)
    return value


def serialize(columns, rows):
    return [{key: json_value(value) for key, value in zip(columns, row)} for row in rows]


def connect(directory: Path):
    return duckdb.connect(config={
        "threads": 2,
        "memory_limit": "512MiB",
        "max_temp_directory_size": "128MiB",
        "temp_directory": str(directory / "spill"),
        "autoload_known_extensions": False,
        "autoinstall_known_extensions": False,
        "allow_unsigned_extensions": False,
    })


def load_canonical(conn, path):
    conn.execute("CREATE TABLE dataset AS SELECT * FROM read_parquet(?)", [str(path)])
    conn.execute("SET enable_external_access=false")
    conn.execute("SET lock_configuration=true")


def ingest(path: Path, filename: str, output: Path, sheet: str | None):
    normalized = output.parent / "normalized.csv"
    selected_sheet = None
    if filename.lower().endswith(".xlsx"):
        for selected_sheet, records in workbook_rows(path, sheet):
            columns, count = normalize(records, normalized, pad_trailing=True)
    else:
        csv.field_size_limit(MAX_CELL)
        with path.open(encoding="utf-8-sig", newline="") as source:
            columns, count = normalize(csv.reader(source, strict=True), normalized)
    schema = "{" + ",".join(f"'{col['key']}':'{TYPES[col['type']]}'" for col in columns) + "}"
    with connect(output.parent) as conn:
        conn.execute(
            f"""CREATE TABLE source AS SELECT * FROM read_csv(?, header=false, delim=',',
                auto_detect=false, columns={schema}, nullstr='', strict_mode=true)""", [str(normalized)],
        )
        conn.execute("COPY source TO ? (FORMAT PARQUET, COMPRESSION ZSTD)", [str(output)])
        if output.stat().st_size > MAX_CANONICAL:
            raise ValueError("Canonical table exceeds the size limit")
        stored_count = conn.execute("SELECT count(*) FROM source").fetchone()[0]
        if count != stored_count:
            raise ValueError("Table row count could not be verified")
        duplicate_rows = count - conn.execute("SELECT count(*) FROM (SELECT DISTINCT * FROM source)").fetchone()[0]
        preview = serialize([item["key"] for item in columns], conn.execute("SELECT * FROM source LIMIT 100").fetchall())
        for column in columns:
            key = ident(column["key"])
            nulls, distinct, low, high = conn.execute(
                f"SELECT count(*)-count({key}), approx_count_distinct({key}), min({key}), max({key}) FROM source"
            ).fetchone()
            column.update(null_count=nulls, distinct_estimate=distinct, min=json_value(low), max=json_value(high))
            if column["type"] in {"integer", "decimal"}:
                avg, midpoint = conn.execute(f"SELECT avg({key}), approx_quantile({key}, 0.5) FROM source").fetchone()
                column.update(mean=json_value(avg), median=json_value(midpoint))
    return {
        "rows": count, "columns": columns, "duplicate_rows": duplicate_rows,
        "sha256": digest(path), "preview": preview, "sheet": selected_sheet,
    }
