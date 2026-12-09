import { describe, expect, it } from "vitest";
import {
  dwellBucket,
  heatmapCellKey,
  heatmapDuplicateNames,
  heatmapQueryMatch,
  heatmapRowLabel,
  normalizeHeatmapCounterparties,
} from "./heatmapRows";

describe("heatmapRows", () => {
  it("keeps a stable id when two clients share a name", () => {
    const rows = normalizeHeatmapCounterparties([
      { id: "a", name: "ИП Дворецкая Е.А.", source_id: "asil" },
      { id: "b", name: "ИП Дворецкая Е.А.", source_id: "miamor" },
    ]);
    expect(rows.map((row) => row.id)).toEqual(["a", "b"]);
    const dupes = heatmapDuplicateNames(rows);
    expect(heatmapRowLabel(rows[0], dupes, (id) => (id === "asil" ? "Асыл" : id))).toBe(
      "ИП Дворецкая Е.А. · Асыл",
    );
    expect(heatmapCellKey("a", "IM-001")).not.toBe(heatmapCellKey("b", "IM-001"));
  });

  it("accepts a plain name list from older payloads", () => {
    expect(normalizeHeatmapCounterparties(["ТОО Alpha"])).toEqual([{ id: "ТОО Alpha", name: "ТОО Alpha" }]);
  });

  it("groups dwell months and matches a search fragment", () => {
    expect(dwellBucket(1)).toBe("0–1 мес.");
    expect(dwellBucket(3)).toBe("2–3");
    expect(dwellBucket(6)).toBe("4–6");
    expect(dwellBucket(7)).toBe("7+");
    expect(heatmapQueryMatch("коль", "Кольцо золото", "1797")).toBe(true);
    expect(heatmapQueryMatch("серьг", "Кольцо")).toBe(false);
  });
});
