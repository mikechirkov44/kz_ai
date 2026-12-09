from datetime import date
from decimal import Decimal
from io import BytesIO
import re
from typing import Annotated, Literal, Optional
from uuid import UUID

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import Response
from openpyxl import Workbook, load_workbook
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.constants import UserRole
from app.db import get_db
from app.deps import get_current_user, require_roles, write_audit
from app.domain.articles import normalize_counterparty_name
from app.models import ClientMotivationRate, ClientMotivationRule, Counterparty, MotivationClosedMonth, QuarterlyPlan, User
from app.schemas import (
    CbrRatesResponse,
    FactShipmentList,
    MotivationReport,
    QuarterlyCommentCreate,
    QuarterlyCommentOut,
    QuarterlyPlanBulk,
    QuarterlyPlanUpsert,
    QuarterlyPlansReport,
    QuarterlyWeeklyReport,
    RecommendationsResponse,
    TurnoverReport,
)
from app.services.ai import generate_recommendations
from app.services.llm_client import maybe_enrich_recommendations
from app.services.llm_settings import get_llm_config
from app.services.recommendation_summary import prepare_summary, recommendation_summary
from app.services.odata_settings import list_connection_rows
from app.services.export_xlsx import (
    dwell_heatmap_workbook,
    motivation_workbook,
    quarterly_plans_workbook,
    quarterly_results_workbook,
    quarterly_summary_workbook,
    turnover_matrix_workbook,
    workbook_bytes,
)
from app.services.cbr_rates import get_cbr_rates
from app.services.heatmap import build_dwell_heatmap, dwell_detail_rows
from app.services.reports import (
    build_motivation_report,
    build_quarterly_plans_report,
    build_quarterly_weekly_report,
    build_turnover_report,
    compute_fact_shipments,
    list_fact_shipments,
    resolve_motivation_ids,
)
from app.services.scope import assert_counterparty_access, intersect_allowed, resolve_allowed_counterparties
from app.domain.turnover_matrix import filter_empty_turnover_rows
from app.services.turnover_matrix import build_turnover_matrix
from app.services.quarterly_results import build_quarterly_results, filter_results_clients
from app.services.quarterly_summary import (
    add_quarterly_comment,
    build_quarterly_summary,
    filter_summary_clients,
    list_quarterly_comments,
)

router = APIRouter(prefix="/api/v1/reports", tags=["reports"])


def _xlsx_response(content: bytes, filename: str) -> Response:
    return Response(
        content=content,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


def _scope_ids(db: Session, user: User, manager_id: Optional[UUID] = None):
    return resolve_allowed_counterparties(db, user, manager_id=manager_id)


def _report_scope(
    db: Session,
    user: User,
    *,
    source_id: Optional[str] = None,
    manager_id: Optional[UUID] = None,
):
    allowed = _scope_ids(db, user, manager_id)
    if not source_id:
        return allowed
    source_ids = set(
        db.scalars(
            select(Counterparty.id).where(
                Counterparty.source_id == source_id,
                Counterparty.is_folder.is_(False),
            )
        ).all()
    )
    return intersect_allowed(allowed, source_ids)


class MotivationRuleInput(BaseModel):
    category: Literal["exit", "all"]
    bonus: Annotated[Decimal, Field(ge=0, max_digits=18, decimal_places=2)]


class MotivationRuleOut(BaseModel):
    counterparty_id: UUID
    counterparty: str
    source_id: str
    effective_month: date | None
    category: Literal["exit", "all"] | None
    bonus: Decimal | None


def _effective_month(value: date | None) -> date:
    month = value or date.today().replace(day=1)
    if month.day != 1:
        raise HTTPException(status_code=422, detail="Укажите первое число месяца действия ставки.")
    return month


MOTIVATION_IMPORT_HEADERS = (
    "Организация", "Головной контрагент", "Вид доп. мотивации", "Стоимость вознаграждения",
)
MOTIVATION_IMPORT_CATEGORIES = {
    "мотивация только на вывод": "exit",
    "только на вывод": "exit",
    "мотивация на весь ассортимент": "all",
    "на весь ассортимент": "all",
}
MOTIVATION_EDIT_ROLES = require_roles(UserRole.ADMIN, UserRole.REGIONAL_DIRECTOR, UserRole.ANALYTIC)


def _closed_through(db: Session) -> date | None:
    return db.scalar(select(func.max(MotivationClosedMonth.through_month)))


def _lock_motivation_changes(db: Session) -> None:
    if db.get_bind().dialect.name == "postgresql":
        db.execute(select(func.pg_advisory_xact_lock(31042611)))


def _require_open_motivation_month(db: Session, month: date) -> None:
    _lock_motivation_changes(db)
    closed = _closed_through(db)
    if closed and month <= closed:
        raise HTTPException(status_code=409, detail=f"Ставки закрыты по {closed:%m.%Y} включительно.")


@router.get("/motivation/rules/closed-through")
def motivation_closed_through(
    db: Session = Depends(get_db),
    _: User = Depends(MOTIVATION_EDIT_ROLES),
) -> dict:
    return {"closed_through": _closed_through(db)}


@router.put("/motivation/rules/closed-through")
def close_motivation_through(
    effective_month: date,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles(UserRole.ADMIN)),
) -> dict:
    month = _effective_month(effective_month)
    if month >= _effective_month(None):
        raise HTTPException(status_code=422, detail="Закрыть можно только завершившийся месяц.")
    _lock_motivation_changes(db)
    closed = _closed_through(db)
    if closed and month <= closed:
        return {"closed_through": closed}
    db.add(MotivationClosedMonth(through_month=month))
    write_audit(db, user_id=user.id, action="close_motivation_month", details={"through": month.isoformat()})
    db.commit()
    return {"closed_through": month}


