import { useMemo, useState } from "react";
import { dwellBucketChart } from "../dashboardCharts";
import {
  dwellBucket,
  heatmapCellKey,
  heatmapDuplicateNames,
  heatmapQueryMatch,
  heatmapRowLabel,
  normalizeHeatmapCounterparties,
  type DwellBucket,
  type HeatmapCell,
  type HeatmapCounterparty,
  type HeatmapCounterpartyInput,
} from "../heatmapRows";

const DWELL_LEGEND_CLASS: Record<string, string> = {
  "0–1 мес.": "dwell-fresh",
  "2–3": "dwell-warm",
  "4–6": "dwell-stale",
  "7+": "dwell-dead",
};

type Props = {
  counterparties: HeatmapCounterpartyInput[];
  articles: string[];
  articleNames?: Record<string, string>;
  cells: HeatmapCell[];
  sourceLabel?: (sourceId: string) => string;
};

function bucketClass(months: number): string {
  return DWELL_LEGEND_CLASS[dwellBucket(months)];
}

function prettyArticle(article: string): string {
  const text = article.trim();
  if (/^\d+$/.test(text)) return String(Number(text));
  return text;
}

function qtyLabel(value: number): string {
  return Number.isInteger(value) ? String(value) : value.toFixed(1);
}

export default function DwellHeatmap({
  counterparties,
  articles,
  articleNames = {},
  cells,
  sourceLabel,
}: Props) {
  const rows = normalizeHeatmapCounterparties(counterparties);
  const duplicateNames = heatmapDuplicateNames(rows);
  const [query, setQuery] = useState("");
  const [bucket, setBucket] = useState<DwellBucket | null>(null);
  const [sort, setSort] = useState<"dwell" | "stock">("dwell");
  const [selectedKey, setSelectedKey] = useState<string | null>(null);

  const map = useMemo(() => {
    const next = new Map<string, HeatmapCell>();
    for (const cell of cells) {
      const rowId = cell.counterparty_id || cell.counterparty || "";
      next.set(heatmapCellKey(rowId, cell.article), cell);
    }
    return next;
  }, [cells]);

  const cellOf = (row: HeatmapCounterparty, article: string) =>
    map.get(heatmapCellKey(row.id, article)) || map.get(heatmapCellKey(row.name, article));

  const visibleArticles = articles.filter((article) => {
    const name = articleNames[article];
    if (!heatmapQueryMatch(query, article, prettyArticle(article), name)) {
      const namedRow = rows.some((row) => heatmapQueryMatch(query, heatmapRowLabel(row, duplicateNames, sourceLabel)));
      if (!namedRow) return false;
    }
    if (!bucket) return true;
    return rows.some((row) => {
      const cell = cellOf(row, article);
      return cell && dwellBucket(cell.months_without_sales) === bucket;
    });
  });

  const visibleRows = rows
    .filter((row) => {
      const label = heatmapRowLabel(row, duplicateNames, sourceLabel);
      const articleHit = visibleArticles.some((article) =>
        heatmapQueryMatch(query, article, prettyArticle(article), articleNames[article]),
      );
      if (!heatmapQueryMatch(query, label) && !articleHit) return false;
      if (!bucket) return visibleArticles.some((article) => cellOf(row, article));
      return visibleArticles.some((article) => {
        const cell = cellOf(row, article);
        return cell && dwellBucket(cell.months_without_sales) === bucket;
      });
    })
    .sort((left, right) => {
      const score = (row: HeatmapCounterparty) => {
        const values = visibleArticles
          .map((article) => cellOf(row, article))
          .filter((cell): cell is HeatmapCell => Boolean(cell))
          .filter((cell) => !bucket || dwellBucket(cell.months_without_sales) === bucket);
        if (!values.length) return 0;
        if (sort === "stock") return values.reduce((sum, cell) => sum + cell.stock_qty, 0);
        return Math.max(...values.map((cell) => cell.months_without_sales));
      };
      return score(right) - score(left) || left.name.localeCompare(right.name, "ru");
    });

  const selected = selectedKey
    ? visibleRows.flatMap((row) =>
        visibleArticles
          .map((article) => ({ row, article, cell: cellOf(row, article) }))
          .filter((item) => item.cell && heatmapCellKey(item.row.id, item.article) === selectedKey),
      )[0]
    : undefined;

  if (!rows.length || !articles.length) {
    return <p className="empty">Нет остатков для теплокарты — загрузите Excel продаж и остатков по акционным клиентам.</p>;
  }

  return (
    <div className="heatmap-wrap">
      <div className="heatmap-actions">
        <input
          className="heatmap-search"
          value={query}
          placeholder="Клиент или артикул"
          aria-label="Поиск по теплокарте"
          onChange={(event) => setQuery(event.target.value)}
        />
        <label className="heatmap-sort">
          Сортировка
          <select value={sort} aria-label="Сортировка теплокарты" onChange={(event) => setSort(event.target.value as "dwell" | "stock")}>
            <option value="dwell">По залеживанию</option>
            <option value="stock">По остатку</option>
          </select>
        </label>
        <span className="muted">
          Клиенты {visibleRows.length} из {rows.length} · артикулы {visibleArticles.length} из {articles.length}
        </span>
      </div>
      <div className="heatmap-legend">
        {dwellBucketChart(cells, { includeEmpty: true }).map((row) => (
          <button
            key={row.name}
            type="button"
            className={DWELL_LEGEND_CLASS[row.name]}
            aria-pressed={bucket === row.name}
            onClick={() => setBucket(bucket === row.name ? null : (row.name as DwellBucket))}
          >
            {row.name} · {row.value}
          </button>
        ))}
      </div>
      {!visibleRows.length || !visibleArticles.length ? (
        <p className="empty">Нет ячеек по этому фильтру.</p>
      ) : (
        <div className="heatmap-scroll">
          <table className="heatmap">
            <thead>
              <tr>
                <th className="heatmap-corner">Клиент</th>
                {visibleArticles.map((article) => {
                  const name = articleNames[article];
                  const code = prettyArticle(article);
                  return (
                    <th key={article} className="heatmap-sku" title={name ? `${article} · ${name}` : article}>
                      <span className="heatmap-sku-name">{name || code}</span>
                      {name ? <span className="heatmap-sku-code">{code}</span> : null}
                    </th>
                  );
                })}
              </tr>
            </thead>
            <tbody>
              {visibleRows.map((row) => {
                const label = heatmapRowLabel(row, duplicateNames, sourceLabel);
                return (
                  <tr key={row.id}>
                    <th className="heatmap-corner" title={label}>
                      {label}
                    </th>
                    {visibleArticles.map((article) => {
                      const cell = cellOf(row, article);
                      const key = heatmapCellKey(row.id, article);
                      if (!cell || (bucket && dwellBucket(cell.months_without_sales) !== bucket)) {
                        return (
                          <td key={article} className="dwell-empty">
                            —
                          </td>
                        );
                      }
                      return (
                        <td key={article} className={`${bucketClass(cell.months_without_sales)}${selectedKey === key ? " is-selected" : ""}`}>
                          <button
                            type="button"
                            className="heatmap-cell"
                            aria-pressed={selectedKey === key}
                            onClick={() => setSelectedKey(selectedKey === key ? null : key)}
                          >
                            <span>{cell.months_without_sales} мес.</span>
                            <span>{qtyLabel(cell.stock_qty)} шт.</span>
                          </button>
                        </td>
                      );
                    })}
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
      {selected?.cell && (
        <article className="heatmap-card">
          <h3>{heatmapRowLabel(selected.row, duplicateNames, sourceLabel)}</h3>
          <p>
            {articleNames[selected.article] || prettyArticle(selected.article)}
            {articleNames[selected.article] ? ` · ${prettyArticle(selected.article)}` : ""}
          </p>
          <dl>
            <div><dt>Месяцев без продаж</dt><dd>{selected.cell.months_without_sales}</dd></div>
            <div><dt>Остаток, шт.</dt><dd>{qtyLabel(selected.cell.stock_qty)}</dd></div>
            <div><dt>Продажи, шт.</dt><dd>{qtyLabel(selected.cell.sales_qty || 0)}</dd></div>
            <div><dt>Оборачиваемость, %</dt><dd>{qtyLabel(selected.cell.turnover_percent || 0)}</dd></div>
          </dl>
        </article>
      )}
    </div>
  );
}
