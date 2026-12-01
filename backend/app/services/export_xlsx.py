"""Build Excel workbooks for report/catalog exports."""

from __future__ import annotations

from datetime import date
from io import BytesIO
from typing import Any, Iterable, Sequence

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from app.constants import PROMO_MOTIVATION_GRADE
from app.domain.articles import nomenclature_label
from app.domain.quarterly import (
    total_quarterly_plan_row,
    total_quarterly_results_row,
    total_quarterly_summary_client,
)
from app.domain.turnover import join_value_and_trend, total_turnover_months


def _style_header(ws, columns: Sequence[str]) -> None:
    bold = Font(bold=True)
    for idx, title in enumerate(columns, start=1):
        cell = ws.cell(row=1, column=idx, value=title)
        cell.font = bold
        ws.column_dimensions[get_column_letter(idx)].width = min(max(len(title) + 2, 12), 36)


def rows_to_workbook(columns: Sequence[str], rows: Iterable[Sequence[Any]], sheet_name: str = "Данные") -> Workbook:
    wb = Workbook()
    ws = wb.active
    ws.title = sheet_name[:31]
    _style_header(ws, columns)
    for r_idx, row in enumerate(rows, start=2):
        for c_idx, value in enumerate(row, start=1):
            ws.cell(row=r_idx, column=c_idx, value=value)
    return wb


def workbook_bytes(wb: Workbook) -> bytes:
    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()


def dwell_heatmap_workbook(rows: Iterable[dict], as_of: str) -> Workbook:
    columns = ("Дата отчёта", "База 1С", "Клиент", "Артикул", "Номенклатура",
               "Месяцев без продаж", "Остаток, шт.", "Продажи, шт.", "Оборачиваемость, %")
    report_date = date.fromisoformat(as_of)
    wb = rows_to_workbook(columns, (
        (report_date, row["source_id"], row["counterparty"], row["article"], row["article_name"],
         row["months_without_sales"], row["stock_qty"], row["sales_qty"], row["turnover_percent"])
        for row in rows
    ), sheet_name="Теплокарта")
    ws = wb.active
    ws.freeze_panes = "F2"
    ws.auto_filter.ref = ws.dimensions
    for column in ("C", "E"):
        ws.column_dimensions[column].width = 38
    for row in ws.iter_rows(min_row=2, max_col=5):
        row[0].number_format = "dd.mm.yyyy"
        for cell in row:
            if cell.data_type in {"f", "e"}:
                cell.data_type = "s"
    return wb


_MOTIVATION_COLUMNS = [
    "Ценовые диапазоны / Номенклатура",
    "Продано (шт)",
    "Вознаграждение",
    "Итого вознаграждение",
    "Стоимость",
    "Стоимость расчётная",
    "Разница %",
]


def _motivation_line(item: Any) -> tuple[Any, ...]:
    return (
        nomenclature_label(item.article, item.name),
        float(item.quantity),
        float(item.bonus_per_unit),
        float(item.total_bonus),
        float(item.cost_amount or 0),
        float(item.calculated_amount) if item.calculated_amount is not None else None,
        float(item.difference_percent) if item.difference_percent is not None else None,
    )


def _motivation_detail_rows(report: Any) -> list[tuple[str, tuple[Any, ...]]]:
    rows: list[tuple[str, tuple[Any, ...]]] = []
    groups = list(getattr(report, "groups", None) or [])
    if not groups and getattr(report, "items", None):
        for item in report.items:
            rows.append(("item", _motivation_line(item)))
    else:
        for group in groups:
            rows.append(
                (
                    "range",
                    (
                        group.grade if group.grade == PROMO_MOTIVATION_GRADE
                        else f"{group.grade} · {float(group.bonus_per_unit):.0f}",
                        float(group.quantity),
                        float(group.bonus_per_unit),
                        float(group.total_bonus),
                        float(group.total_cost),
                        float(group.total_calculated_cost) if group.total_calculated_cost else None,
                        float(group.difference_percent) if group.difference_percent is not None else None,
                    ),
                )
            )
            for item in group.items:
                rows.append(("item", _motivation_line(item)))
    sold = sum(float(group.quantity or 0) for group in groups)
    if not sold and getattr(report, "items", None):
        sold = sum(float(item.quantity or 0) for item in report.items)
    rows.append(
        (
            "total",
            (
                "Итого",
                sold or None,
                None,
                float(getattr(report, "total_bonus", 0) or 0),
                float(getattr(report, "total_cost", 0) or 0),
                float(getattr(report, "total_calculated_cost", 0) or 0) or None,
                float(report.difference_percent) if getattr(report, "difference_percent", None) is not None else None,
            ),
        )
    )
    return rows


