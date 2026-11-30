from datetime import date
from decimal import Decimal
from types import SimpleNamespace

from app.domain.ai_rules import IlliquidCandidate
from app.services import ai


def test_transfers_group_demand_and_exclude_same_sku(monkeypatch):
    calls = []
    nom = SimpleNamespace(article=None, wear_type='Кольцо', metal_color='Красное', kit_article=None)
    def lookup(_index, article):
        calls.append(article)
        return nom
    monkeypatch.setattr(ai, 'lookup_nomenclature', lookup)
    clients = [SimpleNamespace(id=i, name=str(i), source_id='asil') for i in range(3)]
    stock = {0: [SimpleNamespace(article='OLD', quantity=Decimal(2), shop='', stock_date=date(2026, 11, 1))], 1: [], 2: []}
    sales = {
        0: [],
        1: [SimpleNamespace(article='OLD', quantity=Decimal(1000), period_year=2026, period_month=10),
            SimpleNamespace(article='HIT', quantity=Decimal(2), period_year=2026, period_month=10)],
        2: [SimpleNamespace(article='HIT', quantity=Decimal(3), period_year=2026, period_month=10)],
    }
    aged = [IlliquidCandidate(counterparty='0', article='OLD', wear_type='Кольцо', lts=None,
                             metal_color='Красное', avg_turnover=Decimal(0), stock_qty=Decimal(2), months_without_sales=12)]
    db = SimpleNamespace(scalars=lambda _query: [])
    result = ai._article_recommendations(db, clients, sales, stock, aged, {}, date(2026, 11, 30))
    transfer = next(item for item in result if item['type'] == 'transfer')
    assert transfer['details']['to_counterparty'] == '2'
    # Two distinct signatures are normalized once, in addition to the input rows.
    assert calls.count('HIT') == 3
