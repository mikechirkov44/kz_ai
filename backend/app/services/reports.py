from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Iterable, Optional
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import case, func, or_, select
from sqlalchemy.orm import Session

from app.config import settings
from app.constants import DEFAULT_PRICE_MARKUP, PROMO_MOTIVATION_GRADE, is_wedding_ring_item
from app.domain.ai_rules import is_exit_lts
from app.domain.articles import (
    article_lookup_keys,
    find_nomenclature_by_article,
    index_nomenclature_for_articles,
    list_nomenclatures_for_articles,
    lookup_nomenclature,
    normalize_counterparty_name,
    prefer_nomenclature_for_source,
)
from app.domain.managers import counterparty_belongs_to_manager, display_manager_name
from app.domain.motivation import (
    ClientMotivationTotal,
    add_client_sale,
    calculate_line_bonus,
    finite_decimal,
    grade_sort_key,
    line_cost_metrics,
    normalize_work_type,
    sorted_client_totals,
    work_type_label,
)
from app.domain.quarterly import build_weekly_plan_fact, fact_amounts_by_week, quarter_weeks
from app.domain.turnover import dynamics_trend, next_quarter_plan, shift_quarter, turnover_percent
from app.domain.turnover_matrix import period_on_or_after_stock
from app.domain.fact_shipments import (
    IlliquidCheckInput,
    include_in_fact,
    quarter_bounds,
)
from app.services.counterparty_utils import counterparty_group_id, counterparty_tree_ids, counterparty_trees, map_shops_to_promo_heads
from app.models import (
    ClientOrder,
    ClientMotivationRule,
    ClientMotivationRate,
    ClientSale,
    ClientStock,
    Counterparty,
    Nomenclature,
    ProductionReceipt,
    QuarterlyPlan,
    Realization,
    ReturnDoc,
    User,
)
from app.schemas import (
    FactShipmentResult,
    MotivationClientReport,
    MotivationClientRow,
    MotivationGroup,
    MotivationItem,
    MotivationReport,
    QuarterlyClientRow,
    QuarterlyPlansReport,
    QuarterlySlice,
    QuarterlyWeeklyReport,
    QuarterlyWeeklyRow,
    TurnoverReport,
    TurnoverRow,
)


def avg_realization_price(db: Session, counterparty_id: UUID, article: str) -> Optional[Decimal]:
    nom_index = index_nomenclature_for_articles(db, [article])
    return batch_avg_realization_prices(db, [(counterparty_id, article)], nom_index).get(
        (counterparty_id, article)
    )


def rollup_avg_realization_prices(
    pairs: Iterable[tuple[UUID, str]],
    *,
    trees: dict[UUID, set[UUID]],
    pair_nom: dict[tuple[UUID, str], Optional[UUID]],
    sums: dict[tuple[UUID, UUID], tuple[object, object]],
) -> dict[tuple[UUID, str], Optional[Decimal]]:
    """Roll shop-level realization sums up to promo heads."""
    result: dict[tuple[UUID, str], Optional[Decimal]] = {}
    for head_id, article in pairs:
        nom_id = pair_nom.get((head_id, article))
        if not nom_id:
            result[(head_id, article)] = None
            continue
        amount = Decimal(0)
        qty = Decimal(0)
        for shop_id in trees.get(head_id, {head_id}):
            pair = sums.get((shop_id, nom_id))
            if not pair:
                continue
            try:
                amount += Decimal(str(pair[0] or 0))
                qty += Decimal(str(pair[1] or 0))
            except (InvalidOperation, TypeError, ValueError):
                continue
        result[(head_id, article)] = weighted_unit_price(amount, qty)
    return result


def _noms_by_article_key(noms: list[Nomenclature]) -> dict[str, list[Nomenclature]]:
    grouped: dict[str, list[Nomenclature]] = defaultdict(list)
    seen: dict[str, set[UUID]] = defaultdict(set)
    for nom in noms:
        nom_id = getattr(nom, "id", None)
        for raw in (getattr(nom, "article", None), getattr(nom, "barcode", None)):
            for key in article_lookup_keys(raw):
                if nom_id is not None and nom_id in seen[key]:
                    continue
                if nom_id is not None:
                    seen[key].add(nom_id)
                grouped[key].append(nom)
    return grouped


def batch_avg_realization_prices(
    db: Session,
    pairs: Iterable[tuple[UUID, str]],
    nom_index: dict[str, Nomenclature],
) -> dict[tuple[UUID, str], Optional[Decimal]]:
    unique_pairs = list(dict.fromkeys(pairs))
    if not unique_pairs:
        return {}
    heads = list(dict.fromkeys(head_id for head_id, _ in unique_pairs))
    articles = list(dict.fromkeys(article for _, article in unique_pairs))
    trees = counterparty_trees(db, heads)
    head_sources = {
        row.id: row.source_id
        for row in db.scalars(select(Counterparty).where(Counterparty.id.in_(heads))).all()
    }
    # Keep both base twins — collapsed nom_index alone picks an arbitrary base.
    all_noms = list_nomenclatures_for_articles(db, articles) or list(
        {getattr(n, "id", id(n)): n for n in nom_index.values()}.values()
    )
    by_key = _noms_by_article_key(all_noms)
    pair_nom: dict[tuple[UUID, str], Optional[UUID]] = {}
    nom_ids: set[UUID] = set()
    for head_id, article in unique_pairs:
        candidates: list[Nomenclature] = []
        seen: set[UUID] = set()
        for key in article_lookup_keys(article):
            for nom in by_key.get(key, []):
                nom_id = getattr(nom, "id", None)
                if nom_id is None or nom_id in seen:
                    continue
                seen.add(nom_id)
                candidates.append(nom)
        chosen = prefer_nomenclature_for_source(candidates, source_id=head_sources.get(head_id))
        nom_id = getattr(chosen, "id", None) if chosen else None
        pair_nom[(head_id, article)] = nom_id
        if nom_id:
            nom_ids.add(nom_id)
    shop_ids = {shop_id for tree in trees.values() for shop_id in tree}
    sums: dict[tuple[UUID, UUID], tuple[object, object]] = {}
    if shop_ids and nom_ids:
        line_amount = case(
            (Realization.amount > 0, Realization.amount),
            else_=Realization.price * Realization.quantity,
        )
        for cp_id, nom_id, amount, qty in db.execute(
            select(
                Realization.counterparty_id,
                Realization.nomenclature_id,
                func.coalesce(func.sum(line_amount), 0),
                func.coalesce(func.sum(Realization.quantity), 0),
            )
            .where(
                Realization.counterparty_id.in_(shop_ids),
                Realization.nomenclature_id.in_(nom_ids),
                # Ignore-turnover is for the turnover matrix only — sale price uses all shipments.
                Realization.quantity > 0,
                or_(Realization.amount > 0, Realization.price > 0),
            )
            .group_by(Realization.counterparty_id, Realization.nomenclature_id)
        ):
            sums[(cp_id, nom_id)] = (amount, qty)
    return rollup_avg_realization_prices(
        unique_pairs, trees=trees, pair_nom=pair_nom, sums=sums
    )


