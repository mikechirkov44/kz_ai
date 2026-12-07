from __future__ import annotations

import hashlib
import io
from collections import defaultdict
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Optional
from uuid import UUID

import pandas as pd
from fastapi import UploadFile
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.config import settings
from app.constants import UploadStatus, UploadType, UserRole
from app.domain.motivation import finite_decimal
from app.domain.articles import (
    build_known_articles,
    index_nomenclature_for_articles,
    lookup_keys_for_excel,
    normalize_article,
    unique_nomenclatures,
)
from app.domain.excel_validation import (
    RowError,
    articles_from_records,
    normalize_counterparty_name,
    validate_upload_dataframe,
)
from app.domain.managers import counterparty_belongs_to_manager, display_manager_name
from app.domain.manual_upload import MANUAL_FILE_NAME, records_from_manual_rows, require_manual_period
from app.domain.quarterly_plan_upload import parse_quarterly_plan_records
from app.domain.upload_batch import merge_upload_status, tag_error_message
from app.domain.upload_preview import normalize_upload_errors, spreadsheet_preview
from app.services.counterparty_utils import counterparty_trees, grouped_shops
from app.models import (
    ClientSale,
    ClientStock,
    Counterparty,
    PromoMotivation,
    QuarterlyPlan,
    UploadLog,
    User,
)
from app.schemas import ManualUploadRequest, UploadErrorItem, UploadPreviewResponse, UploadResponse
from app.services.reports import (
    batch_avg_realization_prices,
    choose_counterparty_by_prices,
    marked_up_average_price,
)


