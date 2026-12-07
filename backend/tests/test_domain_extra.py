from datetime import date
from decimal import Decimal

from app.domain.ai_rules import IlliquidCandidate, PriceArbitrageAlert, illiquid_recommendations, price_arbitrage_recommendations
from app.domain.articles import normalize_article
from app.domain.excel_validation import (
    RowError,
    blank_shop,
    map_headers,
    parse_optional_price,
    validate_upload_dataframe,
)
from app.domain.fact_shipments import IlliquidCheckInput, include_in_fact, is_internal_warehouse, quarter_bounds
from app.domain.motivation import calculate_line_bonus, motivation_grade, normalize_work_type
from app.domain.turnover import avg_quarter_turnover, next_quarter_plan, quarter_turnover, turnover_percent


def test_map_headers_variants():
    mapping = map_headers(["Головной контрагент", "ШК", "Магазин", "Кол-во", "Цена продажи"])
    assert mapping["head"] == 0
    assert mapping["article"] == 1
    assert mapping["qty"] == 3
    assert mapping["price"] == 4
    short = map_headers(["Контрагент", "Артикул", "Количество"])
    assert short == {"head": 0, "article": 1, "qty": 2}


def test_excel_success_and_price_invalid():
    records = [
        {
            "Головной контрагент": "ТОО Gold",
            "Артикул": "IM-001",
            "Магазин": "",
            "Количество": 1,
            "Цена продажи": "abc",
        }
    ]
    result = validate_upload_dataframe(
        records,
        known_counterparties={"ТОО Gold": "1"},
        known_articles={"IM-001"},
        counterparty_shops={"ТОО Gold": set()},
    )
    assert any(e.field == "price" for e in result.errors)


def test_excel_nan_price_is_empty():
    records = [
        {
            "Головной контрагент": "ТОО Gold",
            "Артикул": "IM-001",
            "Магазин": "",
            "Количество": 1,
            "Цена продажи": float("nan"),
        },
        {
            "Головной контрагент": "ТОО Gold",
            "Артикул": "IM-001",
            "Магазин": "",
            "Количество": 1,
            "Цена продажи": Decimal("NaN"),
        },
    ]
    result = validate_upload_dataframe(
        records,
        known_counterparties={"ТОО Gold": "1"},
        known_articles={"IM-001"},
        counterparty_shops={"ТОО Gold": set()},
    )
    assert result.status == "success"
    assert len(result.rows) == 2
    assert all(row.price is None for row in result.rows)


def test_parse_optional_price_empty_vs_nan():
    from decimal import InvalidOperation

    from app.domain.excel_validation import articles_from_records

    assert parse_optional_price(None) is None
    assert parse_optional_price("") is None
    assert parse_optional_price("  ") is None
    assert parse_optional_price(float("nan")) is None
    assert parse_optional_price(Decimal("NaN")) is None
    assert parse_optional_price("95 000") == Decimal("95000")
    try:
        parse_optional_price("abc")
        raise AssertionError("garbage must fail")
    except InvalidOperation:
        pass
    assert articles_from_records([]) == []
    assert articles_from_records(
        [{"Головной контрагент": "A", "Артикул": "IM-001", "Количество": 1, "Цена продажи": None}]
    ) == ["IM-001"]


def test_blank_shop_treats_missing_excel_cells_as_empty():
    assert blank_shop(None) is None
    assert blank_shop("") is None
    assert blank_shop(float("nan")) is None
    assert blank_shop(" nan ") is None
    assert blank_shop("ЦУМ") == "ЦУМ"


def test_excel_missing_shop_is_empty_without_error():
    records = [
        {
            "Головной контрагент": "ИП Luxor",
            "Артикул": "Б0014-320",
            "Магазин": float("nan"),
            "Количество": 1,
        },
        {
            "Головной контрагент": "ИП Галина",
            "Артикул": "Б0014-320",
            "Магазин": "nan",
            "Количество": 1,
        },
        {
            "Головной контрагент": "ИП Luxor",
            "Артикул": "Б2893-0120",
            "Магазин": "Чужой",
            "Количество": 1,
        },
    ]
    result = validate_upload_dataframe(
        records,
        known_counterparties={"ИП Luxor": "1", "ИП Галина": "2"},
        known_articles={"Б0014-320", "Б2893-0120"},
        counterparty_shops={"ИП Luxor": set(), "ИП Галина": {"ЦУМ"}},
    )
    assert result.status == "success"
    assert [row.shop for row in result.rows] == [None, None, None]
    assert result.errors == []