def weighted_unit_price(total_amount: object, total_qty: object) -> Optional[Decimal]:
    """Средняя цена отгрузки = сумма в тенге / количество (ТЗ: уже со скидками)."""
    try:
        amount = Decimal(str(total_amount))
        qty = Decimal(str(total_qty))
    except (InvalidOperation, TypeError, ValueError):
        return None
    if not amount.is_finite() or not qty.is_finite() or qty <= 0 or amount <= 0:
        return None
    return amount / qty


def pick_counterparty_for_article(
    db: Session,
    candidate_ids: list[UUID],
    *,
    article: str,
    price: Optional[Decimal] = None,
) -> Optional[UUID]:
    """Prefer the twin (other base / casing) that has 1C shipments for this article."""
    if not candidate_ids:
        return None
    if len(candidate_ids) == 1:
        return candidate_ids[0]
    for candidate_id in candidate_ids:
        if avg_realization_price(db, candidate_id, article) is not None:
            return candidate_id
    usable = finite_decimal(price)
    if usable is not None and usable > 0:
        return candidate_ids[0]
    return candidate_ids[0]


def marked_up_average_price(average: Optional[Decimal]) -> Optional[Decimal]:
    if average is None:
        return None
    return (average * Decimal(str(DEFAULT_PRICE_MARKUP))).quantize(Decimal("0.01"))


def choose_counterparty_by_prices(
    candidate_ids: list[UUID],
    article: str,
    price: Optional[Decimal],
    averages: dict[tuple[UUID, str], Optional[Decimal]],
) -> Optional[UUID]:
    """Same choice as pick_counterparty_for_article, using prices already loaded for the file."""
    if not candidate_ids:
        return None
    if len(candidate_ids) == 1:
        return candidate_ids[0]
    for candidate_id in candidate_ids:
        if averages.get((candidate_id, article)) is not None:
            return candidate_id
    usable = finite_decimal(price)
    if usable is not None and usable > 0:
        return candidate_ids[0]
    return candidate_ids[0]


def resolve_sale_price(db: Session, counterparty_id: UUID, article: str, price: Optional[Decimal]) -> Optional[Decimal]:
    usable = finite_decimal(price)
    if usable is not None and usable > 0:
        return usable
    return marked_up_average_price(avg_realization_price(db, counterparty_id, article))


def fill_missing_client_sale_prices(db: Session) -> int:
    """Rewrite NaN/empty client sale prices from 1C average × markup."""
    updated = 0
    sales = db.scalars(select(ClientSale)).all()
    for sale in sales:
        current = finite_decimal(sale.price)
        if current is not None and current > 0:
            continue
        if not sale.head_counterparty_id:
            continue
        resolved = resolve_sale_price(db, sale.head_counterparty_id, sale.article, None)
        if resolved is None:
            continue
        sale.price = resolved
        updated += 1
    if updated:
        db.commit()
    return updated


def resolve_motivation_ids(
    counterparty_id: Optional[UUID] = None,
    counterparty_ids: Optional[list[UUID]] = None,
) -> list[UUID]:
    ids: list[UUID] = []
    for item in counterparty_ids or []:
        if item and item not in ids:
            ids.append(item)
    if counterparty_id and counterparty_id not in ids:
        ids.insert(0, counterparty_id)
    return ids


def _motivation_counterparties(
    db: Session,
    *,
    counterparty_id: Optional[UUID],
    source_id: Optional[str],
    allowed_ids: Optional[set[UUID]],
    counterparty_ids: Optional[list[UUID]] = None,
) -> list[Counterparty]:
    selected = resolve_motivation_ids(counterparty_id, counterparty_ids)
    if selected:
        found: list[Counterparty] = []
        for cid in selected:
            cp = db.get(Counterparty, cid)
            if not cp or cp.is_folder or not cp.participates_in_motivation:
                raise ValueError("Counterparty not found")
            if allowed_ids is not None and cid not in allowed_ids:
                raise ValueError("Counterparty not found")
            found.append(cp)
        return found
    stmt = select(Counterparty).where(Counterparty.is_folder.is_(False), Counterparty.participates_in_motivation)
    if source_id:
        stmt = stmt.where(Counterparty.source_id == source_id)
    if allowed_ids is not None:
        if not allowed_ids:
            return []
        stmt = stmt.where(Counterparty.id.in_(allowed_ids))
    return list(db.scalars(stmt.order_by(Counterparty.name)).all())


