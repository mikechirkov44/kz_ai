from app.domain.llm_enrich import build_enrich_messages, build_llm_digest, parse_llm_report


def test_llm_context_marks_missing_stock_and_turnover_as_a_limit() -> None:
    items = [
        {
            "action": "restock",
            "severity": "high",
            "counterparty": "Только мотивация",
            "message": "Сверьте потребность перед подсортировкой",
            "details": {"plan_percent": "40", "suggest_qty": "3"},
        }
    ]

    digest = build_llm_digest(items)
    prompt = build_enrich_messages(items)[0]["content"]

    assert digest["data_quality"]["stock_evidence_clients"] == 0
    assert digest["data_quality"]["turnover_evidence_clients"] == 0
    assert "не доказательство оборачиваемости" in prompt
    assert "альтернативные объяснения" in prompt
    assert "критическую проверку" in prompt


def test_llm_report_preserves_analysis_and_data_limitations() -> None:
    report = parse_llm_report(
        '{"headline":"Сначала сверка","situation":"Есть риск.","notes":{'
        '"hypotheses":"Возможная причина — ассортимент; проверить остатки.",'
        '"limitations":"По клиенту нет остатков.",'
        '"critical_check":"Не отгружать до сверки."}}'
    )

    assert report["notes"]["hypotheses"].startswith("Возможная причина")
    assert report["notes"]["limitations"] == "По клиенту нет остатков."
    assert report["notes"]["critical_check"] == "Не отгружать до сверки."
