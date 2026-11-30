import { useEffect, useRef, useState } from "react";
import { api } from "../api";
import { useODataSources } from "../odataSources";
import SourceSelect from "../components/SourceSelect";
import AiBriefing from "../components/AiBriefing";
import ExecutiveReport from "../components/ExecutiveReport";
import PageHeader from "../components/PageHeader";
import RecommendationCard from "../components/RecommendationCard";
import {
  REC_ACTION_TABS,
  filterRecommendations,
  groupActionSummary,
  groupRecommendations,
  type RecAction,
  type Recommendation,
} from "../recommendations";
import type { LlmReport } from "../components/ExecutiveReport";

type Report = {
  generated_at?: string;
  items: Recommendation[];
  llm_status?: string;
  llm_error?: string | null;
  summary?: string;
  llm_report?: LlmReport | null;
};

export default function RecommendationsPage() {
  const { sources } = useODataSources();
  const [sourceId, setSourceId] = useState("");
  const [items, setItems] = useState<Recommendation[]>([]);
  const [summary, setSummary] = useState("");
  const [llmStatus, setLlmStatus] = useState("off");
  const [llmError, setLlmError] = useState("");
  const [tab, setTab] = useState<"all" | RecAction>("all");
  const [loading, setLoading] = useState(false);
  const [enriching, setEnriching] = useState(false);
  const [error, setError] = useState("");
  const [llmReport, setLlmReport] = useState<LlmReport | null>(null);
  const [openClients, setOpenClients] = useState<string[]>([]);
  const loadSeq = useRef(0);

  async function load() {
    const seq = ++loadSeq.current;
    setLoading(true);
    setEnriching(false);
    setError("");
    try {
      const query = new URLSearchParams();
      if (sourceId) query.set("source_id", sourceId);
      const data = await api<Report>(`/api/v1/reports/recommendations?${query}`);
      if (seq !== loadSeq.current) return;
      setItems(data.items || []);
      setSummary(data.summary || "");
      setLlmStatus(data.llm_status || "off");
      setLlmError("");
      setLlmReport(null);
      setOpenClients([]);
      setLoading(false);
      if (!data.items?.length) return;
      setEnriching(true);
      try {
        const enriched = await api<Report>("/api/v1/reports/recommendations/enrich?compact=true", {
          method: "POST",
          body: JSON.stringify(data),
        });
        if (seq !== loadSeq.current) return;
        const keyOf = (item: Recommendation) => JSON.stringify([
          item.details?.source_id, item.counterparty, item.type, item.action, item.article, item.title, item.message,
        ]);
        const comments = new Map(enriched.items.map((item) => [keyOf(item), item.llm_comment]));
        setItems(data.items.map((item) => {
          const comment = comments.get(keyOf(item));
          return comment ? { ...item, llm_comment: comment } : item;
        }));
        setSummary(enriched.summary || data.summary || "");
        setLlmStatus(enriched.llm_status || data.llm_status || "off");
        setLlmError(enriched.llm_error || "");
        setLlmReport(enriched.llm_report || null);
      } catch (err) {
        if (seq !== loadSeq.current) return;
        setLlmStatus("error");
        setLlmError(err instanceof Error ? err.message : "Нет ответа модели");
      }
    } catch (err) {
      if (seq !== loadSeq.current) return;
      setError(err instanceof Error ? err.message : "Ошибка");
    } finally {
      if (seq === loadSeq.current) {
        setLoading(false);
        setEnriching(false);
      }
    }
  }

  useEffect(() => {
    setItems([]);
    setSummary("");
    setLlmReport(null);
    load();
  }, [sourceId]);

  const visible = filterRecommendations(items, tab);
  const groups = groupRecommendations(visible);

  return (
    <div className={`rec-page ${llmStatus === "ok" ? "rec-page-llm" : ""} ${enriching ? "is-enchanting" : ""} ${loading && !items.length ? "is-scrying" : ""}`}>
      <PageHeader
        title="Рекомендации"
        subtitle="Залежалый товар, подсортировка, перекладка и цены"
        actions={
          <button className="btn" onClick={load} disabled={loading || enriching}>
            {loading ? "Анализирую…" : enriching ? "Собираю отчёт…" : "Обновить"}
          </button>
        }
      />
      <label className="field rec-organization-filter">
        <span>Организация</span>
        <SourceSelect value={sourceId} onChange={setSourceId} sources={sources} emptyLabel="Все организации" />
      </label>
      {error && <div className="alert">{error}</div>}
      <AiBriefing
        summary={summary}
        llmStatus={llmStatus}
        thinking={loading && !items.length}
        enriching={enriching}
        count={items.length}
        items={items}
        llmError={llmError}
      />
      {items.length ? (
        <section className={`exec-stage ${enriching ? "is-forging" : ""}`} aria-busy={enriching}>
          <div className="exec-stage-head">
            <h2>Аналитический отчёт</h2>
            {enriching ? <span className="exec-stage-live">Пишу сводку</span> : null}
          </div>
          <ExecutiveReport summary={summary} items={items} llmReport={llmReport} forging={enriching} />
        </section>
      ) : null}
      <div className="seg-tabs" role="tablist" aria-label="Тип рекомендации">
        {REC_ACTION_TABS.map((item) => (
          <button
            key={item.id}
            type="button"
            role="tab"
            aria-selected={tab === item.id}
            className={`seg-tab ${tab === item.id ? "active" : ""}`}
            onClick={() => setTab(item.id)}
          >
            {item.label}
            {item.id !== "all" && (
              <span className="seg-count">{filterRecommendations(items, item.id).length}</span>
            )}
          </button>
        ))}
      </div>
      {!visible.length && !error && !loading && (
        <div className="panel empty">
          {items.length
            ? "В этом срезе сигналов нет — переключите вкладку."
            : "Нет рекомендаций — загрузите продажи и остатки клиентов."}
        </div>
      )}
      {groups.length ? (
        <div className="rec-fold-bar">
          <button type="button" className="btn ghost sm" onClick={() => setOpenClients(groups.map((g) => g.counterparty))}>
            Развернуть все
          </button>
          <button type="button" className="btn ghost sm" onClick={() => setOpenClients([])}>
            Свернуть все
          </button>
        </div>
      ) : null}
      <div className="rec-list">
        {groups.map((group) => {
          const open = openClients.includes(group.counterparty);
          return (
            <section key={group.counterparty} className={`rec-group ${open ? "is-open" : "is-collapsed"}`}>
              <button
                type="button"
                className="rec-group-head rec-group-toggle"
                aria-expanded={open}
                onClick={() =>
                  setOpenClients((prev) =>
                    prev.includes(group.counterparty)
                      ? prev.filter((name) => name !== group.counterparty)
                      : [...prev, group.counterparty],
                  )
                }
              >
                <span className="rec-group-caret" aria-hidden="true">
                  {open ? "▾" : "▸"}
                </span>
                <h2>{group.counterparty}</h2>
                <span className="muted">{groupActionSummary(group.items) || `${group.items.length}`}</span>
                <span className="rec-group-count">{group.items.length}</span>
              </button>
              {open
                ? group.items.map((item, idx) => (
                    <RecommendationCard
                      key={`${item.type}-${item.article || idx}-${item.title || idx}`}
                      item={item}
                      hideClient
                      delay={Math.min(idx, 10) * 40}
                      awaitingLlm={enriching}
                    />
                  ))
                : null}
            </section>
          );
        })}
      </div>
    </div>
  );
}