def _diff_percent(cost: Decimal, calculated: Decimal) -> Optional[Decimal]:
    if calculated == 0:
        return None
    return ((cost - calculated) / calculated * Decimal(100)).quantize(Decimal("0.01"))


def _group_motivation_items(items: list[MotivationItem]) -> list[MotivationGroup]:
    buckets: dict[str, list[MotivationItem]] = defaultdict(list)
    bonus_by_grade: dict[str, Decimal] = {}
    for item in items:
        buckets[item.grade].append(item)
        bonus_by_grade[item.grade] = item.bonus_per_unit
    groups: list[MotivationGroup] = []
    for grade in sorted(buckets.keys(), key=grade_sort_key):
        rows = sorted(buckets[grade], key=lambda r: ((r.name or "").lower(), r.article, float(r.price)))
        qty = sum((r.quantity for r in rows), Decimal(0))
        bonus = sum((r.total_bonus for r in rows), Decimal(0))
        cost = sum((r.cost_amount for r in rows), Decimal(0))
        calc = sum((r.calculated_amount or Decimal(0) for r in rows), Decimal(0))
        has_calc = any(r.calculated_amount is not None for r in rows)
        groups.append(
            MotivationGroup(
                grade=grade,
                bonus_per_unit=bonus_by_grade.get(grade, Decimal(0)),
                items=rows,
                quantity=qty,
                total_bonus=bonus,
                total_cost=cost,
                total_calculated_cost=calc if has_calc else Decimal(0),
                difference_percent=_diff_percent(cost, calc) if has_calc and calc else None,
            )
        )
    return groups


def _client_motivation_report(cp: Counterparty, items: list[MotivationItem]) -> MotivationClientReport:
    cp_items = [item for item in items if item.counterparty_id == cp.id]
    groups = _group_motivation_items(cp_items)
    bonus = sum((item.total_bonus for item in cp_items), Decimal(0))
    cost = sum((item.cost_amount for item in cp_items), Decimal(0))
    calc = sum((item.calculated_amount or Decimal(0) for item in cp_items), Decimal(0))
    has_calc = any(item.calculated_amount is not None for item in cp_items)
    return MotivationClientReport(
        counterparty=cp.name,
        counterparty_id=cp.id,
        items=cp_items,
        groups=groups,
        total_bonus=bonus,
        total_cost=cost,
        total_calculated_cost=calc if has_calc else Decimal(0),
        difference_percent=_diff_percent(cost, calc) if has_calc and calc else None,
    )


def _price_ids_by_name(db: Session, counterparties: list[Counterparty]) -> dict[str, list[UUID]]:
    """Same client in another 1C base still supplies the shipment price."""
    keys = {normalize_counterparty_name(cp.name) for cp in counterparties if cp.name}
    ids_by_name: dict[str, list[UUID]] = defaultdict(list)
    if not keys:
        return ids_by_name
    rows = db.scalars(select(Counterparty).where(Counterparty.is_folder.is_(False))).all()
    for row in rows:
        key = normalize_counterparty_name(row.name)
        if key in keys and row.id not in ids_by_name[key]:
            ids_by_name[key].append(row.id)
    return ids_by_name