_THIN_BORDER = Border(
    left=Side(style="thin", color="000000"),
    right=Side(style="thin", color="000000"),
    top=Side(style="thin", color="000000"),
    bottom=Side(style="thin", color="000000"),
)
_MONEY_FORMAT = "#,##0"
_PERCENT_FORMAT = "0.00"
_MOTIVATION_WIDTHS = (42, 14, 18, 24, 16, 22, 14)
_HIGHLIGHT_FILL = PatternFill("solid", fgColor="F3F4F6")


def _write_motivation_cell(cell, column: int, value: Any, *, bold: bool, fill: bool = False) -> None:
    cell.value = value
    cell.border = _THIN_BORDER
    cell.font = Font(bold=bold)
    if fill:
        cell.fill = _HIGHLIGHT_FILL
    cell.alignment = Alignment(horizontal="left" if column == 1 else "right")
    if isinstance(value, (int, float)) and column == 7:
        cell.number_format = _PERCENT_FORMAT
    elif isinstance(value, (int, float)) and column >= 2:
        cell.number_format = _MONEY_FORMAT


def _write_motivation_table(ws, start_row: int, rows: Sequence[tuple[str, Sequence[Any]]]) -> int:
    for column, title in enumerate(_MOTIVATION_COLUMNS, start=1):
        _write_motivation_cell(ws.cell(row=start_row, column=column), column, title, bold=True)
    for offset, (kind, row) in enumerate(rows, start=1):
        highlighted = kind in {"range", "total"}
        for column, value in enumerate(row, start=1):
            _write_motivation_cell(
                ws.cell(row=start_row + offset, column=column),
                column,
                value,
                bold=highlighted,
                fill=highlighted,
            )
    return start_row + 1 + len(rows)


def _prepare_motivation_sheet(ws) -> None:
    for column, width in enumerate(_MOTIVATION_WIDTHS, start=1):
        ws.column_dimensions[get_column_letter(column)].width = width


def motivation_workbook(report: Any) -> Workbook:
    client_reports = list(getattr(report, "client_reports", None) or [])
    if len(client_reports) > 1:
        wb = Workbook()
        ws = wb.active
        ws.title = "Мотивация"
        _prepare_motivation_sheet(ws)
        row = 1
        for index, client in enumerate(client_reports):
            title = ws.cell(row=row, column=1, value=client.counterparty)
            title.font = Font(bold=True)
            row = _write_motivation_table(ws, row + 1, _motivation_detail_rows(client))
            if index < len(client_reports) - 1:
                row += 1
        return wb

    rows = _motivation_detail_rows(report)
    wb = Workbook()
    ws = wb.active
    ws.title = "Мотивация"
    _prepare_motivation_sheet(ws)
    _write_motivation_table(ws, 1, rows)
    meta = wb.create_sheet("Итог", 0)
    meta["A1"] = "Контрагент"
    meta["B1"] = report.counterparty
    meta["A2"] = "Период"
    meta["B2"] = report.period
    meta["A3"] = "Итого вознаграждение"
    meta["B3"] = float(report.total_bonus)
    meta["A4"] = "Стоимость"
    meta["B4"] = float(getattr(report, "total_cost", 0) or 0)
    meta["A5"] = "Стоимость расчётная"
    meta["B5"] = float(getattr(report, "total_calculated_cost", 0) or 0)
    meta["A6"] = "Разница %"
    meta["B6"] = float(report.difference_percent) if getattr(report, "difference_percent", None) is not None else None
    if getattr(report, "clients", None):
        clients_ws = wb.create_sheet("По клиентам")
        _style_header(
            clients_ws,
            ["Контрагент", "Продано", "Строк", "Вознаграждение", "Стоимость", "Расчётная", "Разница %"],
        )
        for idx, row in enumerate(report.clients, start=2):
            clients_ws.cell(row=idx, column=1, value=row.counterparty)
            clients_ws.cell(row=idx, column=2, value=float(row.quantity))
            clients_ws.cell(row=idx, column=3, value=row.lines)
            clients_ws.cell(row=idx, column=4, value=float(row.total_bonus))
            clients_ws.cell(row=idx, column=5, value=float(getattr(row, "total_cost", 0) or 0))
            clients_ws.cell(row=idx, column=6, value=float(getattr(row, "total_calculated_cost", 0) or 0))
            diff = getattr(row, "difference_percent", None)
            clients_ws.cell(row=idx, column=7, value=float(diff) if diff is not None else None)
    return wb