@router.get("/motivation/rules/template.xlsx")
def motivation_rules_template(_: User = Depends(MOTIVATION_EDIT_ROLES)) -> Response:
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Ставки"
    sheet.append(MOTIVATION_IMPORT_HEADERS)
    sheet.freeze_panes = "A2"
    for column in "ABCD":
        sheet.column_dimensions[column].width = 34
    return _xlsx_response(workbook_bytes(workbook), "motivation-rules-template.xlsx")


def _read_motivation_rules(content: bytes) -> list[tuple[int, tuple]]:
    try:
        workbook = load_workbook(BytesIO(content), read_only=True, data_only=False)
        try:
            sheet = workbook.worksheets[0]
            if sheet.max_row is not None and sheet.max_row > 5001:
                raise HTTPException(status_code=422, detail="Допустимо не более 5 000 строк данных.")
            rows = sheet.iter_rows(max_col=4, max_row=5002, values_only=True)
            headers = next(rows, ())
            if tuple(normalize_counterparty_name(cell) for cell in headers) != tuple(
                header.casefold() for header in MOTIVATION_IMPORT_HEADERS
            ):
                raise HTTPException(status_code=422, detail="Первая строка должна содержать заголовки из шаблона.")
            parsed = [
                (number, row) for number, row in enumerate(rows, start=2)
                if any(cell is not None and str(cell).strip() for cell in row)
            ]
            if not parsed or parsed[-1][0] > 5001:
                raise HTTPException(status_code=422, detail="Файл должен содержать от 1 до 5 000 строк данных.")
            return parsed
        finally:
            workbook.close()
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=422, detail="Не удалось открыть файл XLSX.") from exc


