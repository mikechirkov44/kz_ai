import { useEffect, useRef, useState } from "react";
import { api, formatMoney } from "../api";
import {
  ASSISTANT_MODES,
  assistantErrorText,
  chipsForMode,
  historyPayload,
  rankChangeLabel,
  splitAnswer,
  waitStepsForMode,
  type AssistantFactCard,
  type AssistantFollowUp,
  type AssistantMode,
  type AssistantReply,
  type ChatMessage,
} from "../assistant";
import AssistantWait from "../components/AssistantWait";
import PageHeader from "../components/PageHeader";

function newId(): string {
  return `${Date.now()}-${Math.random().toString(16).slice(2)}`;
}

function AnswerBody({ text }: { text: string }) {
  return (
    <>
      {splitAnswer(text).map((part, index) => (
        <p key={`${index}-${part.slice(0, 12)}`} className="assistant-line" style={{ animationDelay: `${index * 80}ms` }}>
          {part}
        </p>
      ))}
    </>
  );
}

function FactCards({
  cards,
  onPrompt,
}: {
  cards: AssistantFactCard[];
  onPrompt: (prompt: string) => void;
}) {
  if (!cards.length) return null;
  return (
    <div className="assistant-facts">
      {cards.map((card) => (
        <section key={`${card.tool}-${card.title}`} className="assistant-fact-card">
          <header>
            <strong>{card.title}</strong>
            {card.period ? <span className="muted">{card.period}</span> : null}
          </header>
          <ol>
            {card.rows.map((row) => {
              const change = rankChangeLabel(row.rank_delta, row.prev_rank, row.is_new);
              const nums = [
                row.quantity != null ? `${formatMoney(row.quantity)} шт` : "",
                row.amount != null ? `${formatMoney(row.amount)} тг` : "",
                row.percent != null ? `${formatMoney(row.percent)}%` : "",
              ].filter(Boolean);
              const inner = (
                <span className="assistant-fact-row">
                  <span className="assistant-fact-rank">{row.rank}</span>
                  <span className="assistant-fact-copy">
                    <span className="assistant-fact-title">{row.title}</span>
                    {row.hint ? <span className="muted">{row.hint}</span> : null}
                  </span>
                  {change ? <span className="assistant-fact-delta">{change}</span> : null}
                  {nums.length ? <span className="assistant-fact-nums">{nums.join(" · ")}</span> : null}
                </span>
              );
              if (!row.prompt) {
                return <li key={`${row.rank}-${row.title}`}>{inner}</li>;
              }
              return (
                <li key={`${row.rank}-${row.title}`}>
                  <button type="button" onClick={() => onPrompt(row.prompt || "")}>
                    {inner}
                  </button>
                </li>
              );
            })}
          </ol>
        </section>
      ))}
    </div>
  );
}

function emptyThreads(): Record<AssistantMode, ChatMessage[]> {
  return { service: [], onec: [] };
}