_GROUPED_TURNOVER_VIEWS = frozenset({"lts", "wear_type", "metal_color"})


def turnover_matrix_workbook(report: dict) -> Workbook:
    months: list[str] = list(report.get("months") or [])
    view = report.get("view") or "matrix"
    is_main = view == "main"
    grouped = view in _GROUPED_TURNOVER_VIEWS
    if grouped:
        base_cols = ["Контрагент", "Измерение"]
    else:
        base_cols = ["Измерение"]
    if is_main:
        base_cols += ["Артикул", "Тип изделия", "Цвет металла", "ЖЦТ", "Тип работы", "% типа работы"]
    month_cols: list[str] = []
    for m in months:
        if is_main:
            month_cols += [
                f"{m} Ост.нач",
                f"{m} Реал.",
                f"{m} Возвр.",
                f"{m} Ост.кон",
                f"{m} Прод.",
                f"{m} Об-ть %",
            ]
        else:
            month_cols += [f"{m} Ост.нач", f"{m} Ост.кон", f"{m} Прод.", f"{m} Об-ть %"]
    columns = base_cols + month_cols
    rows: list[list[Any]] = []
    for r in report.get("rows") or []:
        if grouped:
            measure = r.get("dimension") or ("Итого" if r.get("row_type") == "counterparty" else "")
            row: list[Any] = [r.get("counterparty") or "", measure]
        else:
            row = [r.get("dimension") or r.get("counterparty") or ""]
        if is_main:
            row += [
                r.get("article"),
                r.get("wear_type"),
                r.get("metal_color"),
                r.get("lts"),
                r.get("work_type"),
                r.get("work_type_percent"),
            ]
        for m in months:
            cell = (r.get("months") or {}).get(m) or {}
            if is_main:
                row += [
                    cell.get("stock_begin", 0),
                    cell.get("realization", 0),
                    cell.get("return_qty", 0),
                    cell.get("stock_end", 0),
                    cell.get("sales", 0),
                    cell.get("turnover_percent", 0),
                ]
            else:
                row += [
                    cell.get("stock_begin", 0),
                    cell.get("stock_end", 0),
                    cell.get("sales", 0),
                    cell.get("turnover_percent", 0),
                ]
        rows.append(row)
    if report.get("rows") and months:
        total_cells = total_turnover_months(report.get("rows") or [], months)
        if grouped:
            total_row: list[Any] = ["Итого", "Итого"]
        else:
            total_row = ["Итого"]
        if is_main:
            total_row += [None, None, None, None, None, None]
        for m in months:
            cell = total_cells.get(m) or {}
            if is_main:
                total_row += [
                    cell.get("stock_begin", 0),
                    cell.get("realization", 0),
                    cell.get("return_qty", 0),
                    cell.get("stock_end", 0),
                    cell.get("sales", 0),
                    float(cell.get("turnover_percent", 0) or 0),
                ]
            else:
                total_row += [
                    cell.get("stock_begin", 0),
                    cell.get("stock_end", 0),
                    cell.get("sales", 0),
                    float(cell.get("turnover_percent", 0) or 0),
                ]
        rows.append(total_row)
    wb = rows_to_workbook(columns, rows, "Оборачиваемость")
    sheet = wb.active
    if sheet.max_row and sheet.max_column:
        sheet.auto_filter.ref = sheet.dimensions
    if grouped:
        for cells in sheet.iter_rows(min_row=2, max_col=2):
            if cells[1].value != "Итого":
                continue
            for cell in sheet[cells[0].row]:
                cell.font = Font(bold=True)
    return wb