@router.post("/motivation/rules/import")
def import_motivation_rules(
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    user: User = Depends(MOTIVATION_EDIT_ROLES),
    effective_month: Annotated[date | None, Form()] = None,
) -> dict:
    month = _effective_month(effective_month)
    limit = 5 * 1024 * 1024
    content = file.file.read(limit + 1)
    if len(content) > limit:
        raise HTTPException(status_code=413, detail="Размер файла превышает 5 МБ.")
    rows = _read_motivation_rules(content)
    allowed = _scope_ids(db, user)
    query = select(Counterparty).where(Counterparty.participates_in_motivation, Counterparty.is_folder.is_(False))
    if allowed is not None:
        query = query.where(Counterparty.id.in_(allowed))
    clients = {}
    sources = {}
    for cp in db.scalars(query):
        clients.setdefault((cp.source_id, normalize_counterparty_name(cp.name)), []).append(cp.id)
        sources.setdefault(normalize_counterparty_name(cp.source_id), set()).add(cp.source_id)
    for source in list_connection_rows(db):
        for alias in (source.source_id, source.label):
            if alias:
                sources.setdefault(normalize_counterparty_name(alias), set()).add(source.source_id)

    errors = []
    rules = {}
    for number, (organization, client, category, bonus) in rows:
        source_ids = sources.get(normalize_counterparty_name(organization), set())
        matches = clients.get((next(iter(source_ids)), normalize_counterparty_name(client)), []) if len(source_ids) == 1 else []
        if len(source_ids) != 1 or len(matches) != 1:
            errors.append(f"Строка {number}: проверьте организацию и имя головного контрагента.")
            continue
        if matches[0] in rules:
            errors.append(f"Строка {number}: ставка этого контрагента уже указана в файле.")
            continue
        if isinstance(bonus, str):
            bonus = re.sub(r"\s+", "", bonus)
            if re.fullmatch(r"\d{1,3}(?:\.\d{3})+", bonus):
                bonus = bonus.replace(".", "")
            bonus = bonus.replace(",", ".")
        try:
            rules[matches[0]] = MotivationRuleInput(
                category=MOTIVATION_IMPORT_CATEGORIES.get(normalize_counterparty_name(category)),
                bonus=bonus,
            )
        except ValidationError:
            errors.append(f"Строка {number}: проверьте вид мотивации и сумму вознаграждения.")
    if errors:
        suffix = f" Ещё ошибок: {len(errors) - 20}." if len(errors) > 20 else ""
        raise HTTPException(status_code=422, detail=" ".join(errors[:20]) + suffix)

    _require_open_motivation_month(db, month)
    # Lock in one order across concurrent imports and single-client edits.
    locked_ids = set(db.scalars(
        select(Counterparty.id).where(Counterparty.id.in_(rules)).order_by(Counterparty.id).with_for_update()
    ))
    if locked_ids != rules.keys():
        raise HTTPException(status_code=409, detail="Справочник контрагентов изменился. Повторите импорт.")
    for counterparty_id, rule in rules.items():
        db.merge(ClientMotivationRate(
            counterparty_id=counterparty_id, effective_month=month, category=rule.category, bonus=rule.bonus,
        ))
    write_audit(
        db, user_id=user.id, action="import_motivation_rules",
        details={"count": len(rules), "effective_month": month.isoformat()},
    )
    db.commit()
    return {"imported": len(rules)}


@router.get("/motivation/rules", response_model=list[MotivationRuleOut])
def motivation_rules(
    db: Session = Depends(get_db),
    user: User = Depends(require_roles(UserRole.ADMIN, UserRole.REGIONAL_DIRECTOR, UserRole.ANALYTIC)),
):
    allowed = _scope_ids(db, user)
    rows = []
    for model in (ClientMotivationRule, ClientMotivationRate):
        query = select(model, Counterparty).join(Counterparty)
        if allowed is not None:
            query = query.where(Counterparty.id.in_(allowed))
        rows.extend(
            MotivationRuleOut(
                counterparty_id=cp.id, counterparty=cp.name, source_id=cp.source_id,
                category=rule.category, bonus=rule.bonus,
                effective_month=getattr(rule, "effective_month", None),
            )
            for rule, cp in db.execute(query)
        )
    return sorted(rows, key=lambda row: (
        row.source_id, row.counterparty.casefold(), -(row.effective_month or date.min).toordinal(),
    ))


@router.put("/motivation/rules/{counterparty_id}", status_code=204)
def save_motivation_rule(
    counterparty_id: UUID,
    data: MotivationRuleInput,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles(UserRole.ADMIN, UserRole.REGIONAL_DIRECTOR, UserRole.ANALYTIC)),
    effective_month: date | None = None,
):
    month = _effective_month(effective_month)
    assert_counterparty_access(db, user, counterparty_id)
    _require_open_motivation_month(db, month)
    cp = db.get(Counterparty, counterparty_id, with_for_update=True)
    if not cp or cp.is_folder or not cp.participates_in_motivation:
        raise HTTPException(status_code=404, detail="Головной контрагент не найден")
    db.merge(ClientMotivationRate(
        counterparty_id=cp.id, effective_month=month, category=data.category, bonus=data.bonus,
    ))
    write_audit(db, user_id=user.id, action="save_motivation_rule", details={
        "counterparty_id": str(cp.id), "effective_month": month.isoformat(),
    })
    db.commit()


@router.delete("/motivation/rules/{counterparty_id}", status_code=204)
def delete_motivation_rule(
    counterparty_id: UUID,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles(UserRole.ADMIN, UserRole.REGIONAL_DIRECTOR, UserRole.ANALYTIC)),
    effective_month: date | None = None,
):
    month = _effective_month(effective_month)
    assert_counterparty_access(db, user, counterparty_id)
    _require_open_motivation_month(db, month)
    cp = db.get(Counterparty, counterparty_id, with_for_update=True)
    if not cp or cp.is_folder or not cp.participates_in_motivation:
        raise HTTPException(status_code=404, detail="Головной контрагент не найден")
    db.merge(ClientMotivationRate(counterparty_id=counterparty_id, effective_month=month, category=None, bonus=None))
    write_audit(
        db, user_id=user.id, action="delete_motivation_rule",
        details={"counterparty_id": str(counterparty_id), "effective_month": month.isoformat()},
    )
    db.commit()


