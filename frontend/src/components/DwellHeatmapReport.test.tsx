import { fireEvent, render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { api, downloadFile } from "../api";
import DwellHeatmapReport from "./DwellHeatmapReport";

vi.mock("../api", () => ({
  api: vi.fn(),
  downloadFile: vi.fn(),
  formatMoney: String,
}));

it("uses the chosen base for the heatmap, details and Excel", async () => {
  const cell = { counterparty_id: "a", article: "00001", months_without_sales: 4, stock_qty: 2, sales_qty: 0 };
  const apiMock = vi.mocked(api);
  apiMock.mockResolvedValueOnce({
    counterparties: [{ id: "a", name: "Клиент Асыл", source_id: "asil" }],
    articles: ["00001"], article_names: {}, cells: [cell], total_counterparties: 16, total_articles: 13,
  });
  apiMock.mockResolvedValueOnce({
    total: 60, items: [{ ...cell, counterparty: "Клиент из детализации", source_id: "asil", turnover_percent: 0 }],
  });
  apiMock.mockResolvedValueOnce({ total: 60, items: [] });
  vi.mocked(downloadFile).mockResolvedValue(undefined);
  render(<DwellHeatmapReport sourceId="asil" sourceLabel={(source) => source} />);

  expect(await screen.findByText("Клиент Асыл")).toBeTruthy();
  expect(apiMock).toHaveBeenCalledWith("/api/v1/reports/dwell-heatmap?source_id=asil&full=1");
  expect(screen.getByText("Клиенты 1 из 16 · артикулы 1 из 13")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Подробный список" }));
  expect(await screen.findByText("Клиент из детализации")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Далее" }));
  expect(await screen.findByText("Страница 2 из 2 · 60 позиций")).toBeTruthy();
  expect(apiMock).toHaveBeenCalledWith("/api/v1/reports/dwell-heatmap/details?source_id=asil&page=2&page_size=50");
  fireEvent.click(screen.getByRole("button", { name: "Скачать все позиции в Excel" }));
  expect(downloadFile).toHaveBeenCalledWith("/api/v1/reports/dwell-heatmap.xlsx?source_id=asil", "dwell-heatmap.xlsx");
  await screen.findByRole("button", { name: "Скачать все позиции в Excel" });
});
