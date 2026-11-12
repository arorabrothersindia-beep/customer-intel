"""Read an uploaded CSV or XLSX into a header row plus text rows."""

import csv
import datetime as dt
import io
import zipfile
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from openpyxl import load_workbook

# A workbook declares its own size, and openpyxl pads every row out to it: a 5 KB file can
# claim 16,384 columns by a million rows. Read at most this many columns, stop at this many
# raw rows (blank ones included), and refuse workbooks that unpack to more than this.
_MAX_COLUMNS = 256
_MAX_RAW_ROWS = 100_000
_MAX_UNPACKED_BYTES = 200 * 1024 * 1024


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
        rows = _non_empty(_read_csv(data), max_rows=max_rows)
    elif name.endswith(".xlsx"):
        rows = _read_xlsx(data, max_rows=max_rows)
    else:
        raise IntakeError("Upload a .csv or .xlsx file")
    return _to_table(rows, max_rows=max_rows)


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
    try:
        return [list(row) for row in csv.reader(io.StringIO(text), delimiter=delimiter)]
    except csv.Error as exc:  # a cell over the reader's limit, or a broken quote (audit L8)
        raise IntakeError(
            "A cell in this file is too large or the CSV is malformed; save it again as CSV "
            "or upload it as Excel"
        ) from exc


def _read_xlsx(data: bytes, *, max_rows: int) -> list[tuple[int, list[str]]]:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            unpacked = sum(info.file_size for info in archive.infolist())
    except (zipfile.BadZipFile, ValueError) as exc:
        raise IntakeError("File is not a readable .xlsx workbook") from exc
    if unpacked > _MAX_UNPACKED_BYTES:
        raise IntakeError("File is too large once unpacked; save a smaller copy of the sheet")
    try:
        workbook = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception as exc:  # openpyxl raises several unrelated types for bad files
        raise IntakeError("File is not a readable .xlsx workbook") from exc
    try:
        sheet = workbook.worksheets[0]
        if hasattr(sheet, "reset_dimensions"):  # ignore the size the file claims for itself
            sheet.reset_dimensions()  # pyright: ignore[reportAttributeAccessIssue]
        rows = sheet.iter_rows(max_col=_MAX_COLUMNS, values_only=True)
        return _non_empty(rows, max_rows=max_rows)
    finally:
        workbook.close()


def _non_empty(
    raw_rows: Iterable[Sequence[object]], *, max_rows: int
) -> list[tuple[int, list[str]]]:
    """(1-based row number, stripped cell texts) for each row with any text, read lazily so
    blank padding is never kept, and stopped as soon as the file is over its limits."""
    kept: list[tuple[int, list[str]]] = []
    for number, row in enumerate(raw_rows, 1):
        if number > max(_MAX_RAW_ROWS, max_rows * 2):
            raise IntakeError(f"File has too many rows; the limit is {max_rows}")
        if row.count(None) == len(row):
            continue
        cells = [_cell_text(value).strip() for value in row]
        if not any(cells):
            continue
        kept.append((number, cells))
        if len(kept) > max_rows + 1:  # the header plus one row too many
            raise IntakeError(f"File has more than {max_rows} rows; the limit is {max_rows}")
    return kept


def _cell_text(value: object) -> str:
    if value is None:
        return ""
    # Phone numbers and IDs often arrive as numbers; 9.18e11 must stay 918000000000.
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    # Excel dates arrive as datetimes; write them the way the ERP date parser reads them
    # ("2023-01-05", or "2023-01-05 11:51:59" when a time is set), never ISO's "T" form.
    if isinstance(value, dt.datetime):
        if value.time() == dt.time():
            return value.date().isoformat()
        return value.strftime("%Y-%m-%d %H:%M:%S")
    if isinstance(value, dt.date):
        return value.isoformat()
    return str(value)


def _to_table(non_empty: list[tuple[int, list[str]]], *, max_rows: int) -> Table:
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