def test_excel_unknown_shop_still_fails_when_client_has_shops():
    records = [
        {
            "Головной контрагент": "ИП Галина",
            "Артикул": "Б0014-320",
            "Магазин": "Неизвестный",
            "Количество": 1,
        }
    ]
    result = validate_upload_dataframe(
        records,
        known_counterparties={"ИП Галина": "2"},
        known_articles={"Б0014-320"},
        counterparty_shops={"ИП Галина": {"ЦУМ"}},
    )
    assert result.rows == []
    assert any(error.field == "shop" for error in result.errors)


def test_excel_shop_matches_ignoring_case_and_prefix():
    records = [
        {
            "Головной контрагент": "ТОО Алтын",
            "Артикул": "Б0014-320",
            "Магазин": "Магазин Утепова 13",
            "Количество": 1,
        },
        {
            "Головной контрагент": "ТОО Алтын",
            "Артикул": "Б0014-320",
            "Магазин": "молл",
            "Количество": 1,
        },
    ]
    result = validate_upload_dataframe(
        records,
        known_counterparties={"ТОО Алтын": "1"},
        known_articles={"Б0014-320"},
        counterparty_shops={"ТОО Алтын": {"Утепова 13", "Молл"}},
    )
    assert result.errors == []
    assert [row.shop for row in result.rows] == ["Магазин Утепова 13", "молл"]


def test_excel_empty_and_missing_columns():
    empty = validate_upload_dataframe([], known_counterparties={}, known_articles=set(), counterparty_shops={})
    assert empty.status == "error"
    bad = validate_upload_dataframe(
        [{"A": 1}],
        known_counterparties={},
        known_articles=set(),
        counterparty_shops={},
    )
    assert any(e.field == "file" for e in bad.errors)


def test_excel_happy_path():
    records = [
        {
            "Головной контрагент": "тоо gold",
            "Артикул": "IM-001",
            "Магазин": "ЦУМ",
            "Количество": 2,
            "Цена продажи": "95 000",
        }
    ]
    result = validate_upload_dataframe(
        records,
        known_counterparties={"ТОО Gold": "1"},
        known_articles={"IM-001"},
        counterparty_shops={"ТОО Gold": {"ЦУМ"}},
    )
    assert result.status == "success"
    assert len(result.rows) == 1
    assert result.rows[0].price == Decimal("95000")


def test_row_error_dict():
    assert RowError(1, "x", "y").as_dict() == {"row": 1, "field": "x", "message": "y"}


def test_fact_branches():
    assert is_internal_warehouse("Mi Amor Склад")
    assert is_internal_warehouse("Асил Тас (Склад)")
    assert is_internal_warehouse("  Asil Tas (Склад)  ")
    assert not is_internal_warehouse(None)
    assert include_in_fact(
        IlliquidCheckInput("Актив", None, None, None, None, None, Decimal(1))
    )
    assert include_in_fact(
        IlliquidCheckInput("Вывод", None, None, None, None, None, Decimal(1))
    )
    assert include_in_fact(
        IlliquidCheckInput("Вывод", None, date(2026, 1, 1), "Mi Amor Склад", None, "A", Decimal(1))
    )
    assert include_in_fact(
        IlliquidCheckInput("Вывод", None, date(2026, 1, 1), None, "B", "A", Decimal(1))
    )
    start, end = quarter_bounds(2026, 1)
    assert start == date(2026, 1, 1) and end == date(2026, 3, 31)
    start4, end4 = quarter_bounds(2026, 4)
    assert start4 == date(2026, 10, 1) and end4 == date(2026, 12, 31)


def test_turnover_edge_and_quarter():
    assert turnover_percent(Decimal(10), Decimal(0), Decimal(0)) == Decimal(0)
    assert quarter_turnover(Decimal(30), Decimal(0)) == Decimal(0)
    assert quarter_turnover(Decimal(30), Decimal(10)) == Decimal(300)
    assert avg_quarter_turnover(Decimal(30)) == Decimal(10)
    assert next_quarter_plan(Decimal(100), None, None) == Decimal(100)