def quarterly_plans_workbook(report: Any) -> Workbook:
    columns = [
        "Головной контрагент",
        "Менеджер",
        "Тип работы",
        "% типа работы",
        "План на квартал",
        "Факт квартал",
        "% выполнения",
        "Динамика",
    ]
    rows = [
        (
            c.counterparty,
            getattr(c, "manager_name", None),
            getattr(c, "work_type_label", None) or getattr(c, "work_type", None),
            float(c.work_type_percent) if getattr(c, "work_type_percent", None) is not None else None,
            float(c.plan),
            float(c.fact),
            float(c.percent),
            join_value_and_trend(c.dynamics, getattr(c, "dynamics_trend", None)),
        )
        for c in report.clients
    ]
    if report.clients:
        total = total_quarterly_plan_row(report.clients)
        rows.append(
            (
                total["counterparty"],
                total["manager_name"],
                total["work_type_label"] or total["work_type"],
                float(total["work_type_percent"]) if total["work_type_percent"] is not None else None,
                float(total["plan"]),
                float(total["fact"]),
                float(total["percent"]),
                None,
            )
        )
    return rows_to_workbook(columns, rows, "ПланФакт")


def quarterly_results_workbook(report: Any) -> Workbook:
    """Плоский отчёт «Итоги квартала» — 15 колонок ТЗ."""
    labels = report.get("labels") if isinstance(report, dict) else getattr(report, "labels", {}) or {}
    clients = report.get("clients") if isinstance(report, dict) else getattr(report, "clients", []) or []
    columns = [
        "Головной контрагент",
        "Менеджер",
        "Тип работы",
        "% типа работы",
        labels.get("plan", "План отгрузок последний квартал"),
        labels.get("shipment_fact", "Факт отгрузок последний"),
        labels.get("shipment_percent", "% выполнения"),
        labels.get("shipment_prev", "Факт отгрузок пред. кв."),
        labels.get("shipment_prev2", "Факт отгрузок предпред. кв."),
        labels.get("shipment_dynamics", "Динамика отгрузок"),
        labels.get("sales", "Продажи последний кв."),
        labels.get("sales_prev", "Продажи пред. кв."),
        labels.get("sales_prev2", "Продажи предпред. кв."),
        labels.get("sales_dynamics", "Динамика продаж"),
        "Комментарий",
    ]
    rows = [
        (
            c.get("counterparty"),
            c.get("manager_name"),
            c.get("work_type_label") or c.get("work_type"),
            c.get("work_type_percent"),
            c.get("plan"),
            c.get("shipment_fact"),
            c.get("shipment_percent"),
            c.get("shipment_prev_quarter"),
            c.get("shipment_prev2_quarter"),
            join_value_and_trend(c.get("shipment_dynamics_percent"), c.get("shipment_dynamics_trend")),
            c.get("sales_total"),
            c.get("sales_prev_quarter"),
            c.get("sales_prev2_quarter"),
            join_value_and_trend(c.get("dynamics_percent"), c.get("dynamics_trend")),
            c.get("comment"),
        )
        for c in clients
    ]
    if clients:
        total = total_quarterly_results_row(clients)
        rows.append(
            (
                total["counterparty"],
                total["manager_name"],
                total["work_type_label"] or total["work_type"],
                total["work_type_percent"],
                float(total["plan"]),
                float(total["shipment_fact"]),
                float(total["shipment_percent"]),
                float(total["shipment_prev_quarter"]),
                float(total["shipment_prev2_quarter"]),
                join_value_and_trend(total["shipment_dynamics_percent"], total["shipment_dynamics_trend"]),
                float(total["sales_total"]),
                float(total["sales_prev_quarter"]),
                float(total["sales_prev2_quarter"]),
                join_value_and_trend(total["dynamics_percent"], total["dynamics_trend"]),
                total["comment"],
            )
        )
    return rows_to_workbook(columns, rows, "Итоги квартала")


