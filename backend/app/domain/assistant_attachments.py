"""Extract bounded, inert text from files attached to an assistant turn."""

from io import BytesIO
from pathlib import PurePosixPath
from zipfile import BadZipFile, ZipFile

from openpyxl import load_workbook

MAX_FILES = 3
MAX_FILE_BYTES = 2 * 1024 * 1024
MAX_CONTEXT_CHARS = 4500
MAX_SHEETS = 3
MAX_ROWS = 50
MAX_COLUMNS = 16
_MAX_UNPACKED_BYTES = 16 * 1024 * 1024


def extract_attachment(filename: str, data: bytes) -> dict[str, str | bool]:
    name = PurePosixPath(filename.replace("\\", "/")).name
    suffix = PurePosixPath(name).suffix.lower()
    if suffix not in {".md", ".xlsx"}:
        raise ValueError("Поддерживаются файлы .md и .xlsx.")
    if len(data) > MAX_FILE_BYTES:
        raise ValueError("Размер файла превышает 2 МБ.")

    shortened = False
    if suffix == ".md":
        try:
            text = data.decode("utf-8-sig").strip()
        except UnicodeDecodeError as exc:
            raise ValueError("Сохраните Markdown в кодировке UTF-8.") from exc
        if "\x00" in text:
            raise ValueError("Markdown должен содержать текст.")
    else:
        text, shortened = _workbook_text(data)
    if not text:
        raise ValueError("В файле нет доступного текста или значений.")
    return {
        "name": name[:160],
        "kind": "rules" if suffix == ".md" else "table",
        "text": text[:MAX_CONTEXT_CHARS],
        "truncated": shortened or len(text) > MAX_CONTEXT_CHARS,
    }


def _workbook_text(data: bytes) -> tuple[str, bool]:
    try:
        with ZipFile(BytesIO(data)) as archive:
            entries = archive.infolist()
            if len(entries) > 512 or sum(entry.file_size for entry in entries) > _MAX_UNPACKED_BYTES:
                raise ValueError("Распакованная книга слишком велика.")
            for entry in entries:
                if entry.filename.lower().endswith((".xml", ".rels")):
                    # Excel workbooks do not require DTDs. Check UTF-8 and UTF-16.
                    if b"<!DOCTYPE" in archive.read(entry).replace(b"\x00", b"").upper():
                        raise ValueError("Эта структура книги Excel не поддерживается.")
    except (BadZipFile, RuntimeError, NotImplementedError, OSError) as exc:
        raise ValueError("Не удалось открыть книгу Excel.") from exc

    lines: list[str] = []
    try:
        book = load_workbook(BytesIO(data), read_only=True, data_only=True, keep_links=False)
        try:
            sheets = [sheet for sheet in book.worksheets if sheet.sheet_state == "visible"]
            shortened = len(sheets) > MAX_SHEETS
            for sheet in sheets[:MAX_SHEETS]:
                shortened |= (sheet.max_column or 0) > MAX_COLUMNS
                sheet_lines = []
                for number, row in enumerate(sheet.iter_rows(
                    max_row=MAX_ROWS + 1, max_col=MAX_COLUMNS, values_only=True,
                ), start=1):
                    if number > MAX_ROWS:
                        shortened |= (sheet.max_row or 0) > MAX_ROWS or any(value is not None for value in row)
                        break
                    cells = [str(value).replace("\n", " ").replace("\t", " ") if value is not None else "" for value in row]
                    if any(cells):
                        sheet_lines.append(f"{number}: " + "\t".join(cells).rstrip())
                if sheet_lines:
                    lines.extend([f"Лист: {sheet.title}", *sheet_lines])
        finally:
            book.close()
    except Exception as exc:
        raise ValueError("Не удалось прочитать книгу Excel. Проверьте формат .xlsx.") from exc
    return "\n".join(lines), shortened