def _file_hash(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def stored_upload_path(file_hash: str, file_name: str) -> Path:
    return Path(settings.upload_dir) / f"{file_hash}_{file_name}"


def remove_upload(db: Session, upload: UploadLog) -> dict[str, int]:
    """Drop rows written by this file. Quarterly plan amounts stay: they are not tied to the upload."""
    upload_id = upload.id
    path = stored_upload_path(upload.file_hash, upload.file_name)
    removed_sales = db.execute(delete(ClientSale).where(ClientSale.upload_id == upload_id)).rowcount or 0
    removed_stocks = db.execute(delete(ClientStock).where(ClientStock.upload_id == upload_id)).rowcount or 0
    removed_promo = db.execute(delete(PromoMotivation).where(PromoMotivation.upload_id == upload_id)).rowcount or 0
    db.delete(upload)
    db.commit()
    if path.is_file():
        path.unlink()
    return {
        "removed_sales": int(removed_sales),
        "removed_stocks": int(removed_stocks),
        "removed_promo": int(removed_promo),
    }


def _cell_from_frame(value: object) -> object:
    if value is None:
        return None
    try:
        if pd.isna(value):
            return None
    except (TypeError, ValueError):
        pass
    if isinstance(value, pd.Timestamp):
        as_dt = value.to_pydatetime()
        if as_dt.hour == 0 and as_dt.minute == 0 and as_dt.second == 0 and as_dt.microsecond == 0:
            return as_dt.date()
        return as_dt.replace(tzinfo=None)
    if hasattr(value, "item") and not isinstance(value, (bytes, str)):
        try:
            return value.item()
        except (ValueError, AttributeError):
            pass
    return value


def preview_stored_upload_file(path: Path) -> tuple[list[str], list[dict]]:
    suffix = path.suffix.lower()
    if suffix in {".csv", ".txt"}:
        frame = pd.read_csv(path)
    else:
        frame = pd.read_excel(path)
    columns = [str(col) for col in frame.columns.tolist()]
    records: list[dict] = []
    for raw in frame.to_dict(orient="records"):
        records.append({str(key): _cell_from_frame(val) for key, val in raw.items()})
    return columns, records


def build_stored_upload_preview(upload: UploadLog) -> dict:
    path = stored_upload_path(upload.file_hash, upload.file_name)
    errors = normalize_upload_errors(upload.errors)
    payload = {
        "file_name": upload.file_name,
        "upload_type": upload.upload_type,
        "status": upload.status,
        "has_errors": bool(errors),
        "errors": errors,
        "created_at": upload.created_at,
        "has_file": path.is_file(),
    }
    if not path.is_file():
        payload.update(spreadsheet_preview([], []))
        return payload
    columns, records = preview_stored_upload_file(path)
    payload.update(spreadsheet_preview(columns, records))
    payload["has_file"] = True
    return payload


def _load_upload_counterparties(db: Session, source_id: Optional[str]) -> list[Counterparty]:
    stmt = select(Counterparty).where(Counterparty.is_folder.is_(False))
    if source_id:
        stmt = stmt.where(Counterparty.source_id == source_id)
    return list(db.scalars(stmt).all())


def _group_counterparties_by_name(counterparties: list[Counterparty]) -> dict[str, list[Counterparty]]:
    """Merge «ИП Хан» / «ИП ХАН» into one candidate list; index under every casing seen."""
    by_fold: dict[str, list[Counterparty]] = defaultdict(list)
    for counterparty in counterparties:
        raw = normalize_counterparty_name(counterparty.name)
        if not raw:
            continue
        by_fold[raw.casefold()].append(counterparty)
    by_name: dict[str, list[Counterparty]] = {}
    for items in by_fold.values():
        names = {normalize_counterparty_name(item.name) for item in items if item.name}
        for name in names:
            by_name[name] = items
    return by_name


def _validate_records(
    db: Session,
    records: list[dict],
    *,
    start_row: int = 2,
    empty_message: str = "Файл пуст",
    source_id: Optional[str] = None,
) -> tuple:
    counterparties = _load_upload_counterparties(db, source_id)
    by_name = _group_counterparties_by_name(counterparties)
    known_cp = {name: items[0].id for name, items in by_name.items()}
    known_cp_ids = {name: [item.id for item in items] for name, items in by_name.items()}
    trees = counterparty_trees(db, [c.id for c in counterparties])
    by_group = grouped_shops(counterparties, trees)
    shops_map = {
        name: set().union(*(by_group.get(item.id, set()) for item in items))
        for name, items in by_name.items()
    }

    index = index_nomenclature_for_articles(db, articles_from_records(records))
    noms = unique_nomenclatures(index)
    known_articles = set(index.keys()) | build_known_articles(noms)
    alias_to_article: dict[str, str] = {}
    for key, nom in index.items():
        canonical = normalize_article(nom.article) or normalize_article(nom.barcode)
        if canonical:
            alias_to_article[key] = canonical

    extra = {"start_row": start_row, "empty_message": empty_message}
    if not known_cp:
        structural = validate_upload_dataframe(
            records,
            known_counterparties={
                str(list(r.values())[0]).strip(): "tmp"
                for r in records
                if r and list(r.values())
            },
            known_articles={
                str(list(r.values())[1]).strip()
                for r in records
                if r and len(list(r.values())) > 1 and list(r.values())[1]
            },
            counterparty_shops={},
            require_price=False,
            **extra,
        )
        structural.errors = [
            e
            for e in structural.errors
            if "не существует" not in e.message.lower() and "не найден" not in e.message.lower()
        ]
        result = structural
    else:
        result = validate_upload_dataframe(
            records,
            known_counterparties=known_cp,
            known_articles=known_articles,
            counterparty_shops=shops_map,
            require_price=False,
            **extra,
        )
    return result, known_cp, known_cp_ids, alias_to_article


async def preview_excel_upload(
    db: Session,
    *,
    file: UploadFile,
    source_id: Optional[str] = None,
) -> UploadPreviewResponse:
    content = await file.read()
    max_bytes = settings.max_upload_mb * 1024 * 1024
    if len(content) > max_bytes:
        raise ValueError(f"Файл больше {settings.max_upload_mb} МБ")

    df = pd.read_excel(io.BytesIO(content))
    if len(df) > settings.max_upload_rows:
        raise ValueError(f"Больше {settings.max_upload_rows} строк")

    records = df.where(pd.notnull(df), None).to_dict(orient="records")
    result, _, _, _ = _validate_records(db, records, source_id=source_id)
    errors = [UploadErrorItem(**e.as_dict()) for e in result.errors]
    valid_rows = len(result.rows)
    sample = [
        {
            "row": r.row_number,
            "counterparty": r.head_counterparty_name,
            "article": r.article,
            "shop": r.shop,
            "quantity": float(r.quantity),
            "price": float(r.price) if r.price is not None else None,
        }
        for r in result.rows[:10]
    ]
    return UploadPreviewResponse(
        status=result.status,
        total_rows=len(records),
        valid_rows=valid_rows,
        error_count=len(errors),
        errors=errors[:100],
        sample_rows=sample,
    )


def _tag_upload_errors(errors: list[UploadErrorItem], file_name: str) -> list[UploadErrorItem]:
    tagged: list[UploadErrorItem] = []
    for err in errors:
        tagged.append(
            UploadErrorItem(
                row=err.row,
                field=err.field,
                message=tag_error_message(
                    err.message,
                    file_name=file_name,
                    row=err.row,
                    counterparty=err.counterparty,
                ),
                file_name=file_name,
                counterparty=err.counterparty,
            )
        )
    return tagged


def _file_level_error(file_name: str, message: str) -> UploadErrorItem:
    return UploadErrorItem(
        row=0,
        field="file",
        message=tag_error_message(message, file_name=file_name),
        file_name=file_name,
    )


async def preview_excel_uploads(
    db: Session,
    *,
    files: list[UploadFile],
    source_id: Optional[str] = None,
) -> UploadPreviewResponse:
    if not files:
        raise ValueError("Файл не выбран")
    all_errors: list[UploadErrorItem] = []
    total_rows = 0
    valid_rows = 0
    sample: list[dict] = []
    statuses: list[str] = []
    for item in files:
        name = item.filename or "upload.xlsx"
        try:
            one = await preview_excel_upload(db, file=item, source_id=source_id)
        except ValueError as exc:
            all_errors.append(_file_level_error(name, str(exc)))
            statuses.append(UploadStatus.ERROR.value)
            continue
        total_rows += one.total_rows
        valid_rows += one.valid_rows
        all_errors.extend(_tag_upload_errors(one.errors, name))
        sample.extend(one.sample_rows)
        statuses.append(one.status)
    return UploadPreviewResponse(
        status=merge_upload_status(statuses),
        total_rows=total_rows,
        valid_rows=valid_rows,
        error_count=len(all_errors),
        errors=all_errors[:200],
        sample_rows=sample[:10],
    )


async def process_excel_upload(
    db: Session,
    *,
    user_id: Optional[UUID],
    file: UploadFile,
    upload_type: str,
    period_year: Optional[int] = None,
    period_month: Optional[int] = None,
    stock_date: Optional[date] = None,
    source_id: Optional[str] = None,
    actor: Optional[User] = None,
) -> UploadResponse:
    content = await file.read()
    max_bytes = settings.max_upload_mb * 1024 * 1024
    if len(content) > max_bytes:
        raise ValueError(f"Файл больше {settings.max_upload_mb} МБ")

    Path(settings.upload_dir).mkdir(parents=True, exist_ok=True)
    digest = _file_hash(content)
    dest = stored_upload_path(digest, file.filename or "upload.xlsx")
    dest.write_bytes(content)

    df = pd.read_excel(dest)
    if len(df) > settings.max_upload_rows:
        raise ValueError(f"Больше {settings.max_upload_rows} строк")

    records = df.where(pd.notnull(df), None).to_dict(orient="records")
    result, known_cp, known_cp_ids, alias_to_article = _validate_records(db, records, source_id=source_id)
    return _persist_validated_upload(
        db,
        user_id=user_id,
        file_name=file.filename or "upload.xlsx",
        file_hash=digest,
        upload_type=upload_type,
        period_year=period_year,
        period_month=period_month,
        stock_date=stock_date,
        source_id=source_id,
        actor=actor,
        result=result,
        known_cp=known_cp,
        known_cp_ids=known_cp_ids,
        alias_to_article=alias_to_article,
    )


def _error_only_upload(
    db: Session,
    *,
    user_id: Optional[UUID],
    file_name: str,
    upload_type: str,
    errors: list[UploadErrorItem],
    period_year: Optional[int] = None,
    period_month: Optional[int] = None,
    stock_date: Optional[date] = None,
    source_id: Optional[str] = None,
) -> UploadResponse:
    upload = UploadLog(
        user_id=user_id,
        file_name=file_name,
        file_hash=_file_hash(b""),
        upload_type=upload_type,
        status=UploadStatus.ERROR.value,
        processed_rows=0,
        errors=[e.model_dump() for e in errors],
        period_year=period_year,
        period_month=period_month,
        stock_date=stock_date,
        source_id=source_id,
    )
    db.add(upload)
    db.commit()
    db.refresh(upload)
    return UploadResponse(
        upload_id=upload.id,
        status=upload.status,
        processed_rows=0,
        errors=errors,
    )


async def process_excel_uploads(
    db: Session,
    *,
    user_id: Optional[UUID],
    files: list[UploadFile],
    upload_type: str,
    period_year: Optional[int] = None,
    period_month: Optional[int] = None,
    stock_date: Optional[date] = None,
    source_id: Optional[str] = None,
    actor: Optional[User] = None,
) -> UploadResponse:
    if not files:
        raise ValueError("Файл не выбран")
    responses: list[UploadResponse] = []
    all_errors: list[UploadErrorItem] = []
    statuses: list[str] = []
    processed = 0
    for item in files:
        name = item.filename or "upload.xlsx"
        try:
            one = await process_excel_upload(
                db,
                user_id=user_id,
                file=item,
                upload_type=upload_type,
                period_year=period_year,
                period_month=period_month,
                stock_date=stock_date,
                source_id=source_id,
                actor=actor,
            )
        except ValueError as exc:
            tagged = [_file_level_error(name, str(exc))]
            one = _error_only_upload(
                db,
                user_id=user_id,
                file_name=name,
                upload_type=upload_type,
                errors=tagged,
                period_year=period_year,
                period_month=period_month,
                stock_date=stock_date,
                source_id=source_id,
            )
            all_errors.extend(tagged)
            statuses.append(one.status)
            responses.append(one)
            continue
        tagged = _tag_upload_errors(one.errors, name)
        all_errors.extend(tagged)
        processed += one.processed_rows
        statuses.append(one.status)
        responses.append(UploadResponse(
            upload_id=one.upload_id,
            status=one.status,
            processed_rows=one.processed_rows,
            errors=tagged,
        ))
    last = responses[-1]
    return UploadResponse(
        upload_id=last.upload_id,
        status=merge_upload_status(statuses),
        processed_rows=processed,
        errors=all_errors,
    )


def process_manual_upload(
    db: Session,
    *,
    user_id: Optional[UUID],
    payload: ManualUploadRequest,
    actor: Optional[User] = None,
) -> UploadResponse:
    require_manual_period(
        payload.upload_type,
        period_year=payload.period_year,
        period_month=payload.period_month,
        stock_date=payload.stock_date,
    )
    records = records_from_manual_rows([row.model_dump() for row in payload.rows])
    if len(records) > settings.max_upload_rows:
        raise ValueError(f"Больше {settings.max_upload_rows} строк")
    result, known_cp, known_cp_ids, alias_to_article = _validate_records(
        db,
        records,
        start_row=1,
        empty_message="Нет строк для загрузки",
        source_id=payload.source_id,
    )
    digest = _file_hash(payload.model_dump_json().encode())
    return _persist_validated_upload(
        db,
        user_id=user_id,
        file_name=MANUAL_FILE_NAME,
        file_hash=digest,
        upload_type=payload.upload_type,
        period_year=payload.period_year,
        period_month=payload.period_month,
        stock_date=payload.stock_date,
        source_id=payload.source_id,
        actor=actor,
        result=result,
        known_cp=known_cp,
        known_cp_ids=known_cp_ids,
        alias_to_article=alias_to_article,
    )


def _persist_validated_upload(
    db: Session,
    *,
    user_id: Optional[UUID],
    file_name: str,
    file_hash: str,
    upload_type: str,
    period_year: Optional[int],
    period_month: Optional[int],
    stock_date: Optional[date],
    source_id: Optional[str],
    actor: Optional[User],
    result,
    known_cp: dict,
    known_cp_ids: dict,
    alias_to_article: dict[str, str],
) -> UploadResponse:
    if upload_type in {UploadType.STOCKS.value, "stocks"}:
        period_year = None
        period_month = None
    upload = UploadLog(
        user_id=user_id,
        file_name=file_name,
        file_hash=file_hash,
        upload_type=upload_type,
        status=result.status,
        processed_rows=0,
        errors=[e.as_dict() for e in result.errors],
        period_year=period_year,
        period_month=period_month,
        stock_date=stock_date,
        source_id=source_id,
    )
    db.add(upload)
    db.flush()

    processed = 0
    extra_errors: list[dict] = []
    sales_upload = upload_type in {UploadType.SALES.value, UploadType.BOTH.value, "sales", "both"}
    if result.rows and result.status in {UploadStatus.SUCCESS.value, UploadStatus.PARTIAL.value, "success", "partial"}:
        prepared: list[tuple] = []
        price_pairs: list[tuple[UUID, str]] = []
        for row in result.rows:
            candidates = list(known_cp_ids.get(row.head_counterparty_name) or [])
            if not candidates and known_cp:
                known_id = known_cp.get(row.head_counterparty_name)
                if known_id:
                    candidates = [known_id]
            if not candidates and known_cp:
                continue
            article = None
            for key in lookup_keys_for_excel(row.article):
                article = alias_to_article.get(key)
                if article:
                    break
            article = article or normalize_article(row.article) or row.article
            if not candidates:
                cp = Counterparty(
                    source_id=source_id or "manual",
                    onec_ref=f"manual-{row.head_counterparty_name}",
                    name=row.head_counterparty_name,
                    is_promo=False,
                    shops=[row.shop] if row.shop else [],
                    onec_manager_name=(actor.full_name or None)
                    if actor and actor.role == UserRole.MANAGER.value
                    else None,
                )
                db.add(cp)
                db.flush()
                known_cp[cp.name] = cp.id
                known_cp_ids[cp.name] = [cp.id]
                candidates = [cp.id]
            file_price = finite_decimal(row.price)
            has_file_price = file_price is not None and file_price > 0
            if len(candidates) > 1 or (sales_upload and not has_file_price):
                looked_up = candidates if len(candidates) > 1 else candidates[:1]
                price_pairs.extend((candidate_id, article) for candidate_id in looked_up)
            prepared.append((row, candidates, article, file_price, has_file_price))

        averages: dict[tuple[UUID, str], Optional[Decimal]] = {}
        if price_pairs:
            nom_index = index_nomenclature_for_articles(db, [article for _, article in price_pairs])
            averages = batch_avg_realization_prices(db, price_pairs, nom_index)

        for row, candidates, article, file_price, has_file_price in prepared:
            cp_id = choose_counterparty_by_prices(candidates, article, row.price, averages)
            if not cp_id:
                continue

            if actor and actor.role == UserRole.MANAGER.value:
                owned = db.get(Counterparty, cp_id)
                if owned and display_manager_name(owned) and not counterparty_belongs_to_manager(owned, actor):
                    extra_errors.append(
                        RowError(
                            row.row_number,
                            "head_counterparty",
                            f"Контрагент «{row.head_counterparty_name}» закреплён за другим менеджером",
                        ).as_dict()
                    )
                    continue

            if sales_upload:
                if period_year is None or period_month is None:
                    raise ValueError("Для продаж нужны period_year и period_month")
                price = file_price if has_file_price else marked_up_average_price(averages.get((cp_id, article)))
                if price is None:
                    extra_errors.append(
                        RowError(
                            row.row_number,
                            "price",
                            "Нет реализаций 1С для расчёта цены продажи",
                        ).as_dict()
                    )
                else:
                    db.add(
                        ClientSale(
                            upload_id=upload.id,
                            head_counterparty_id=cp_id,
                            article=article,
                            shop=row.shop,
                            quantity=row.quantity,
                            price=price,
                            period_year=period_year,
                            period_month=period_month,
                        )
                    )
                    processed += 1

            if upload_type in {UploadType.STOCKS.value, UploadType.BOTH.value, "stocks", "both"}:
                if stock_date is None:
                    raise ValueError("Для остатков нужна stock_date")
                db.add(
                    ClientStock(
                        upload_id=upload.id,
                        head_counterparty_id=cp_id,
                        article=article,
                        shop=row.shop,
                        quantity=row.quantity,
                        stock_date=stock_date,
                    )
                )
                processed += 1

            if upload_type in {UploadType.PROMO_MOTIVATION.value, "promo_motivation"}:
                db.add(
                    PromoMotivation(
                        upload_id=upload.id,
                        counterparty_id=cp_id,
                        article=article,
                        shop=row.shop,
                        quantity=row.quantity,
                        stock_date=stock_date,
                    )
                )
                processed += 1

    upload.processed_rows = processed
    if extra_errors:
        upload.errors = (upload.errors or []) + extra_errors
    upload.status = (
        UploadStatus.SUCCESS.value
        if not upload.errors
        else (UploadStatus.PARTIAL.value if processed else UploadStatus.ERROR.value)
    )
    db.commit()
    db.refresh(upload)

    return UploadResponse(
        upload_id=upload.id,
        status=upload.status,
        processed_rows=upload.processed_rows,
        errors=[UploadErrorItem(**e) for e in (upload.errors or [])],
    )


async def process_quarterly_plan_upload(
    db: Session,
    *,
    user_id: Optional[UUID],
    file: UploadFile,
    source_id: Optional[str] = None,
    actor: Optional[User] = None,
) -> UploadResponse:
    content = await file.read()
    max_bytes = settings.max_upload_mb * 1024 * 1024
    if len(content) > max_bytes:
        raise ValueError(f"Файл больше {settings.max_upload_mb} МБ")

    Path(settings.upload_dir).mkdir(parents=True, exist_ok=True)
    digest = _file_hash(content)
    dest = stored_upload_path(digest, file.filename or "quarterly_plans.xlsx")
    dest.write_bytes(content)

    df = pd.read_excel(dest)
    if len(df) > settings.max_upload_rows:
        raise ValueError(f"Больше {settings.max_upload_rows} строк")

    records = df.where(pd.notnull(df), None).to_dict(orient="records")
    counterparties = _load_upload_counterparties(db, source_id)
    known_cp = {normalize_counterparty_name(c.name): c.id for c in counterparties if c.name}
    parsed = parse_quarterly_plan_records(records, known_counterparties=known_cp)

    extra_errors: list[dict] = []
    processed = 0
    for row in parsed.rows:
        cp_id = known_cp.get(row.head_counterparty_name)
        if not cp_id:
            continue
        if actor and actor.role == UserRole.MANAGER.value:
            owned = db.get(Counterparty, cp_id)
            if owned and display_manager_name(owned) and not counterparty_belongs_to_manager(owned, actor):
                extra_errors.append(
                    RowError(
                        row.row_number,
                        "head_counterparty",
                        f"Контрагент «{row.head_counterparty_name}» закреплён за другим менеджером",
                    ).as_dict()
                )
                continue
        existing = db.scalar(
            select(QuarterlyPlan).where(
                QuarterlyPlan.year == row.year,
                QuarterlyPlan.quarter == row.quarter,
                QuarterlyPlan.counterparty_id == cp_id,
            )
        )
        if existing:
            existing.plan_value = row.plan_value
        else:
            db.add(
                QuarterlyPlan(
                    year=row.year,
                    quarter=row.quarter,
                    counterparty_id=cp_id,
                    plan_value=row.plan_value,
                    manager_id=actor.id if actor else user_id,
                )
            )
        processed += 1

    errors = [e.as_dict() for e in parsed.errors] + extra_errors
    status = (
        UploadStatus.SUCCESS.value
        if not errors
        else (UploadStatus.PARTIAL.value if processed else UploadStatus.ERROR.value)
    )
    upload = UploadLog(
        user_id=user_id,
        file_name=file.filename or "quarterly_plans.xlsx",
        file_hash=digest,
        upload_type=UploadType.QUARTERLY_PLANS.value,
        status=status,
        processed_rows=processed,
        errors=errors,
        source_id=source_id,
    )
    db.add(upload)
    db.commit()
    db.refresh(upload)
    return UploadResponse(
        upload_id=upload.id,
        status=upload.status,
        processed_rows=upload.processed_rows,
        errors=[UploadErrorItem(**e) for e in (upload.errors or [])],
    )


async def process_quarterly_plan_uploads(
    db: Session,
    *,
    user_id: Optional[UUID],
    files: list[UploadFile],
    source_id: Optional[str] = None,
    actor: Optional[User] = None,
) -> UploadResponse:
    if not files:
        raise ValueError("Файл не выбран")
    responses: list[UploadResponse] = []
    all_errors: list[UploadErrorItem] = []
    statuses: list[str] = []
    processed = 0
    for item in files:
        name = item.filename or "quarterly_plans.xlsx"
        try:
            one = await process_quarterly_plan_upload(
                db, user_id=user_id, file=item, source_id=source_id, actor=actor
            )
        except ValueError as exc:
            tagged = [_file_level_error(name, str(exc))]
            one = _error_only_upload(
                db,
                user_id=user_id,
                file_name=name,
                upload_type=UploadType.QUARTERLY_PLANS.value,
                errors=tagged,
                source_id=source_id,
            )
            all_errors.extend(tagged)
            statuses.append(one.status)
            responses.append(one)
            continue
        tagged = _tag_upload_errors(one.errors, name)
        all_errors.extend(tagged)
        processed += one.processed_rows
        statuses.append(one.status)
        responses.append(one)
    last = responses[-1]
    return UploadResponse(
        upload_id=last.upload_id,
        status=merge_upload_status(statuses),
        processed_rows=processed,
        errors=all_errors,
    )
