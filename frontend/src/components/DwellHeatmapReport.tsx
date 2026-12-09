import { useEffect, useState } from "react";
import { api, downloadFile, formatMoney } from "../api";
import type { HeatmapCell, HeatmapCounterparty } from "../heatmapRows";
import ChartWait from "./ChartWait";
import DwellHeatmap from "./DwellHeatmap";

type Preview = {
  counterparties: HeatmapCounterparty[];
  articles: string[];
  article_names: Record<string, string>;
  cells: HeatmapCell[];
  total_counterparties: number;
  total_articles: number;
};

type Detail = {
  counterparty_id: string;
  counterparty: string;
  source_id: string;
  article: string;
  article_name: string;
  months_without_sales: number;
  stock_qty: number;
  sales_qty: number;
  turnover_percent: number;
};

type DetailPage = { items: Detail[]; total: number };

const PATH = "/api/v1/reports/dwell-heatmap";
const PAGE_SIZE = 50;

function reportPath(suffix: string, sourceId: string, page?: number) {
  const params = new URLSearchParams();
  if (sourceId) params.set("source_id", sourceId);
  if (!suffix) params.set("full", "1");
  if (page != null) {
    params.set("page", String(page));
    params.set("page_size", String(PAGE_SIZE));
  }
  const query = params.toString();
  return `${PATH}${suffix}${query ? `?${query}` : ""}`;
}

function HeatmapDetails({ sourceId, sourceLabel }: Props) {
  const [page, setPage] = useState(1);
  const [result, setResult] = useState<{ page: number; data?: DetailPage; error?: string }>();

  useEffect(() => {
    let current = true;
    api<DetailPage>(reportPath("/details", sourceId, page))
      .then((data) => { if (current) setResult({ page, data }); })
      .catch((err: Error) => { if (current) setResult({ page, error: err.message }); });
    return () => { current = false; };
  }, [sourceId, page]);

  if (result?.page !== page) return <ChartWait label="Загружаю подробную теплокарту" />;
  if (!result.data) return <p className="error" role="alert">{result.error}</p>;
  const { items, total } = result.data;
  if (!total) return <p className="empty">Нет остатков для подробной теплокарты.</p>;
  const pageCount = Math.ceil(total / PAGE_SIZE);
  return (
    <>
      <div className="heatmap-scroll" tabIndex={0} role="region" aria-label="Подробная теплокарта">
        <table className="heatmap">
          <thead>
            <tr>
              {['База 1С', 'Клиент', 'Артикул', 'Номенклатура', 'Месяцев без продаж', 'Остаток, шт.', 'Продажи, шт.', 'Оборачиваемость, %'].map((label) => (
                <th key={label} scope="col">{label}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {items.map((row) => (
              <tr key={JSON.stringify([row.counterparty_id, row.article])}>
                <td>{sourceLabel(row.source_id)}</td>
                <td>{row.counterparty}</td>
                <td>{row.article}</td>
                <td>{row.article_name || '—'}</td>
                <td>{row.months_without_sales}</td>
                <td>{formatMoney(row.stock_qty)}</td>
                <td>{formatMoney(row.sales_qty)}</td>
                <td>{formatMoney(row.turnover_percent)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <div className="heatmap-actions">
        <button type="button" className="btn secondary" disabled={page === 1} onClick={() => setPage(page - 1)}>Назад</button>
        <span className="muted" role="status">Страница {page} из {pageCount} · {total} позиций</span>
        <button type="button" className="btn secondary" disabled={page >= pageCount} onClick={() => setPage(page + 1)}>Далее</button>
      </div>
    </>
  );
}

type Props = { sourceId: string; sourceLabel: (sourceId: string) => string };

export default function DwellHeatmapReport({ sourceId, sourceLabel }: Props) {
  const [preview, setPreview] = useState<Preview>();
  const [error, setError] = useState("");
  const [detailed, setDetailed] = useState(false);
  const [downloading, setDownloading] = useState(false);
  const [downloadError, setDownloadError] = useState("");

  useEffect(() => {
    let current = true;
    api<Preview>(reportPath("", sourceId))
      .then((data) => { if (current) setPreview(data); })
      .catch((err: Error) => { if (current) setError(err.message); });
    return () => { current = false; };
  }, [sourceId]);

  async function exportExcel() {
    setDownloading(true);
    setDownloadError("");
    try {
      await downloadFile(reportPath(".xlsx", sourceId), "dwell-heatmap.xlsx");
    } catch (err) {
      setDownloadError(err instanceof Error ? err.message : "Не удалось выгрузить теплокарту");
    } finally {
      setDownloading(false);
    }
  }

  if (error) return <p className="error" role="alert">{error}</p>;
  if (!preview) return <ChartWait label="Строю теплокарту залежалого товара" />;
  return (
    <div className="heatmap-wrap">
      {preview.cells.length > 0 && (
        <div className="heatmap-actions">
          <button type="button" className="btn secondary" aria-pressed={detailed} onClick={() => setDetailed(!detailed)}>
            {detailed ? "Вернуться к теплокарте" : "Подробный список"}
          </button>
          <button type="button" className="btn secondary" disabled={downloading} onClick={() => void exportExcel()}>
            {downloading ? "Готовлю Excel…" : "Скачать все позиции в Excel"}
          </button>
          {!detailed && (
            <span className="muted">
              Клиенты {preview.counterparties.length} из {preview.total_counterparties} · артикулы {preview.articles.length} из {preview.total_articles}
            </span>
          )}
        </div>
      )}
      {downloadError && <p className="error" role="alert">{downloadError}</p>}
      {detailed ? <HeatmapDetails sourceId={sourceId} sourceLabel={sourceLabel} /> : (
        <DwellHeatmap
          counterparties={preview.counterparties}
          articles={preview.articles}
          articleNames={preview.article_names}
          cells={preview.cells}
          sourceLabel={sourceLabel}
        />
      )}
    </div>
  );
}
