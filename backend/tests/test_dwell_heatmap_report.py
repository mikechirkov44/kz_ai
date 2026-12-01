from datetime import date
from io import BytesIO

from openpyxl import load_workbook
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.api.reports import dwell_heatmap, dwell_heatmap_details, dwell_heatmap_export
from app.db import Base
from app.models import ClientStock, Counterparty, UploadLog, User


def test_heatmap_scopes_preview_details_and_export_to_one_base():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        admin = User(email="admin@example.test", password_hash="x", role="admin")
        regional = User(email="regional@example.test", password_hash="x", role="regional_director", region="North")
        db.add_all([admin, regional])
        for source, count in (("asil", 16), ("miamor", 1)):
            upload = UploadLog(file_name="stocks.xlsx", file_hash=source, upload_type="stocks", status="ok", source_id=source)
            db.add(upload)
            for index in range(count):
                customer = Counterparty(
                    source_id=source, onec_ref=str(index), name=f"Клиент {index:02}",
                    is_promo=True, region="North" if index == 0 else "South",
                )
                db.add(customer)
                db.flush()
                db.add_all(ClientStock(
                    upload_id=upload.id, head_counterparty_id=customer.id, article=f"{article:05}",
                    quantity=20 if source == "miamor" else 2, stock_date=date(2026, 1, 1),
                ) for article in range(13))
        db.commit()

        preview = dwell_heatmap(source_id="asil", db=db, user=admin)
        assert len(preview["counterparties"]) == 15
        assert len(preview["articles"]) == 12
        assert preview["total_counterparties"] == 16
        assert preview["total_articles"] == 13
        assert {client["source_id"] for client in preview["counterparties"]} == {"asil"}

        detail = dwell_heatmap_details(source_id="asil", page=4, page_size=50, db=db, user=admin)
        assert detail["total"] == 208
        assert len(detail["items"]) == 50
        assert {row["source_id"] for row in detail["items"]} == {"asil"}
        restricted = dwell_heatmap_details(source_id="asil", page=1, page_size=50, db=db, user=regional)
        assert restricted["total"] == 13
        assert {row["counterparty"] for row in restricted["items"]} == {"Клиент 00"}

        response = dwell_heatmap_export(source_id="asil", db=db, user=admin)
        with BytesIO(response.body) as content:
            wb = load_workbook(content, read_only=True)
            try:
                rows = list(wb.active.values)[1:]
            finally:
                wb.close()
        assert response.headers["content-disposition"].startswith("attachment;")
        assert len(rows) == 208
        assert {row[1] for row in rows} == {"asil"}
        assert {row[3] for row in rows} == {f"{article:05}" for article in range(13)}
        assert {row[6] for row in rows} == {2}
        assert dwell_heatmap(source_id="unknown", db=db, user=admin)["cells"] == []