def build_motivation_report(
    db: Session,
    *,
    year: int,
    month: int,
    counterparty_id: Optional[UUID] = None,
    counterparty_ids: Optional[list[UUID]] = None,
    source_id: Optional[str] = None,
    allowed_ids: Optional[set[UUID]] = None,
    include_detail: Optional[bool] = None,
) -> MotivationReport:
    selected = resolve_motivation_ids(counterparty_id, counterparty_ids)
    counterparties = _motivation_counterparties(
        db,
        counterparty_id=counterparty_id,
        counterparty_ids=counterparty_ids,
        source_id=source_id,
        allowed_ids=allowed_ids,
    )
    period = f"{year:04d}-{month:02d}"
    detail = bool(selected) if include_detail is None else include_detail
    if not counterparties:
        return MotivationReport(
            counterparty="Все",
            counterparty_id=None,
            period=period,
            items=[],
            clients=[],
            groups=[],
            client_reports=[],
            total_bonus=Decimal(0),
        )
    title = counterparties[0].name if len(selected) == 1 else (
        f"{len(selected)} контрагентов" if len(selected) > 1 else "Все"
    )
    title_id = counterparties[0].id if len(selected) == 1 else None

    cp_by_id = {cp.id: cp for cp in counterparties}
    sales = db.scalars(
        select(ClientSale).where(
            ClientSale.head_counterparty_id.in_(cp_by_id.keys()),
            ClientSale.period_year == year,
            ClientSale.period_month == month,
        )
    ).all()
    rules = {
        row.counterparty_id: row
        for row in db.scalars(
            select(ClientMotivationRule).where(ClientMotivationRule.counterparty_id.in_(cp_by_id))
        )
    }
    for rate in db.scalars(
        select(ClientMotivationRate).where(
            ClientMotivationRate.counterparty_id.in_(cp_by_id),
            ClientMotivationRate.effective_month <= date(year, month, 1),
        ).order_by(ClientMotivationRate.effective_month)
    ):
        if rate.category is None:
            rules.pop(rate.counterparty_id, None)
        else:
            rules[rate.counterparty_id] = rate

    articles = [sale.article for sale in sales]
    nom_index = index_nomenclature_for_articles(db, articles)
    nom_by_source = {
        source: index_nomenclature_for_articles(db, articles, source_id=source)
        for source in {cp.source_id for cp in counterparties}
    }
    ids_by_name = _price_ids_by_name(db, counterparties)
    price_pairs: list[tuple[UUID, str]] = []
    for sale in sales:
        owner = cp_by_id.get(sale.head_counterparty_id)
        if not owner:
            continue
        for candidate_id in ids_by_name[normalize_counterparty_name(owner.name)]:
            price_pairs.append((candidate_id, sale.article))
    avg_cache = batch_avg_realization_prices(db, price_pairs, nom_index)
    items: list[MotivationItem] = []
    totals: dict[UUID, ClientMotivationTotal] = {}
    grand = Decimal(0)
    grand_cost = Decimal(0)
    grand_calc = Decimal(0)
    has_calc = False
    for sale in sales:
        cp = cp_by_id.get(sale.head_counterparty_id)
        if not cp:
            continue
        nom = lookup_nomenclature(nom_by_source[cp.source_id], sale.article)
        rule = rules.get(cp.id)
        is_promo = bool(rule and (rule.category == "all" or (nom and is_exit_lts(nom.lts))))
        qty = finite_decimal(sale.quantity) or Decimal(0)
        if rule and is_promo:
            bonus, grade, line_total = rule.bonus, PROMO_MOTIVATION_GRADE, rule.bonus * qty
        else:
            bonus, grade, line_total = calculate_line_bonus(price=sale.price, quantity=qty)
        grand += line_total
        nom = nom or lookup_nomenclature(nom_index, sale.article)
        avg_realization = None
        for candidate_id in ids_by_name[normalize_counterparty_name(cp.name)]:
            avg_realization = avg_cache.get((candidate_id, sale.article))
            if avg_realization is not None:
                break
        cost_amount, calc_unit, calc_amount, diff = line_cost_metrics(
            price=sale.price,
            quantity=qty,
            avg_realization=avg_realization,
        )
        grand_cost += cost_amount
        if calc_amount is not None:
            grand_calc += calc_amount
            has_calc = True
        if detail:
            items.append(
                MotivationItem(
                    article=sale.article,
                    price=finite_decimal(sale.price) or Decimal(0),
                    quantity=qty,
                    grade=grade,
                    bonus_per_unit=bonus,
                    total_bonus=line_total,
                    is_promo_motivation=is_promo,
                    name=nom.name if nom else None,
                    lts=nom.lts if nom else None,
                    lts_date=nom.lts_date.isoformat() if nom and nom.lts_date else None,
                    counterparty=cp.name,
                    counterparty_id=cp.id,
                    cost_amount=cost_amount,
                    calculated_unit=calc_unit,
                    calculated_amount=calc_amount,
                    difference_percent=diff,
                )
            )
        add_client_sale(
            totals,
            counterparty_id=cp.id,
            counterparty=cp.name,
            quantity=qty,
            total_bonus=line_total,
            cost_amount=cost_amount,
            calculated_amount=calc_amount or Decimal(0),
        )

    if detail:
        items.sort(key=lambda r: (*grade_sort_key(r.grade), (r.name or "").lower(), r.article, float(r.price)))
        client_reports = [
            _client_motivation_report(cp, items)
            for cp in counterparties
            if any(item.counterparty_id == cp.id for item in items)
        ]
        if len(selected) == 1 and client_reports:
            groups = client_reports[0].groups
        elif selected:
            groups = []
        else:
            groups = _group_motivation_items(items)
    else:
        client_reports = []
        groups = []
    clients = [
        MotivationClientRow(
            counterparty_id=row.counterparty_id,
            counterparty=row.counterparty,
            quantity=row.quantity,
            lines=row.lines,
            total_bonus=row.total_bonus,
            total_cost=row.total_cost,
            total_calculated_cost=row.total_calculated_cost,
            difference_percent=_diff_percent(row.total_cost, row.total_calculated_cost)
            if row.total_calculated_cost
            else None,
        )
        for row in sorted_client_totals(totals)
    ]
    return MotivationReport(
        counterparty=title,
        counterparty_id=title_id,
        period=period,
        items=items,
        clients=[] if selected else clients,
        groups=groups,
        client_reports=client_reports,
        total_bonus=grand,
        total_cost=grand_cost,
        total_calculated_cost=grand_calc if has_calc else Decimal(0),
        difference_percent=_diff_percent(grand_cost, grand_calc) if has_calc and grand_calc else None,
    )