def nomenclature_workbook(items: Iterable[dict]) -> Workbook:
    columns = [
        "Артикул",
        "Наименование",
        "ЖЦТ",
        "Дата ЖЦТ",
        "Тип",
        "Цвет",
        "Направление",
        "Комплект",
        "Дата карточки",
        "Акция",
        "База",
        "Штрихкод",
    ]
    rows = [
        (
            n.get("article"),
            n.get("name"),
            n.get("lts"),
            n.get("lts_date"),
            n.get("wear_type"),
            n.get("metal_color"),
            n.get("direction"),
            n.get("kit_article"),
            n.get("card_created_at"),
            "да" if n.get("is_promo") else "нет",
            n.get("source_id"),
            n.get("barcode"),
        )
        for n in items
    ]
    return rows_to_workbook(columns, rows, "Номенклатура")


def extra_properties_cell(value: object) -> str:
    if not isinstance(value, dict) or not value:
        return ""
    return "; ".join(f"{key}: {item}" for key, item in sorted(value.items(), key=lambda kv: str(kv[0])))


def counterparties_workbook(items: Iterable[dict]) -> Workbook:
    columns = [
        "Наименование",
        "Код",
        "Полное наименование",
        "Правовой статус",
        "БИН/ИИН",
        "Документ",
        "РНН",
        "СИК",
        "ОКПО",
        "КБЕ",
        "Руководитель",
        "Расписание",
        "Комментарий",
        "Доп. сведения",
        "Тип работы",
        "% типа работы",
        "Акция",
        "Менеджер",
        "Регион",
        "База",
        "Магазины",
    ]
    rows = [
        (
            c.get("name"),
            c.get("code"),
            c.get("full_name"),
            c.get("legal_status"),
            c.get("iin"),
            c.get("identity_document"),
            c.get("rnn"),
            c.get("sik"),
            c.get("okpo"),
            c.get("kbe"),
            c.get("director_name"),
            c.get("work_schedule"),
            c.get("comment"),
            extra_properties_cell(c.get("extra_properties")),
            c.get("work_type_label") or c.get("work_type"),
            c.get("work_type_percent"),
            "да" if c.get("is_promo") else "нет",
            c.get("manager_name"),
            c.get("region"),
            c.get("source_id"),
            ", ".join(c.get("shops") or []),
        )
        for c in items
    ]
    return rows_to_workbook(columns, rows, "Контрагенты")


def documents_workbook(items: Iterable[dict]) -> Workbook:
    columns = ["Дата", "Номер", "Контрагент", "Строк", "Кол-во", "Сумма", "База"]
    rows = [
        (
            d.get("doc_date"),
            d.get("doc_number"),
            d.get("counterparty"),
            d.get("lines"),
            d.get("quantity"),
            d.get("amount"),
            d.get("source_id"),
        )
        for d in items
    ]
    return rows_to_workbook(columns, rows, "Документы")


_BLOCK_FILL = {
    "metal_color": PatternFill("solid", fgColor="CCFBF1"),
    "lts": PatternFill("solid", fgColor="FEF3C7"),
    "wear_type": PatternFill("solid", fgColor="E0E7FF"),
}


def matrix_recommendations_export(mrow: dict, *, client: dict | None = None, is_total: bool = False) -> str | None:
    facts = str(mrow.get("recommendations_text") or "").strip()
    tip = str(mrow.get("recommendations_llm") or "").strip()
    if is_total and client:
        if not facts:
            facts = str(client.get("recommendations_text") or "").strip()
        if not tip:
            tip = str(client.get("recommendations_llm") or "").strip()
    if tip:
        return tip
    return facts or None


