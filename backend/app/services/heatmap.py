from __future__ import annotations

from collections import defaultdict
from datetime import date
from decimal import Decimal
from typing import Any, Optional
from uuid import UUID

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.domain.articles import article_lookup_keys, index_nomenclature, lookup_nomenclature
from app.domain.dwell import months_without_sales
from app.domain.turnover import turnover_percent
from app.models import ClientSale, ClientStock, Counterparty, Nomenclature


def heatmap_counterparty_payload(cp: Any) -> dict:
    """Stable row identity for the dwell heatmap (names can repeat across 1C bases)."""
    cp_id = getattr(cp, "id", None)
    return {
        "id": str(cp_id) if cp_id is not None else "",
        "name": str(getattr(cp, "name", "") or ""),
        "source_id": str(getattr(cp, "source_id", "") or ""),
    }


def heatmap_article_label(article: str, name: str | None = None) -> str:
    """Human header: nomenclature name, else article without leading zeros."""
    title = (name or "").strip()
    if title:
        return title
    art = (article or "").strip()
    if art.isdigit():
        return str(int(art))
    return art


def _article_names(db: Session, articles: list[str]) -> dict[str, str]:
    if not articles:
        return {}
    keys: set[str] = set()
    for article in articles:
        keys |= article_lookup_keys(article)
    if not keys:
        return {a: heatmap_article_label(a) for a in articles}
    noms = []
    lookup_keys = sorted(keys)
    for start in range(0, len(lookup_keys), 400):
        batch = lookup_keys[start:start + 400]
        noms.extend(db.scalars(select(Nomenclature).where(or_(
            func.trim(Nomenclature.article).in_(batch),
            func.trim(Nomenclature.barcode).in_(batch),
        ))).all())
    index = index_nomenclature(noms)
    names: dict[str, str] = {}
    for article in articles:
        nom = lookup_nomenclature(index, article)
        names[article] = heatmap_article_label(article, nom.name if nom else None)
    return names


def build_dwell_heatmap(
    db: Session,
    *,
    as_of: Optional[date] = None,
    manager_id: Optional[UUID] = None,
    allowed_ids: Optional[set[UUID]] = None,
    max_counterparties: int | None = 15,
    max_articles: int | None = 12,
) -> dict:
    """Client × SKU dwell heatmap from uploaded stocks and sales periods."""
    as_of = as_of or date.today()
    cps_q = select(Counterparty).where(Counterparty.is_promo.is_(True), Counterparty.is_folder.is_(False))
    if allowed_ids is not None:
        if not allowed_ids:
            return {
                "as_of": as_of.isoformat(), "counterparties": [], "articles": [], "article_names": {}, "cells": [],
                "total_counterparties": 0, "total_articles": 0,
            }
        cps_q = cps_q.where(Counterparty.id.in_(allowed_ids))
    elif manager_id:
        cps_q = cps_q.where(Counterparty.manager_id == manager_id)
    counterparties = db.scalars(cps_q.order_by(Counterparty.name, Counterparty.id)).all()
    client_ids = cps_q.with_only_columns(Counterparty.id)
    stock_article = func.trim(ClientStock.article)
    stock_rows = db.execute(
        select(ClientStock.head_counterparty_id, stock_article, func.sum(ClientStock.quantity), func.min(ClientStock.stock_date))
        .where(ClientStock.head_counterparty_id.in_(client_ids), stock_article != "")
        .group_by(ClientStock.head_counterparty_id, stock_article)
        .having(func.sum(ClientStock.quantity) > 0)
    )
    stocks = defaultdict(list)
    for client_id, article, qty, first_date in stock_rows:
        stocks[client_id].append((article, qty, first_date))

    sale_article = func.trim(ClientSale.article)
    sale_period = ClientSale.period_year * 12 + ClientSale.period_month - 1
    sale_rows = db.execute(
        select(ClientSale.head_counterparty_id, sale_article, func.sum(ClientSale.quantity), func.max(sale_period))
        .where(ClientSale.head_counterparty_id.in_(client_ids), sale_article != "")
        .group_by(ClientSale.head_counterparty_id, sale_article)
    )
    sales = {(client_id, article): (qty, period) for client_id, article, qty, period in sale_rows}

    scored: list[tuple[Decimal, Counterparty, list[dict]]] = []
    for cp in counterparties:
        cells: list[dict] = []
        total_stock = Decimal(0)
        for article, qty, first_date in stocks.get(cp.id, []):
            total_stock += qty
            sold, period = sales.get((cp.id, article), (Decimal(0), None))
            dwell = months_without_sales(
                last_sale_year=period // 12 if period is not None else None,
                last_sale_month=period % 12 + 1 if period is not None else None,
                as_of=as_of,
                first_stock=first_date,
            )
            cells.append(
                {
                    "counterparty_id": str(cp.id),
                    "counterparty": cp.name,
                    "article": article,
                    "months_without_sales": dwell,
                    "stock_qty": float(qty),
                    "sales_qty": float(sold),
                    "turnover_percent": float(turnover_percent(sold, qty, qty)),
                }
            )
        if cells:
            scored.append((total_stock, cp, cells))

    scored.sort(key=lambda x: x[0], reverse=True)
    top = scored[:max_counterparties]
    article_stock: dict[str, Decimal] = {}
    for _, _, cells in top:
        for cell in cells:
            art = cell["article"]
            article_stock[art] = article_stock.get(art, Decimal(0)) + Decimal(str(cell["stock_qty"]))
    top_articles = [
        a for a, _ in sorted(article_stock.items(), key=lambda kv: (-kv[1], kv[0]))[:max_articles]
    ]
    article_set = set(top_articles)

    out_cells: list[dict] = []
    names: list[dict] = []
    for _, cp, cells in top:
        names.append(heatmap_counterparty_payload(cp))
        for cell in cells:
            if cell["article"] in article_set:
                out_cells.append(cell)

    return {
        "as_of": as_of.isoformat(),
        "counterparties": names,
        "articles": top_articles,
        "article_names": _article_names(db, top_articles),
        "cells": out_cells,
        "total_counterparties": len(scored),
        "total_articles": len({cell["article"] for _, _, cells in scored for cell in cells}),
    }


def dwell_detail_rows(report: dict) -> list[dict]:
    counterparties = {row["id"]: row for row in report["counterparties"]}
    cells = sorted(report["cells"], key=lambda row: (
        -row["months_without_sales"], -row["stock_qty"], row["counterparty"].casefold(),
        row["article"], row["counterparty_id"],
    ))
    return [
        {
            **cell,
            "source_id": counterparties[cell["counterparty_id"]]["source_id"],
            "article_name": report["article_names"].get(cell["article"], ""),
        }
        for cell in cells
    ]