def build_turnover_report(
    db: Session,
    *,
    view: str,
    year: int,
    month: int,
    counterparty_id: Optional[UUID] = None,
    manager_id: Optional[UUID] = None,
    allowed_ids: Optional[set[UUID]] = None,
) -> TurnoverReport:
    # Simplified MVP: aggregate client_sales + client_stocks for promo counterparties
    cps_q = select(Counterparty).where(Counterparty.is_promo.is_(True), Counterparty.is_folder.is_(False))
    if counterparty_id:
        cps_q = cps_q.where(Counterparty.id == counterparty_id)
    if allowed_ids is not None:
        if not allowed_ids:
            return TurnoverReport(period=f"{year:04d}-{month:02d}", view=view, data=[])
        cps_q = cps_q.where(Counterparty.id.in_(allowed_ids))
    elif manager_id:
        cps_q = cps_q.where(Counterparty.manager_id == manager_id)
    counterparties = db.scalars(cps_q).all()

    # stocks: begin = last day prev month snapshot or earliest in month; end = stock_date in month
    from calendar import monthrange

    last_day = monthrange(year, month)[1]
    start = __import__("datetime").date(year, month, 1)
    end = __import__("datetime").date(year, month, last_day)

    data: list[TurnoverRow] = []

    if view == "counterparty":
        for cp in counterparties:
            sales_qty = db.scalar(
                select(func.coalesce(func.sum(ClientSale.quantity), 0)).where(
                    ClientSale.head_counterparty_id == cp.id,
                    ClientSale.period_year == year,
                    ClientSale.period_month == month,
                )
            ) or 0
            stock_end = db.scalar(
                select(func.coalesce(func.sum(ClientStock.quantity), 0)).where(
                    ClientStock.head_counterparty_id == cp.id,
                    ClientStock.stock_date == end,
                )
            ) or 0
            stock_begin = db.scalar(
                select(func.coalesce(func.sum(ClientStock.quantity), 0)).where(
                    ClientStock.head_counterparty_id == cp.id,
                    ClientStock.stock_date < start,
                )
            )
            if stock_begin is None:
                stock_begin = stock_end
            sales_d = Decimal(sales_qty)
            begin_d = Decimal(stock_begin or 0)
            end_d = Decimal(stock_end or 0)
            avg = (begin_d + end_d) / Decimal(2)
            turn = turnover_percent(sales_d, begin_d, end_d)
            proposal = next_quarter_plan(sales_d, normalize_work_type(cp.work_type), cp.work_type_percent)
            data.append(
                TurnoverRow(
                    counterparty=cp.name,
                    work_type=normalize_work_type(cp.work_type),
                    work_type_percent=cp.work_type_percent,
                    sales=sales_d,
                    stock_begin=begin_d,
                    stock_end=end_d,
                    stock_avg=avg,
                    turnover_percent=turn.quantize(Decimal("0.01")),
                    proposal=proposal.quantize(Decimal("0.01")),
                )
            )
    else:
        # main / lts / wear_type / metal_color — dimension from nomenclature joined via article
        dim_attr = {
            "main": None,
            "lts": "lts",
            "wear_type": "wear_type",
            "metal_color": "metal_color",
        }.get(view, None)

        for cp in counterparties:
            sales = db.scalars(
                select(ClientSale).where(
                    ClientSale.head_counterparty_id == cp.id,
                    ClientSale.period_year == year,
                    ClientSale.period_month == month,
                )
            ).all()
            stocks_end = db.scalars(
                select(ClientStock).where(ClientStock.head_counterparty_id == cp.id, ClientStock.stock_date == end)
            ).all()
            stocks_begin_rows = db.scalars(
                select(ClientStock).where(ClientStock.head_counterparty_id == cp.id, ClientStock.stock_date < start)
            ).all()

            def nom_dim(article: str) -> str:
                if not dim_attr:
                    return ""
                nom = find_nomenclature_by_article(db, article)
                return getattr(nom, dim_attr, None) or "—" if nom else "—"

            buckets: dict[str, dict[str, Decimal]] = {}

            def bucket(key: str) -> dict[str, Decimal]:
                if key not in buckets:
                    buckets[key] = {
                        "sales": Decimal(0),
                        "begin": Decimal(0),
                        "end": Decimal(0),
                    }
                return buckets[key]

            # total row
            total_key = "__total__"
            for s in sales:
                key = nom_dim(s.article) if dim_attr else total_key
                bucket(key)["sales"] += Decimal(s.quantity)
                bucket(total_key)["sales"] += Decimal(s.quantity)
            for st in stocks_end:
                key = nom_dim(st.article) if dim_attr else total_key
                bucket(key)["end"] += Decimal(st.quantity)
                bucket(total_key)["end"] += Decimal(st.quantity)
            for st in stocks_begin_rows:
                key = nom_dim(st.article) if dim_attr else total_key
                bucket(key)["begin"] += Decimal(st.quantity)
                bucket(total_key)["begin"] += Decimal(st.quantity)

            # ensure begin fallback
            for b in buckets.values():
                if b["begin"] == 0 and b["end"] != 0:
                    b["begin"] = b["end"]

            # counterparty total first
            tot = buckets.get(total_key, {"sales": Decimal(0), "begin": Decimal(0), "end": Decimal(0)})
            avg = (tot["begin"] + tot["end"]) / Decimal(2)
            turn = turnover_percent(tot["sales"], tot["begin"], tot["end"])
            data.append(
                TurnoverRow(
                    counterparty=cp.name,
                    dimension=None,
                    work_type=normalize_work_type(cp.work_type) if view == "main" else None,
                    work_type_percent=cp.work_type_percent if view == "main" else None,
                    sales=tot["sales"],
                    stock_begin=tot["begin"],
                    stock_end=tot["end"],
                    stock_avg=avg,
                    turnover_percent=turn.quantize(Decimal("0.01")),
                    proposal=next_quarter_plan(tot["sales"], normalize_work_type(cp.work_type), cp.work_type_percent)
                    if view == "main"
                    else None,
                )
            )
            if dim_attr:
                for dim, vals in buckets.items():
                    if dim == total_key:
                        continue
                    avg = (vals["begin"] + vals["end"]) / Decimal(2)
                    turn = turnover_percent(vals["sales"], vals["begin"], vals["end"])
                    data.append(
                        TurnoverRow(
                            counterparty=None,
                            dimension=dim,
                            sales=vals["sales"],
                            stock_begin=vals["begin"],
                            stock_end=vals["end"],
                            stock_avg=avg,
                            turnover_percent=turn.quantize(Decimal("0.01")),
                        )
                    )

    return TurnoverReport(period=f"{year:04d}-{month:02d}", view=view, data=data)


@dataclass
class _FactLinks:
    noms: dict[UUID, Nomenclature]
    receipts: dict[tuple[str, str], ProductionReceipt]
    orders: dict[tuple[str, str], ClientOrder]
    cps_by_id: dict[UUID, Counterparty]
    cps_by_ref: dict[tuple[str, str], Counterparty]


