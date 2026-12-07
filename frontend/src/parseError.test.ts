import { describe, expect, it } from "vitest";
import { FILE_CHECK_TIMEOUT_MESSAGE, fileCheckError, parseError, REPORT_TIMEOUT_MESSAGE } from "./api";

describe("parseError", () => {
  it("replaces an nginx 504 page", () => {
    const html = "<html><head><title>504 Gateway Time-out</title></head><body>504</body></html>";
    expect(parseError(html, 504)).toBe(REPORT_TIMEOUT_MESSAGE);
    expect(fileCheckError(new Error(REPORT_TIMEOUT_MESSAGE), "Ошибка загрузки")).toBe(FILE_CHECK_TIMEOUT_MESSAGE);
    expect(fileCheckError(new Error("Нет данных"), "Ошибка загрузки")).toBe("Нет данных");
  });

  it("hides other html error pages", () => {
    expect(parseError("<html><title>502</title></html>", 502)).toBe("Ошибка 502");
  });

  it("keeps a json detail", () => {
    expect(parseError(JSON.stringify({ detail: "Нет данных" }), 400)).toBe("Нет данных");
  });
});