def quarterly_summary_workbook(report: Any) -> Workbook:
    """Широкая матрица как на листе 6 ТЗ."""
    labels = report.get("labels") if isinstance(report, dict) else getattr(report, "labels", {}) or {}
    clients = report.get("clients") if isinstance(report, dict) else getattr(report, "clients", []) or []
    block_keys = ("metal_color", "lts", "wear_type")
    block_titles = {
        "metal_color": "Цвет металла",
        "lts": "ЖЦТ",
        "wear_type": "Тип изделия",
    }
    metric_titles = [
        "",
        "ср остаток на квартал",
        labels.get("sales", "итого продажи"),
        labels.get("turnover", "Об-ть квартала"),
        labels.get("avg_turnover", "Ср. об-ть за квартал"),
    ]
    left = ["Контрагент", "Тип работы контрагента", "% типа работ", labels.get("plan", "План отгрузки")]
    right = [
        labels.get("sales_prev", "итого продажи пред. кв."),
        labels.get("sales_prev2", "итого продажи предпред. кв."),
        labels.get("dynamics", "Динамика"),
        "Комментарий",
        labels.get("next_plan", "План работы на след. кв (шт)"),
        "Рекомендации",
    ]

    wb = Workbook()
    ws = wb.active
    ws.title = "Итоги квартала"
    bold = Font(bold=True)
    wrap = Alignment(wrap_text=True, horizontal="center", vertical="center")
    left_align = Alignment(vertical="center")

    row1 = left + [block_titles[k] for k in block_keys for _ in range(5)] + right
    row2 = [""] * 4 + metric_titles * 3 + [""] * 6
    for idx, value in enumerate(row1, start=1):
        cell = ws.cell(row=1, column=idx, value=value)
        cell.font = bold
        cell.alignment = wrap
    for idx, value in enumerate(row2, start=1):
        cell = ws.cell(row=2, column=idx, value=value)
        cell.font = bold
        cell.alignment = wrap

    # merge left headers vertically, block titles, right headers
    for col in range(1, 5):
        ws.merge_cells(start_row=1, start_column=col, end_row=2, end_column=col)
    start = 5
    for key in block_keys:
        ws.merge_cells(start_row=1, start_column=start, end_row=1, end_column=start + 4)
        fill = _BLOCK_FILL[key]
        for col in range(start, start + 5):
            ws.cell(row=1, column=col).fill = fill
            ws.cell(row=2, column=col).fill = fill
        start += 5
    for col in range(start, start + 6):
        ws.merge_cells(start_row=1, start_column=col, end_row=2, end_column=col)

    r_idx = 3
    export_clients = list(clients)
    if export_clients:
        export_clients.append(total_quarterly_summary_client(export_clients))
    for client in export_clients:
        matrix = client.get("matrix") or []
        n_rows = max(len(matrix), 1)
        first = r_idx
        last = r_idx + n_rows - 1
        for i, mrow in enumerate(matrix or [{}]):
            is_total = bool(mrow.get("is_total"))
            values: list[Any] = [
                client.get("counterparty") if i == 0 else "",
                client.get("work_type_label") if i == 0 else "",
                client.get("work_type_percent") if i == 0 else "",
                client.get("plan") if i == 0 else "",
            ]
            for key in block_keys:
                cell = mrow.get(key) or {}
                if cell.get("is_empty"):
                    values.extend([cell.get("dimension"), "-", "-", "-", "-"])
                else:
                    values.extend(
                        [
                            cell.get("dimension"),
                            cell.get("avg_stock"),
                            cell.get("sales_total"),
                            cell.get("quarter_turnover_percent"),
                            cell.get("avg_month_turnover_percent"),
                        ]
                    )
            if is_total:
                values.extend(
                    [
                        client.get("sales_prev_quarter"),
                        client.get("sales_prev2_quarter"),
                        join_value_and_trend(
                            client.get("dynamics_qty")
                            if client.get("dynamics_qty") is not None
                            else client.get("dynamics_percent"),
                            client.get("dynamics_trend"),
                        ),
                        client.get("comment"),
                        client.get("next_quarter_plan"),
                        matrix_recommendations_export(mrow, client=client, is_total=True),
                    ]
                )
            else:
                values.extend([None] * 5 + [matrix_recommendations_export(mrow)])
            for c_idx, value in enumerate(values, start=1):
                cell = ws.cell(row=r_idx, column=c_idx, value=value)
                cell.alignment = left_align
                if is_total:
                    cell.font = bold
            r_idx += 1
        if last > first:
            for col in (1, 2, 3, 4):
                ws.merge_cells(start_row=first, start_column=col, end_row=last, end_column=col)
        r_idx += 1  # spacer between clients

    widths = [22, 18, 12, 16] + [14] * 15 + [14, 14, 14, 28, 16, 40]
    for idx, width in enumerate(widths, start=1):
        ws.column_dimensions[get_column_letter(idx)].width = width
    ws.row_dimensions[1].height = 28
    ws.row_dimensions[2].height = 32
    ws.freeze_panes = "E3"
    return wb