def _load_fact_links(
    db: Session,
    realizations: list[Realization],
    returns: list[ReturnDoc] | None = None,
) -> _FactLinks:
    nom_ids = {row.nomenclature_id for row in realizations if row.nomenclature_id}
    if returns:
        nom_ids.update(row.nomenclature_id for row in returns if row.nomenclature_id)
    noms = (
        {n.id: n for n in db.scalars(select(Nomenclature).where(Nomenclature.id.in_(nom_ids))).all()}
        if nom_ids
        else {}
    )

    series = {row.series for row in realizations if row.series}
    receipts: dict[tuple[str, str], ProductionReceipt] = {}
    if series:
        for rec in db.scalars(select(ProductionReceipt).where(ProductionReceipt.series.in_(series))).all():
            if rec.series:
                receipts.setdefault((rec.source_id, rec.series), rec)

    orders: dict[tuple[str, str], ClientOrder] = {}
    order_refs = {rec.client_order_onec_ref for rec in receipts.values() if rec.client_order_onec_ref}
    if order_refs:
        for order in db.scalars(select(ClientOrder).where(ClientOrder.onec_ref.in_(order_refs))).all():
            orders[(order.source_id, order.onec_ref)] = order

    cp_ids = {row.counterparty_id for row in realizations if row.counterparty_id}
    for order in orders.values():
        if order.counterparty_id:
            cp_ids.add(order.counterparty_id)
    cps_by_id = (
        {c.id: c for c in db.scalars(select(Counterparty).where(Counterparty.id.in_(cp_ids))).all()}
        if cp_ids
        else {}
    )
    cps_by_ref = {(c.source_id, c.onec_ref): c for c in cps_by_id.values() if c.onec_ref}
    extra_refs = {
        (order.source_id, ref)
        for order in orders.values()
        for ref in (order.target_counterparty_onec_ref, order.counterparty_onec_ref)
        if ref and (order.source_id, ref) not in cps_by_ref
    }
    if extra_refs:
        refs = {ref for _, ref in extra_refs}
        for c in db.scalars(select(Counterparty).where(Counterparty.onec_ref.in_(refs))).all():
            cps_by_ref[(c.source_id, c.onec_ref)] = c
            cps_by_id[c.id] = c

    return _FactLinks(noms=noms, receipts=receipts, orders=orders, cps_by_id=cps_by_id, cps_by_ref=cps_by_ref)


def _order_for_realization(
    row: Realization, links: _FactLinks
) -> tuple[ProductionReceipt | None, ClientOrder | None]:
    if not row.series:
        return None, None
    receipt = links.receipts.get((row.source_id, row.series))
    if not receipt:
        return None, None
    if not receipt.client_order_onec_ref:
        return receipt, None
    order = links.orders.get((receipt.source_id, receipt.client_order_onec_ref))
    if order:
        return receipt, order
    for (source_id, ref), candidate in links.orders.items():
        if ref == receipt.client_order_onec_ref and source_id == row.source_id:
            return receipt, candidate
    return receipt, None


def _illiquid_input(row: Realization, links: _FactLinks) -> IlliquidCheckInput:
    nom = links.noms.get(row.nomenclature_id) if row.nomenclature_id else None
    receipt, order = _order_for_realization(row, links)
    header_cp = None
    target_cp = None
    warehouse = None
    order_ref = None
    if order:
        warehouse = order.target_warehouse
        order_ref = order.target_counterparty_onec_ref or order.counterparty_onec_ref
        if order.counterparty_id:
            header_cp = links.cps_by_id.get(order.counterparty_id)
        if order.counterparty_onec_ref:
            header_cp = links.cps_by_ref.get((order.source_id, order.counterparty_onec_ref)) or header_cp
        if order.target_counterparty_onec_ref:
            target_cp = links.cps_by_ref.get((order.source_id, order.target_counterparty_onec_ref))

    commercial_cp = header_cp or target_cp
    order_name = commercial_cp.name if commercial_cp else None
    real_cp = links.cps_by_id.get(row.counterparty_id) if row.counterparty_id else None
    order_group = counterparty_group_id(commercial_cp)
    real_group = counterparty_group_id(real_cp)
    same_group = order_group == real_group if order_group and real_group else None

    return IlliquidCheckInput(
        lts=nom.lts if nom else None,
        lts_date=nom.lts_date if nom else None,
        order_date=order.doc_date if order else None,
        order_target_warehouse=warehouse,
        order_target_counterparty_ref=order_ref,
        realization_counterparty_ref=row.counterparty_onec_ref,
        amount=Decimal(row.amount or 0),
        order_counterparty_name=order_name,
        same_client_group=same_group,
        has_client_order=bool(receipt and receipt.client_order_onec_ref),
    )


def compute_fact_shipments(
    db: Session,
    *,
    counterparty_id: UUID,
    year: int,
    quarter: int,
) -> FactShipmentResult:
    """Excel: сумма реализаций дерева за квартал минус «Вывод». Возвраты не вычитаем."""
    cp = db.get(Counterparty, counterparty_id)
    if not cp:
        raise ValueError("Counterparty not found")
    start, end = quarter_bounds(year, quarter)
    tree_ids = counterparty_tree_ids(db, counterparty_id)

    realizations = list(
        db.scalars(
            select(Realization).where(
                Realization.counterparty_id.in_(tree_ids),
                Realization.doc_date >= start,
                Realization.doc_date <= end,
            )
        ).all()
    )

    links = _load_fact_links(db, realizations)
    fact = Decimal(0)
    fact_qty = Decimal(0)
    excluded = Decimal(0)
    for row in realizations:
        nom = links.noms.get(row.nomenclature_id) if row.nomenclature_id else None
        if is_wedding_ring_item(
            wear_type=getattr(nom, "wear_type", None),
            name=getattr(nom, "name", None),
        ):
            continue
        if include_in_fact(_illiquid_input(row, links)):
            fact += Decimal(row.amount or 0)
            fact_qty += Decimal(row.quantity or 0)
        else:
            excluded += Decimal(row.amount or 0)

    return FactShipmentResult(
        counterparty_id=cp.id,
        counterparty=cp.name,
        year=year,
        quarter=quarter,
        fact_amount=fact,
        fact_qty=fact_qty,
        excluded_illiquid_amount=excluded,
    )


