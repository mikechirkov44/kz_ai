export type HeatmapCounterparty = {
  id: string;
  name: string;
  source_id?: string;
};

export type HeatmapCounterpartyInput = string | HeatmapCounterparty;

export type HeatmapCell = {
  counterparty?: string;
  counterparty_id?: string;
  article: string;
  months_without_sales: number;
  stock_qty: number;
  sales_qty?: number;
  turnover_percent?: number;
};

export type DwellBucket = "0–1 мес." | "2–3" | "4–6" | "7+";

export function dwellBucket(months: number): DwellBucket {
  if (months <= 1) return "0–1 мес.";
  if (months <= 3) return "2–3";
  if (months <= 6) return "4–6";
  return "7+";
}

export function heatmapQueryMatch(query: string, ...parts: Array<string | undefined>): boolean {
  const needle = query.trim().toLowerCase();
  if (!needle) return true;
  return parts.some((part) => (part || "").toLowerCase().includes(needle));
}

export function normalizeHeatmapCounterparties(raw: HeatmapCounterpartyInput[]): HeatmapCounterparty[] {
  return raw.map((item, idx) => {
    if (typeof item === "string") {
      return { id: item || `row-${idx}`, name: item };
    }
    return {
      id: item.id || item.name || `row-${idx}`,
      name: item.name,
      source_id: item.source_id,
    };
  });
}

export function heatmapCellKey(counterpartyId: string, article: string): string {
  return `${counterpartyId}|${article}`;
}

export function heatmapRowLabel(
  row: HeatmapCounterparty,
  duplicateNames: Set<string>,
  sourceLabel?: (sourceId: string) => string,
): string {
  if (duplicateNames.has(row.name) && row.source_id) {
    const source = sourceLabel ? sourceLabel(row.source_id) : row.source_id;
    return `${row.name} · ${source}`;
  }
  return row.name;
}

export function heatmapDuplicateNames(rows: HeatmapCounterparty[]): Set<string> {
  const counts = new Map<string, number>();
  for (const row of rows) {
    counts.set(row.name, (counts.get(row.name) || 0) + 1);
  }
  return new Set([...counts.entries()].filter(([, count]) => count > 1).map(([name]) => name));
}