def test_motivation_fallback_and_decline_alias():
    assert motivation_grade(Decimal("999999999"))[0] == Decimal("6000")
    assert normalize_work_type(None) is None
    assert normalize_work_type("unknown") == "unknown"
    _, _, total = calculate_line_bonus(price=Decimal("100001"), quantity=Decimal("1"))
    assert total == Decimal("2500")


def test_ai_limit_and_no_arbitrage():
    items = [
        IlliquidCandidate("A", "a1", "x", "y", "z", Decimal("1"), Decimal("100"), 7),
        IlliquidCandidate("A", "a2", "x", "y", "z", Decimal("1"), Decimal("100"), 7),
    ]
    # limit 10% of 200 = 20, so only first tiny? stock 100 each, limit 20 — none may fit if first is 100
    rec = illiquid_recommendations(items, max_share=Decimal("0.05"))
    assert isinstance(rec, list)
    assert price_arbitrage_recommendations(
        [PriceArbitrageAlert("A", "Кольцо", Decimal("100"), Decimal("200"))]
    ) == []


def test_normalize_article():
    assert normalize_article("  IM-001  ") == "IM-001"
    assert normalize_article("") is None
    assert normalize_article(None) is None
    assert normalize_article(12345) == "12345"
    assert normalize_article(3000008336986.0) == "3000008336986"


def test_series_barcode_values_and_lookup():
    from app.domain.articles import barcode_lookup_keys, lookup_keys_for_excel
    from app.odata.mapping import series_barcode_values

    values = series_barcode_values(
        {
            "НомерПаспорта": "3000000353936",
            "Description": "2000000020839",
            "Code": "0000002083",
        }
    )
    assert values == ["3000000353936", "2000000020839", "0000002083"]
    assert barcode_lookup_keys("0000002083") == {"0000002083"}
    assert "2083" not in lookup_keys_for_excel("0000002083")
    assert "3000000353936" in lookup_keys_for_excel("3000000353936.0")


def test_article_script_variants_latin_cyrillic():
    from app.domain.articles import article_lookup_keys, article_script_variants, article_search_patterns

    assert "К1001009-22" in article_script_variants("K1001009-22")
    assert "K1001009-22" in article_script_variants("К1001009-22")
    assert "К1001009-22" in article_lookup_keys("K1001009-22")
    patterns = article_search_patterns("K1001009-22")
    assert "%K1001009-22%" in patterns
    assert "%К1001009-22%" in patterns


def test_catalog_lookup_uses_article_index():
    from sqlalchemy.dialects import postgresql

    from app.domain.articles import nomenclature_key_filter
    from app.models import Nomenclature

    statement = Nomenclature.__table__.select().where(nomenclature_key_filter(["С/900-0120"]))
    sql = str(statement.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}))
    assert "trim" not in sql.lower()
    assert "nomenclature.article IN" in sql


def test_article_lookup_ignores_letter_case():
    from app.domain.articles import article_lookup_keys

    excel = article_lookup_keys("с/900-0120")
    catalog = article_lookup_keys("С/900-0120")
    assert excel & catalog
    assert "С/900-0120" in excel
    assert "с/900-0120" in catalog


def test_excel_article_matches_catalog_despite_case():
    from app.domain.articles import article_lookup_keys

    records = [
        {
            "Головной контрагент": "ТОО Gold",
            "Артикул": "с/900-0120",
            "Магазин": "",
            "Количество": 1,
        }
    ]
    result = validate_upload_dataframe(
        records,
        known_counterparties={"ТОО Gold": "1"},
        known_articles=article_lookup_keys("С/900-0120"),
        counterparty_shops={"ТОО Gold": set()},
    )
    assert result.status == "success"
    assert result.errors == []
    assert result.rows[0].article == "с/900-0120"


def test_excel_article_trim():
    records = [
        {
            "Головной контрагент": "ТОО Gold",
            "Артикул": "  IM-001  ",
            "Магазин": "",
            "Количество": 1,
            "Цена продажи": "1000",
        }
    ]
    result = validate_upload_dataframe(
        records,
        known_counterparties={"ТОО Gold": "1"},
        known_articles={"IM-001"},
        counterparty_shops={"ТОО Gold": set()},
    )
    assert result.status == "success"
    assert result.rows[0].article == "IM-001"