def _in_date_range(doc_date: date | None, start: date, end: date) -> bool:
    return doc_date is not None and start <= doc_date <= end


def _fact_items_for_period(
    *,
    promo_cps: list[Counterparty],
    year: int,
    quarter: int,
    realizations: list[Realization],
    to_promo: dict[UUID, UUID],
    links: _FactLinks,
) -> list[FactShipmentResult]:
    start, end = quarter_bounds(year, quarter)
    period_reals = [row for row in realizations if _in_date_range(row.doc_date, start, end)]
    fact_map: dict[UUID, Decimal] = defaultdict(lambda: Decimal(0))
    qty_map: dict[UUID, Decimal] = defaultdict(lambda: Decimal(0))
    excl_map: dict[UUID, Decimal] = defaultdict(lambda: Decimal(0))

    for row in period_reals:
        if not row.counterparty_id:
            continue
        promo_id = to_promo.get(row.counterparty_id)
        if not promo_id:
            continue
        nom = links.noms.get(row.nomenclature_id) if row.nomenclature_id else None
        if is_wedding_ring_item(
            wear_type=getattr(nom, "wear_type", None),
            name=getattr(nom, "name", None),
        ):
            continue
        if include_in_fact(_illiquid_input(row, links)):
            fact_map[promo_id] += Decimal(row.amount or 0)
            qty_map[promo_id] += Decimal(row.quantity or 0)
        else:
            excl_map[promo_id] += Decimal(row.amount or 0)

    items = [
        FactShipmentResult(
            counterparty_id=cp.id,
            counterparty=cp.name,
            year=year,
            quarter=quarter,
            fact_amount=fact_map[cp.id],
            fact_qty=qty_map[cp.id],
            excluded_illiquid_amount=excl_map[cp.id],
        )
        for cp in promo_cps
    ]
    items.sort(key=lambda item: item.counterparty.lower())
    return items


def list_fact_shipments_by_periods(
    db: Session,
    *,
    periods: list[tuple[int, int]],
    allowed_ids: Optional[set[UUID]] = None,
) -> dict[tuple[int, int], list[FactShipmentResult]]:
    unique_periods: list[tuple[int, int]] = []
    seen: set[tuple[int, int]] = set()
    for period in periods:
        if period in seen:
            continue
        seen.add(period)
        unique_periods.append(period)
    empty = {period: [] for period in unique_periods}
    if not unique_periods:
        return {}
    if allowed_ids is not None and not allowed_ids:
        return empty
    promo_stmt = select(Counterparty).where(
        Counterparty.is_promo.is_(True),
        Counterparty.is_folder.is_(False),
    )
    if allowed_ids is not None:
        promo_stmt = promo_stmt.where(Counterparty.id.in_(allowed_ids))
    promo_cps = list(db.scalars(promo_stmt.order_by(Counterparty.name)).all())
    promo_ids = {c.id for c in promo_cps}
    if not promo_ids:
        return empty
    to_promo = map_shops_to_promo_heads(db, promo_ids)
    doc_ids = set(to_promo)
    bounds = [quarter_bounds(year, quarter) for year, quarter in unique_periods]
    start = min(bound[0] for bound in bounds)
    end = max(bound[1] for bound in bounds)
    realizations = list(
        db.scalars(
            select(Realization).where(
                Realization.doc_date >= start,
                Realization.doc_date <= end,
                Realization.counterparty_id.in_(doc_ids),
            )
        ).all()
    )
    links = _load_fact_links(db, realizations)
    return {
        (year, quarter): _fact_items_for_period(
            promo_cps=promo_cps,
            year=year,
            quarter=quarter,
            realizations=realizations,
            to_promo=to_promo,
            links=links,
        )
        for year, quarter in unique_periods
    }


def list_fact_shipments(
    db: Session,
    *,
    year: int,
    quarter: int,
    allowed_ids: Optional[set[UUID]] = None,
) -> list[FactShipmentResult]:
    return list_fact_shipments_by_periods(
        db, periods=[(year, quarter)], allowed_ids=allowed_ids
    ).get((year, quarter), [])


def _fulfillment_slice(name: str, rows: list[QuarterlyClientRow]) -> QuarterlySlice:
    fulfilled = sum(1 for r in rows if Decimal(r.percent or 0) >= 100)
    percent = (Decimal(fulfilled) / Decimal(len(rows)) * 100) if rows else Decimal(0)
    return QuarterlySlice(
        name=name,
        clients=len(rows),
        fulfilled=fulfilled,
        percent=percent.quantize(Decimal("0.01")),
    )