@router.get("/motivation", response_model=MotivationReport)
def motivation_report(
    year: int,
    month: int = Query(ge=1, le=12),
    counterparty_id: Optional[UUID] = None,
    counterparty_ids: Optional[list[UUID]] = Query(None),
    source_id: Optional[str] = None,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> MotivationReport:
    selected = resolve_motivation_ids(counterparty_id, counterparty_ids)
    for cid in selected:
        assert_counterparty_access(db, user, cid)
    try:
        report = build_motivation_report(
            db,
            year=year,
            month=month,
            counterparty_id=counterparty_id,
            counterparty_ids=counterparty_ids,
            source_id=source_id,
            allowed_ids=_scope_ids(db, user),
            include_detail=bool(selected),
        )
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    write_audit(
        db,
        user_id=user.id,
        action="report_motivation",
        details={
            "counterparty_ids": [str(i) for i in selected] or "all",
            "year": year,
            "month": month,
        },
    )
    db.commit()
    return report


@router.get("/motivation.xlsx")
def motivation_export(
    year: int,
    month: int = Query(ge=1, le=12),
    counterparty_id: Optional[UUID] = None,
    counterparty_ids: Optional[list[UUID]] = Query(None),
    source_id: Optional[str] = None,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> Response:
    selected = resolve_motivation_ids(counterparty_id, counterparty_ids)
    for cid in selected:
        assert_counterparty_access(db, user, cid)
    try:
        report = build_motivation_report(
            db,
            year=year,
            month=month,
            counterparty_id=counterparty_id,
            counterparty_ids=counterparty_ids,
            source_id=source_id,
            allowed_ids=_scope_ids(db, user),
            include_detail=True,
        )
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    write_audit(
        db,
        user_id=user.id,
        action="export_motivation",
        details={
            "counterparty_ids": [str(i) for i in selected] or "all",
            "year": year,
            "month": month,
        },
    )
    db.commit()
    return _xlsx_response(
        workbook_bytes(motivation_workbook(report)),
        f"motivation_{year}_{month:02d}.xlsx",
    )


@router.get("/turnover", response_model=TurnoverReport)
def turnover_report(
    view: str = Query("main", pattern="^(main|lts|counterparty|wear_type|metal_color)$"),
    year: int = Query(...),
    month: int = Query(ge=1, le=12),
    counterparty_id: Optional[UUID] = None,
    manager_id: Optional[UUID] = None,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> TurnoverReport:
    if counterparty_id:
        assert_counterparty_access(db, user, counterparty_id)
    report = build_turnover_report(
        db,
        view=view,
        year=year,
        month=month,
        counterparty_id=counterparty_id,
        allowed_ids=_scope_ids(db, user, manager_id),
    )
    write_audit(db, user_id=user.id, action="report_turnover", details={"view": view})
    db.commit()
    return report


@router.get("/turnover-matrix")
def turnover_matrix_report(
    view: str = Query("counterparty", pattern="^(main|lts|counterparty|wear_type|metal_color)$"),
    year_from: int = Query(...),
    month_from: int = Query(ge=1, le=12),
    year_to: int = Query(...),
    month_to: int = Query(ge=1, le=12),
    counterparty_id: Optional[UUID] = None,
    manager_id: Optional[UUID] = None,
    source_id: Optional[str] = None,
    hide_empty: bool = Query(False),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict:
    """Multi-month matrix matching Excel sample layouts."""
    if counterparty_id:
        assert_counterparty_access(db, user, counterparty_id)
    report = build_turnover_matrix(
        db,
        view=view,
        year_from=year_from,
        month_from=month_from,
        year_to=year_to,
        month_to=month_to,
        counterparty_id=counterparty_id,
        allowed_ids=_report_scope(db, user, source_id=source_id, manager_id=manager_id),
    )
    if hide_empty:
        report["rows"] = filter_empty_turnover_rows(report["rows"])
    write_audit(db, user_id=user.id, action="report_turnover_matrix", details={"view": view})
    db.commit()
    return report


@router.get("/turnover-matrix.xlsx")
def turnover_matrix_export(
    view: str = Query("counterparty", pattern="^(main|lts|counterparty|wear_type|metal_color)$"),
    year_from: int = Query(...),
    month_from: int = Query(ge=1, le=12),
    year_to: int = Query(...),
    month_to: int = Query(ge=1, le=12),
    counterparty_id: Optional[UUID] = None,
    manager_id: Optional[UUID] = None,
    source_id: Optional[str] = None,
    hide_empty: bool = Query(False),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> Response:
    if counterparty_id:
        assert_counterparty_access(db, user, counterparty_id)
    report = build_turnover_matrix(
        db,
        view=view,
        year_from=year_from,
        month_from=month_from,
        year_to=year_to,
        month_to=month_to,
        counterparty_id=counterparty_id,
        allowed_ids=_report_scope(db, user, source_id=source_id, manager_id=manager_id),
    )
    report["view"] = view
    if hide_empty:
        report["rows"] = filter_empty_turnover_rows(report["rows"])
    write_audit(db, user_id=user.id, action="export_turnover_matrix", details={"view": view})
    db.commit()
    return _xlsx_response(
        workbook_bytes(turnover_matrix_workbook(report)),
        f"turnover_{view}_{year_from}{month_from:02d}_{year_to}{month_to:02d}.xlsx",
    )


@router.get("/quarterly-plans", response_model=QuarterlyPlansReport)
def quarterly_plans(
    year: int,
    quarter: int = Query(ge=1, le=4),
    manager_id: Optional[UUID] = None,
    source_id: Optional[str] = None,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> QuarterlyPlansReport:
    return build_quarterly_plans_report(
        db,
        year=year,
        quarter=quarter,
        allowed_ids=_report_scope(db, user, source_id=source_id, manager_id=manager_id),
    )


@router.get("/quarterly-weekly", response_model=QuarterlyWeeklyReport)
def quarterly_weekly(
    year: int,
    quarter: int = Query(ge=1, le=4),
    manager_id: Optional[UUID] = None,
    source_id: Optional[str] = None,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> QuarterlyWeeklyReport:
    return build_quarterly_weekly_report(
        db,
        year=year,
        quarter=quarter,
        allowed_ids=_report_scope(db, user, source_id=source_id, manager_id=manager_id),
    )


@router.get("/quarterly-plans.xlsx")
def quarterly_plans_export(
    year: int,
    quarter: int = Query(ge=1, le=4),
    manager_id: Optional[UUID] = None,
    source_id: Optional[str] = None,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> Response:
    report = build_quarterly_plans_report(
        db,
        year=year,
        quarter=quarter,
        allowed_ids=_report_scope(db, user, source_id=source_id, manager_id=manager_id),
    )
    write_audit(db, user_id=user.id, action="export_quarterly_plans", details={"year": year, "quarter": quarter})
    db.commit()
    return _xlsx_response(
        workbook_bytes(quarterly_plans_workbook(report)),
        f"quarterly_plans_{year}_Q{quarter}.xlsx",
    )


@router.get("/quarterly-results")
def quarterly_results(
    year: int,
    quarter: int = Query(ge=1, le=4),
    manager_id: Optional[UUID] = None,
    source_id: Optional[str] = None,
    q: str = "",
    work_type: str = "",
    manager: str = "",
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict:
    """Плоский отчёт «Итоги квартала»: все акционные клиенты, без плана — 0."""
    report = build_quarterly_results(
        db,
        year=year,
        quarter=quarter,
        allowed_ids=_report_scope(db, user, source_id=source_id, manager_id=manager_id),
    )
    if q or work_type or manager:
        report = {
            **report,
            "clients": filter_results_clients(report["clients"], query=q, work_type=work_type, manager=manager),
        }
    write_audit(db, user_id=user.id, action="report_quarterly_results")
    db.commit()
    return report


@router.get("/quarterly-results.xlsx")
def quarterly_results_export(
    year: int,
    quarter: int = Query(ge=1, le=4),
    manager_id: Optional[UUID] = None,
    source_id: Optional[str] = None,
    q: str = "",
    work_type: str = "",
    manager: str = "",
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> Response:
    report = build_quarterly_results(
        db,
        year=year,
        quarter=quarter,
        allowed_ids=_report_scope(db, user, source_id=source_id, manager_id=manager_id),
    )
    if q or work_type or manager:
        report = {
            **report,
            "clients": filter_results_clients(report["clients"], query=q, work_type=work_type, manager=manager),
        }
    write_audit(db, user_id=user.id, action="export_quarterly_results", details={"year": year, "quarter": quarter})
    db.commit()
    return _xlsx_response(
        workbook_bytes(quarterly_results_workbook(report)),
        f"quarterly_results_{year}_Q{quarter}.xlsx",
    )


def _quarterly_summary_report(
    db: Session,
    user: User,
    *,
    year: int,
    quarter: int,
    counterparty_id: Optional[UUID],
    manager_id: Optional[UUID],
    include_empty: bool,
    q: str,
    work_type: str,
    manager: str,
    source_id: Optional[str] = None,
) -> dict:
    if counterparty_id:
        assert_counterparty_access(db, user, counterparty_id)
    report = build_quarterly_summary(
        db,
        year=year,
        quarter=quarter,
        counterparty_id=counterparty_id,
        allowed_ids=_report_scope(db, user, source_id=source_id, manager_id=manager_id),
        include_empty=include_empty,
    )
    if q or work_type or manager:
        report = {
            **report,
            "clients": filter_summary_clients(report["clients"], query=q, work_type=work_type, manager=manager),
        }
    return report


@router.get("/quarterly-summary")
def quarterly_summary(
    year: int,
    quarter: int = Query(ge=1, le=4),
    counterparty_id: Optional[UUID] = None,
    manager_id: Optional[UUID] = None,
    include_empty: bool = False,
    q: str = "",
    work_type: str = "",
    manager: str = "",
    source_id: Optional[str] = None,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict:
    """§5.4 — метрики по блокам Цвет металла / ЖЦТ / Тип изделия + план на след. квартал."""
    report = _quarterly_summary_report(
        db,
        user,
        year=year,
        quarter=quarter,
        counterparty_id=counterparty_id,
        manager_id=manager_id,
        include_empty=include_empty,
        q=q,
        work_type=work_type,
        manager=manager,
        source_id=source_id,
    )
    write_audit(db, user_id=user.id, action="report_quarterly_summary")
    db.commit()
    return report


@router.get("/quarterly-summary.xlsx")
def quarterly_summary_export(
    year: int,
    quarter: int = Query(ge=1, le=4),
    counterparty_id: Optional[UUID] = None,
    manager_id: Optional[UUID] = None,
    include_empty: bool = False,
    q: str = "",
    work_type: str = "",
    manager: str = "",
    source_id: Optional[str] = None,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> Response:
    report = _quarterly_summary_report(
        db,
        user,
        year=year,
        quarter=quarter,
        counterparty_id=counterparty_id,
        manager_id=manager_id,
        include_empty=include_empty,
        q=q,
        work_type=work_type,
        manager=manager,
        source_id=source_id,
    )
    write_audit(db, user_id=user.id, action="export_quarterly_summary", details={"year": year, "quarter": quarter})
    db.commit()
    return _xlsx_response(
        workbook_bytes(quarterly_summary_workbook(report)),
        f"quarterly_summary_{year}_Q{quarter}.xlsx",
    )


def _comment_out(db: Session, comment) -> QuarterlyCommentOut:
    author = db.get(User, comment.author_id) if comment.author_id else None
    return QuarterlyCommentOut(
        id=comment.id,
        counterparty_id=comment.counterparty_id,
        year=comment.year,
        quarter=comment.quarter,
        text=comment.text,
        created_at=comment.created_at,
        author_name=(author.full_name or author.email) if author else None,
    )


@router.get("/quarterly-comments", response_model=list[QuarterlyCommentOut])
def quarterly_comments(
    year: int,
    quarter: int = Query(ge=1, le=4),
    counterparty_id: UUID = Query(...),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> list[QuarterlyCommentOut]:
    assert_counterparty_access(db, user, counterparty_id)
    rows = list_quarterly_comments(db, year=year, quarter=quarter, counterparty_id=counterparty_id)
    return [_comment_out(db, row) for row in rows]


@router.post("/quarterly-comments", response_model=QuarterlyCommentOut)
def create_quarterly_comment(
    payload: QuarterlyCommentCreate,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> QuarterlyCommentOut:
    assert_counterparty_access(db, user, payload.counterparty_id)
    comment = add_quarterly_comment(
        db,
        year=payload.year,
        quarter=payload.quarter,
        counterparty_id=payload.counterparty_id,
        text=payload.text,
        author=user,
    )
    write_audit(
        db,
        user_id=user.id,
        action="quarterly_comment_create",
        entity_id=str(payload.counterparty_id),
        details={"year": payload.year, "quarter": payload.quarter},
    )
    db.commit()
    db.refresh(comment)
    return _comment_out(db, comment)


def _upsert_plan(db: Session, payload: QuarterlyPlanUpsert, user: User) -> QuarterlyPlan:
    existing = db.scalar(
        select(QuarterlyPlan).where(
            QuarterlyPlan.year == payload.year,
            QuarterlyPlan.quarter == payload.quarter,
            QuarterlyPlan.counterparty_id == payload.counterparty_id,
        )
    )
    if existing:
        existing.plan_value = payload.plan_value
        if payload.manager_id is not None:
            existing.manager_id = payload.manager_id
        return existing
    plan = QuarterlyPlan(
        year=payload.year,
        quarter=payload.quarter,
        counterparty_id=payload.counterparty_id,
        plan_value=payload.plan_value,
        manager_id=payload.manager_id or user.id,
    )
    db.add(plan)
    return plan


@router.post("/quarterly-plans", response_model=dict)
def upsert_quarterly_plan(
    payload: QuarterlyPlanUpsert,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles(UserRole.ADMIN, UserRole.REGIONAL_DIRECTOR, UserRole.ANALYTIC)),
) -> dict:
    plan = _upsert_plan(db, payload, user)
    write_audit(
        db,
        user_id=user.id,
        action="quarterly_plan_upsert",
        details={"counterparty_id": str(payload.counterparty_id), "year": payload.year, "quarter": payload.quarter},
    )
    db.commit()
    return {"status": "ok", "id": str(plan.id)}


@router.post("/quarterly-plans/bulk", response_model=dict)
def bulk_upsert_quarterly_plans(
    payload: QuarterlyPlanBulk,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles(UserRole.ADMIN, UserRole.REGIONAL_DIRECTOR, UserRole.ANALYTIC)),
) -> dict:
    count = 0
    for item in payload.items:
        plan_payload = QuarterlyPlanUpsert(
            year=payload.year,
            quarter=payload.quarter,
            counterparty_id=item.counterparty_id,
            plan_value=item.plan_value,
            manager_id=item.manager_id,
        )
        _upsert_plan(db, plan_payload, user)
        count += 1
    write_audit(db, user_id=user.id, action="quarterly_plan_bulk", details={"count": count})
    db.commit()
    return {"status": "ok", "upserted": count}


@router.delete("/quarterly-plans/{plan_id}", response_model=dict)
def delete_quarterly_plan(
    plan_id: UUID,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles(UserRole.ADMIN, UserRole.REGIONAL_DIRECTOR, UserRole.ANALYTIC)),
) -> dict:
    plan = db.get(QuarterlyPlan, plan_id)
    if not plan:
        raise HTTPException(status_code=404, detail="Plan not found")
    db.delete(plan)
    write_audit(db, user_id=user.id, action="quarterly_plan_delete", entity_id=str(plan_id))
    db.commit()
    return {"status": "ok", "deleted": str(plan_id)}


@router.delete("/quarterly-plans", response_model=dict)
def delete_quarterly_plan_by_keys(
    year: int,
    quarter: int = Query(ge=1, le=4),
    counterparty_id: UUID = Query(...),
    db: Session = Depends(get_db),
    user: User = Depends(require_roles(UserRole.ADMIN, UserRole.REGIONAL_DIRECTOR, UserRole.ANALYTIC)),
) -> dict:
    plan = db.scalar(
        select(QuarterlyPlan).where(
            QuarterlyPlan.year == year,
            QuarterlyPlan.quarter == quarter,
            QuarterlyPlan.counterparty_id == counterparty_id,
        )
    )
    if not plan:
        raise HTTPException(status_code=404, detail="Plan not found")
    db.delete(plan)
    write_audit(
        db,
        user_id=user.id,
        action="quarterly_plan_delete",
        details={"counterparty_id": str(counterparty_id), "year": year, "quarter": quarter},
    )
    db.commit()
    return {"status": "ok"}


@router.get("/fact-shipments", response_model=FactShipmentList)
def fact_shipments(
    year: int,
    quarter: int = Query(ge=1, le=4),
    counterparty_id: Optional[UUID] = None,
    source_id: Optional[str] = None,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> FactShipmentList:
    allowed = _report_scope(db, user, source_id=source_id)
    if counterparty_id:
        cp = assert_counterparty_access(db, user, counterparty_id)
        if not cp.is_promo or (allowed is not None and counterparty_id not in allowed):
            raise HTTPException(status_code=404, detail="Контрагент не участвует в акции")
        try:
            item = compute_fact_shipments(db, counterparty_id=counterparty_id, year=year, quarter=quarter)
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return FactShipmentList(year=year, quarter=quarter, items=[item])
    items = list_fact_shipments(
        db,
        year=year,
        quarter=quarter,
        allowed_ids=allowed,
    )
    return FactShipmentList(year=year, quarter=quarter, items=items)


@router.get("/recommendations", response_model=RecommendationsResponse)
def recommendations(
    counterparty_id: Optional[UUID] = None,
    manager_id: Optional[UUID] = None,
    source_id: Optional[str] = None,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles(UserRole.ADMIN, UserRole.REGIONAL_DIRECTOR, UserRole.ANALYTIC, UserRole.MANAGER)),
    prepare_ai: bool = False,
) -> RecommendationsResponse:
    if counterparty_id:
        assert_counterparty_access(db, user, counterparty_id)
    report = generate_recommendations(
        db, counterparty_id=counterparty_id,
        allowed_ids=_report_scope(db, user, source_id=source_id, manager_id=manager_id),
    )
    write_audit(db, user_id=user.id, action="report_recommendations")
    db.commit()
    if prepare_ai and report.items and get_llm_config(db).enabled:
        report.llm_snapshot = prepare_summary(report, user.id)
        if report.llm_snapshot is None:
            report.llm_status = "error"
            report.llm_error = "Сводка ИИ временно недоступна."
    return report


@router.post("/recommendations/summary")
def recommendations_summary(
    snapshot: Annotated[str, Query(pattern=r"^[a-f0-9]{64}$")],
    db: Session = Depends(get_db),
    user: User = Depends(require_roles(UserRole.ADMIN, UserRole.REGIONAL_DIRECTOR, UserRole.ANALYTIC, UserRole.MANAGER)),
) -> dict:
    config = get_llm_config(db)
    owner = user.id
    db.rollback()
    return recommendation_summary(snapshot, owner, config)


@router.post("/recommendations/enrich", response_model=RecommendationsResponse)
def recommendations_enrich(
    report: RecommendationsResponse,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles(UserRole.ADMIN, UserRole.REGIONAL_DIRECTOR, UserRole.ANALYTIC, UserRole.MANAGER)),
    compact: bool = False,
    comments_only: bool = False,
) -> RecommendationsResponse:
    report = maybe_enrich_recommendations(db, report, comments_only=comments_only)
    write_audit(db, user_id=user.id, action="report_recommendations_enrich")
    db.commit()
    if compact:
        report.items = [item for item in report.items if item.llm_comment]
    return report


@router.get("/cbr-rates", response_model=CbrRatesResponse)
def cbr_rates(_: User = Depends(get_current_user)) -> dict:
    return get_cbr_rates()


@router.get("/dwell-heatmap")
def dwell_heatmap(
    manager_id: Optional[UUID] = None,
    source_id: Optional[str] = None,
    full: bool = False,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict:
    limits = {"max_counterparties": None, "max_articles": None} if full else {}
    report = build_dwell_heatmap(
        db, allowed_ids=_report_scope(db, user, source_id=source_id, manager_id=manager_id), **limits
    )
    write_audit(db, user_id=user.id, action="report_dwell_heatmap")
    db.commit()
    return report


@router.get("/dwell-heatmap/details")
def dwell_heatmap_details(
    manager_id: Optional[UUID] = None,
    source_id: Optional[str] = None,
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=100),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> dict:
    report = build_dwell_heatmap(
        db, allowed_ids=_report_scope(db, user, source_id=source_id, manager_id=manager_id),
        max_counterparties=None, max_articles=None,
    )
    rows = dwell_detail_rows(report)
    start = (page - 1) * page_size
    return {"as_of": report["as_of"], "total": len(rows), "items": rows[start:start + page_size]}


@router.get("/dwell-heatmap.xlsx")
def dwell_heatmap_export(
    manager_id: Optional[UUID] = None,
    source_id: Optional[str] = None,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> Response:
    report = build_dwell_heatmap(
        db, allowed_ids=_report_scope(db, user, source_id=source_id, manager_id=manager_id),
        max_counterparties=None, max_articles=None,
    )
    wb = dwell_heatmap_workbook(dwell_detail_rows(report), report["as_of"])
    write_audit(db, user_id=user.id, action="export_dwell_heatmap")
    db.commit()
    return _xlsx_response(workbook_bytes(wb), f"dwell-heatmap-{report['as_of']}.xlsx")
