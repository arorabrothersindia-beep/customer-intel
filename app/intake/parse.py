"""Read an uploaded CSV or XLSX into a header row plus text rows."""

import csv
import datetime as dt
import io
from dataclasses import dataclass

from openpyxl import load_workbook


class IntakeError(Exception):
    """The file cannot be imported as a whole (wrong type, empty, too many rows)."""


@dataclass(frozen=True, slots=True)
class Table:
    headers: list[str]
    # (1-based spreadsheet row number, cell texts aligned to headers)
    rows: list[tuple[int, list[str]]]


def read_table(filename: str, data: bytes, *, max_rows: int) -> Table:
    name = filename.lower()
    if name.endswith(".csv"):
        raw_rows = _read_csv(data)
    elif name.endswith(".xlsx"):
        raw_rows = _read_xlsx(data)
    else:
        raise IntakeError("Upload a .csv or .xlsx file")
    return _to_table(raw_rows, max_rows=max_rows)


def _read_csv(data: bytes) -> list[list[str]]:
    for encoding in ("utf-8-sig", "cp1252"):
        try:
            text = data.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    else:  # pragma: no cover - cp1252 decodes almost any byte sequence
        raise IntakeError("File encoding not recognized; save it as UTF-8 CSV")
    sample = text[:8192]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t|")
        delimiter = dialect.delimiter
    except csv.Error:
        delimiter = ","
    return [list(row) for row in csv.reader(io.StringIO(text), delimiter=delimiter)]


def _read_xlsx(data: bytes) -> list[list[str]]:
    try:
        workbook = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception as exc:  # openpyxl raises several unrelated types for bad files
        raise IntakeError("File is not a readable .xlsx workbook") from exc
    try:
        sheet = workbook.worksheets[0]
        return [[_cell_text(value) for value in row] for row in sheet.iter_rows(values_only=True)]
    finally:
        workbook.close()


def _cell_text(value: object) -> str:
    if value is None:
        return ""
    # Phone numbers and IDs often arrive as numbers; 9.18e11 must stay 918000000000.
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    if isinstance(value, dt.datetime | dt.date):
        return value.isoformat()
    return str(value)


def _to_table(raw_rows: list[list[str]], *, max_rows: int) -> Table:
    numbered = [(index + 1, [cell.strip() for cell in row]) for index, row in enumerate(raw_rows)]
    non_empty = [(number, row) for number, row in numbered if any(row)]
    if not non_empty:
        raise IntakeError("File is empty")

    _, header_cells = non_empty[0]
    width = _last_filled(header_cells)
    headers = header_cells[:width]
    if not any(headers):
        raise IntakeError("First row must contain column headers")
    if len({h.casefold() for h in headers if h}) != len([h for h in headers if h]):
        raise IntakeError("Column headers must be unique")

    rows = [(number, _fit(row, width)) for number, row in non_empty[1:]]
    if len(rows) > max_rows:
        raise IntakeError(f"File has {len(rows)} rows; the limit is {max_rows}")
    return Table(headers=headers, rows=rows)


def _last_filled(cells: list[str]) -> int:
    for index in range(len(cells), 0, -1):
        if cells[index - 1]:
            return index
    return 0


def _fit(row: list[str], width: int) -> list[str]:
    return (row + [""] * width)[:width]