def build_quarterly_plans_report(
    db: Session,
    *,
    year: int,
    quarter: int,
    manager_id: Optional[UUID] = None,
    allowed_ids: Optional[set[UUID]] = None,
) -> QuarterlyPlansReport:
    stmt = select(QuarterlyPlan).where(QuarterlyPlan.year == year, QuarterlyPlan.quarter == quarter)
    if allowed_ids is not None:
        if not allowed_ids:
            return QuarterlyPlansReport(year=year, quarter=quarter, clients=[], slices=[])
        stmt = stmt.where(QuarterlyPlan.counterparty_id.in_(allowed_ids))
    elif manager_id:
        mgr = db.get(User, manager_id)
        if not mgr:
            return QuarterlyPlansReport(year=year, quarter=quarter, clients=[], slices=[])
        managed = {
            cp.id
            for cp in db.scalars(select(Counterparty)).all()
            if counterparty_belongs_to_manager(cp, mgr)
        }
        if not managed:
            return QuarterlyPlansReport(year=year, quarter=quarter, clients=[], slices=[])
        stmt = stmt.where(QuarterlyPlan.counterparty_id.in_(managed))
    plans = db.scalars(stmt).all()
    plan_ids = [plan.counterparty_id for plan in plans]
    plan_cps = list(db.scalars(select(Counterparty).where(Counterparty.id.in_(plan_ids))).all()) if plan_ids else []
    from app.services.quarterly_results import _participation_start

    stock_start = _participation_start(db, plan_cps)
    _, quarter_end = quarter_bounds(year, quarter)
    clients: list[QuarterlyClientRow] = []
    prev_year, prev_q = shift_quarter(year, quarter, -1)
    prev2_year, prev2_q = shift_quarter(year, quarter, -2)

    for plan in plans:
        fact = compute_fact_shipments(db, counterparty_id=plan.counterparty_id, year=year, quarter=quarter)
        prev = compute_fact_shipments(db, counterparty_id=plan.counterparty_id, year=prev_year, quarter=prev_q)
        prev2 = compute_fact_shipments(db, counterparty_id=plan.counterparty_id, year=prev2_year, quarter=prev2_q)
        # Plan is in pieces; compare with shipment quantity, not amount.
        percent = (fact.fact_qty / plan.plan_value * 100) if plan.plan_value else Decimal(0)
        dynamics = None
        if prev.fact_qty:
            dynamics = (fact.fact_qty / prev.fact_qty).quantize(Decimal("0.01"))
        trend = dynamics_trend(fact.fact_qty, prev.fact_qty, prev2.fact_qty)
        cp = db.get(Counterparty, plan.counterparty_id)
        if cp is None or not cp.is_promo or cp.is_folder:
            continue
        if not period_on_or_after_stock(stock_start.get(cp.id), quarter_end):
            continue
        mgr_id = cp.manager_id if cp else None
        mgr_name = display_manager_name(cp) if cp else None
        clients.append(
            QuarterlyClientRow(
                counterparty=cp.name if cp else str(plan.counterparty_id),
                counterparty_id=plan.counterparty_id,
                plan=plan.plan_value,
                fact=fact.fact_qty,
                percent=percent.quantize(Decimal("0.01")),
                dynamics=dynamics,
                dynamics_trend=trend,
                manager_id=mgr_id,
                manager_name=mgr_name,
                work_type=normalize_work_type(cp.work_type) if cp else None,
                work_type_label=work_type_label(cp.work_type) if cp else None,
                work_type_percent=cp.work_type_percent if cp else None,
            )
        )
    by_manager: dict[str, list[QuarterlyClientRow]] = defaultdict(list)
    for row in clients:
        by_manager[row.manager_name or "Без менеджера"].append(row)
    slices = [_fulfillment_slice("Всего", clients)]
    slices.extend(
        _fulfillment_slice(name, rows) for name, rows in sorted(by_manager.items(), key=lambda item: item[0].lower())
    )
    return QuarterlyPlansReport(year=year, quarter=quarter, clients=clients, slices=slices)


def _app_today() -> date:
    return datetime.now(ZoneInfo(settings.timezone)).date()


def build_quarterly_weekly_report(
    db: Session,
    *,
    year: int,
    quarter: int,
    allowed_ids: Optional[set[UUID]] = None,
    as_of: date | None = None,
) -> QuarterlyWeeklyReport:
    """Еженедельный план/факт в штуках: квартальный план по дням, факт — qty отгрузок 1С."""
    empty = QuarterlyWeeklyReport(year=year, quarter=quarter, plan_total=Decimal(0), weeks=[])
    stmt = select(QuarterlyPlan).where(QuarterlyPlan.year == year, QuarterlyPlan.quarter == quarter)
    if allowed_ids is not None:
        if not allowed_ids:
            return empty
        stmt = stmt.where(QuarterlyPlan.counterparty_id.in_(allowed_ids))
    plans = list(db.scalars(stmt).all())
    if not plans:
        return empty

    weeks = quarter_weeks(year, quarter)
    plan_total = sum((Decimal(plan.plan_value or 0) for plan in plans), Decimal(0))
    plan_ids = {plan.counterparty_id for plan in plans}
    trees = counterparty_trees(db, plan_ids)
    doc_ids: set[UUID] = set()
    for ids in trees.values():
        doc_ids |= ids
    start, end = quarter_bounds(year, quarter)
    realizations = (
        list(
            db.scalars(
                select(Realization).where(
                    Realization.doc_date >= start,
                    Realization.doc_date <= end,
                    Realization.counterparty_id.in_(doc_ids),
                )
            ).all()
        )
        if doc_ids
        else []
    )
    links = _load_fact_links(db, realizations)
    fact_items: list[tuple[date | None, Decimal]] = []
    for row in realizations:
        if not row.counterparty_id or row.counterparty_id not in doc_ids:
            continue
        nom = links.noms.get(row.nomenclature_id) if row.nomenclature_id else None
        if is_wedding_ring_item(
            wear_type=getattr(nom, "wear_type", None),
            name=getattr(nom, "name", None),
        ):
            continue
        if include_in_fact(_illiquid_input(row, links)):
            fact_items.append((row.doc_date, Decimal(row.quantity or 0)))
    rows = build_weekly_plan_fact(
        weeks,
        plan_total,
        fact_amounts_by_week(weeks, fact_items),
        as_of or _app_today(),
    )
    return QuarterlyWeeklyReport(
        year=year,
        quarter=quarter,
        plan_total=plan_total.quantize(Decimal("0.01")),
        weeks=[
            QuarterlyWeeklyRow(
                week_index=row.week_index,
                week_start=row.week_start,
                week_end=row.week_end,
                days=row.days,
                plan=row.plan,
                fact=row.fact,
                percent=row.percent,
                is_current=row.is_current,
            )
            for row in rows
        ],
    )