export default function AssistantPage() {
  const [mode, setMode] = useState<AssistantMode>("service");
  const [threads, setThreads] = useState<Record<AssistantMode, ChatMessage[]>>(emptyThreads);
  const [draft, setDraft] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [fileError, setFileError] = useState("");
  const [filesByMode, setFilesByMode] = useState<Record<AssistantMode, File[]>>({ service: [], onec: [] });
  const fileInput = useRef<HTMLInputElement>(null);
  const bottom = useRef<HTMLDivElement>(null);
  const messages = threads[mode];
  const files = filesByMode[mode];

  function attachFiles(selected: File[]) {
    setFileError("");
    if (files.length + selected.length > 3) {
      setFileError("Можно прикрепить до трёх файлов.");
      return;
    }
    if (selected.some((file) => !/\.(md|xlsx)$/i.test(file.name) || file.size > 2 * 1024 * 1024 || !file.size)) {
      setFileError("Выберите непустые файлы .md или .xlsx размером до 2 МБ каждый.");
      return;
    }
    setFilesByMode((prev) => ({ ...prev, [mode]: [...prev[mode], ...selected] }));
  }

  useEffect(() => {
    bottom.current?.scrollIntoView?.({ block: "end" });
  }, [messages, busy, mode]);

  async function send(text: string) {
    const question = text.trim();
    if (!question || busy) return;
    const userMsg: ChatMessage = { id: newId(), role: "user", content: question };
    const next = [...messages, userMsg];
    setThreads((prev) => ({ ...prev, [mode]: next }));
    setDraft("");
    setError("");
    setBusy(true);
    try {
      const payload = JSON.stringify({ message: question, history: historyPayload(messages), mode });
      let body: string | FormData = payload;
      if (files.length) {
        const form = new FormData();
        form.append("payload", payload);
        files.forEach((file) => form.append("files", file));
        body = form;
      }
      const path = files.length ? "/api/v1/assistant/ask-with-files" : "/api/v1/assistant/ask";
      const reply = await api<AssistantReply>(path, { method: "POST", body });
      if (reply.status !== "ok" || !reply.answer.trim()) {
        const detail = assistantErrorText(reply);
        setThreads((prev) => ({
          ...prev,
          [mode]: [
            ...next,
            {
              id: newId(),
              role: "assistant",
              content: detail,
              error: detail,
              tools: reply.tools,
              facts: reply.facts,
              followUps: reply.follow_ups,
            },
          ],
        }));
        return;
      }
      setThreads((prev) => ({
        ...prev,
        [mode]: [
          ...next,
          {
            id: newId(),
            role: "assistant",
            content: reply.answer,
            tools: reply.tools,
            facts: reply.facts,
            followUps: reply.follow_ups,
            attachments: reply.attachments,
          },
        ],
      }));
    } catch (err) {
      const detail = err instanceof Error ? err.message : "Не удалось получить ответ";
      setError(detail);
      setThreads((prev) => ({
        ...prev,
        [mode]: [...next, { id: newId(), role: "assistant", content: detail, error: detail }],
      }));
    } finally {
      setBusy(false);
    }
  }

  const last = messages[messages.length - 1];
  const followUps: AssistantFollowUp[] = !busy && last?.role === "assistant" ? last.followUps || [] : [];

  const chips = chipsForMode(mode);
  const activeMode = ASSISTANT_MODES.find((item) => item.id === mode) || ASSISTANT_MODES[0];

  return (
    <>
      <PageHeader
        title="Ассистент"
        subtitle={activeMode.hint}
        actions={
          <div className="seg-tabs assistant-mode-tabs" role="tablist" aria-label="Режим ассистента">
            {ASSISTANT_MODES.map((item) => (
              <button
                key={item.id}
                type="button"
                role="tab"
                aria-selected={mode === item.id}
                className={`seg-tab${mode === item.id ? " active" : ""}`}
                disabled={busy}
                onClick={() => { setMode(item.id); setFileError(""); }}
              >
                {item.label}
              </button>
            ))}
          </div>
        }
      />
      <div className="assistant-layout panel">
        <div className="assistant-thread" role="log" aria-live="polite">
          {messages.length === 0 && !busy ? (
            <div className="assistant-empty-grid">
              {chips.map((chip, index) => (
                <button
                  key={chip.label}
                  type="button"
                  className="assistant-prompt-card"
                  style={{ animationDelay: `${index * 70}ms` }}
                  onClick={() => send(chip.prompt)}
                >
                  <strong>{chip.label}</strong>
                  <span className="muted">{chip.prompt}</span>
                </button>
              ))}
            </div>
          ) : null}
          {messages.map((item) => (
            <article
              key={item.id}
              className={`assistant-bubble ${item.role}${item.error ? " is-error" : ""}`}
            >
              <span className="assistant-role">{item.role === "user" ? "Вы" : "Ассистент"}</span>
              {item.role === "assistant" ? <AnswerBody text={item.content} /> : <p>{item.content}</p>}
              {item.role === "assistant" && item.facts?.length ? (
                <FactCards cards={item.facts} onPrompt={(prompt) => send(prompt)} />
              ) : null}
              {!!item.tools?.length && (
                <p className="assistant-tools">
                  {item.tools.map((tool) => (
                    <span key={`${item.id}-${tool.name}-${tool.label}`} className="pill">
                      {tool.label}
                    </span>
                  ))}
                </p>
              )}
              {!!item.attachments?.length && (
                <p className="assistant-tools">
                  {item.attachments.map((file, index) => (
                    <span key={index} className="pill">
                      {file.name}{file.truncated ? " · прочитана часть файла" : ""}
                    </span>
                  ))}
                </p>
              )}
            </article>
          ))}
          {busy ? <AssistantWait steps={waitStepsForMode(mode)} /> : null}
          {followUps.length ? (
            <div className="assistant-follow">
              <span className="muted">Дальше</span>
              {followUps.map((item) => (
                <button key={item.prompt} type="button" className="btn ghost sm" onClick={() => send(item.prompt)}>
                  {item.label}
                </button>
              ))}
            </div>
          ) : null}
          <div ref={bottom} />
        </div>
        {error ? <div className="alert">{error}</div> : null}
        <div className="assistant-attachments">
          <input
            ref={fileInput}
            type="file"
            accept=".md,.xlsx"
            multiple
            hidden
            aria-label="Файлы ассистента"
            onChange={(event) => {
              attachFiles(Array.from(event.currentTarget.files || []));
              event.currentTarget.value = "";
            }}
          />
          <button type="button" className="btn ghost sm" disabled={busy || files.length >= 3} onClick={() => fileInput.current?.click()}>
            Прикрепить файлы
          </button>
          <span className="muted">Excel .xlsx и Markdown .md</span>
          {files.map((file, index) => (
            <span key={index} className="pill assistant-file">
              {file.name}
              <button
                type="button"
                disabled={busy}
                aria-label={`Убрать ${file.name}`}
                onClick={() => {
                  setFileError("");
                  setFilesByMode((prev) => ({ ...prev, [mode]: prev[mode].filter((_, i) => i !== index) }));
                }}
              >×</button>
            </span>
          ))}
          {files.length > 0 && <small className="muted">Файлы учитываются в этом диалоге. Извлечённый текст передаётся настроенной модели.</small>}
        </div>
        {fileError && <div className="alert" role="alert">{fileError}</div>}
        <form
          className="assistant-form"
          onSubmit={(event) => {
            event.preventDefault();
            void send(draft);
          }}
        >
          <label className="field assistant-input">
            <span className="sr-only">Вопрос</span>
            <textarea
              rows={2}
              value={draft}
              disabled={busy}
              placeholder={
                mode === "onec"
                  ? "Спросите по живым документам 1С…"
                  : "Спросите по данным за текущий квартал…"
              }
              onChange={(event) => setDraft(event.target.value)}
              onKeyDown={(event) => {
                if (event.key === "Enter" && !event.shiftKey) {
                  event.preventDefault();
                  void send(draft);
                }
              }}
            />
          </label>
          <button type="submit" className="btn" disabled={busy || !draft.trim()}>
            Спросить
          </button>
        </form>
      </div>
    </>
  );
}
