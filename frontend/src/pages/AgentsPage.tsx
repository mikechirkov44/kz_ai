import { FormEvent, useEffect, useState } from "react";
import { ROLE_LABELS, api, type Me } from "../api";
import DataTable from "../components/DataTable";
import Modal from "../components/Modal";
import PageHeader from "../components/PageHeader";
import Select from "../components/Select";

type AgentRow = {
  id: string;
  name: string;
  active: boolean;
  key_prefix: string;
  user_id: string;
  user_email: string | null;
  user_role: string | null;
  created_at: string | null;
  mcp_path: string;
  openapi_path: string;
  api_key?: string;
};

type CallRow = {
  id: string;
  tool: string;
  filters: Record<string, unknown>;
  created_at: string | null;
};

export default function AgentsPage() {
  const [agents, setAgents] = useState<AgentRow[]>([]);
  const [users, setUsers] = useState<Me[]>([]);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);
  const [open, setOpen] = useState(false);
  const [name, setName] = useState("");
  const [userId, setUserId] = useState("");
  const [issued, setIssued] = useState<AgentRow | null>(null);
  const [calls, setCalls] = useState<CallRow[]>([]);
  const [journalFor, setJournalFor] = useState<AgentRow | null>(null);

  async function load() {
    setError("");
    try {
      const [rows, people] = await Promise.all([
        api<AgentRow[]>("/api/v1/admin/external-agents"),
        api<Me[]>("/api/v1/auth/users"),
      ]);
      setAgents(rows);
      setUsers(people.filter((person) => person.active));
    } catch (err) {
      setError(err instanceof Error ? err.message : "Не удалось загрузить агентов");
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    load().catch(() => undefined);
  }, []);

  async function onSubmit(event: FormEvent) {
    event.preventDefault();
    setError("");
    try {
      const created = await api<AgentRow>("/api/v1/admin/external-agents", {
        method: "POST",
        body: JSON.stringify({ name, user_id: userId }),
      });
      setOpen(false);
      setIssued(created);
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Не удалось выдать ключ");
    }
  }

  async function revoke(row: AgentRow) {
    setError("");
    try {
      await api(`/api/v1/admin/external-agents/${row.id}/revoke`, { method: "POST" });
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Не удалось отозвать ключ");
    }
  }

  async function openJournal(row: AgentRow) {
    setJournalFor(row);
    setCalls([]);
    try {
      setCalls(await api<CallRow[]>(`/api/v1/admin/external-agents/${row.id}/calls`));
    } catch (err) {
      setError(err instanceof Error ? err.message : "Не удалось загрузить журнал");
    }
  }

  return (
    <>
      <PageHeader
        title="Внешние агенты"
        subtitle="Ключ для ChatGPT, Cursor и других агентов. Агент читает данные в роли выбранного пользователя."
        actions={
          <button
            className="btn"
            type="button"
            onClick={() => {
              setName("");
              setUserId(users[0]?.id || "");
              setOpen(true);
            }}
          >
            Новый ключ
          </button>
        }
      />
      {error && <div className="alert">{error}</div>}
      <div className="panel" style={{ padding: 0, overflow: "hidden" }}>
        <DataTable
          storageKey="external-agents"
          rows={agents}
          rowKey={(row) => row.id}
          loading={loading}
          columns={[
            { key: "name", title: "Имя", width: 200, sticky: true },
            {
              key: "user",
              title: "От чьего имени",
              width: 220,
              getValue: (row) => row.user_email || "",
              render: (row) => row.user_email || "—",
            },
            {
              key: "role",
              title: "Роль",
              width: 160,
              getValue: (row) => row.user_role || "",
              render: (row) => (row.user_role ? ROLE_LABELS[row.user_role] || row.user_role : "—"),
            },
            { key: "key_prefix", title: "Ключ", width: 140, getValue: (row) => row.key_prefix },
            {
              key: "active",
              title: "Статус",
              width: 120,
              getValue: (row) => (row.active ? "включён" : "отозван"),
            },
            {
              key: "actions",
              title: "",
              width: 180,
              render: (row) => (
                <span style={{ display: "flex", gap: 8 }}>
                  <button className="btn ghost sm" type="button" onClick={() => openJournal(row)}>
                    Журнал
                  </button>
                  {row.active && (
                    <button className="btn ghost sm" type="button" onClick={() => revoke(row)}>
                      Отозвать
                    </button>
                  )}
                </span>
              ),
            },
          ]}
        />
      </div>

      <Modal open={open} title="Новый агент" onClose={() => setOpen(false)}>
        <form onSubmit={onSubmit}>
          <div className="grid-2">
            <label className="field">
              <span>Имя</span>
              <input value={name} onChange={(event) => setName(event.target.value)} required maxLength={128} />
            </label>
            <label className="field">
              <span>Пользователь</span>
              <Select
                value={userId}
                onChange={setUserId}
                options={users.map((person) => ({
                  value: person.id,
                  label: `${person.full_name || person.email} · ${ROLE_LABELS[person.role] || person.role}`,
                }))}
              />
            </label>
          </div>
          <button className="btn" type="submit" disabled={!userId}>
            Выдать ключ
          </button>
        </form>
      </Modal>

      <Modal open={issued !== null} title="Ключ выдан" onClose={() => setIssued(null)}>
        {issued && (
          <div>
            <p>Скопируйте ключ сейчас. Повторно он не показывается.</p>
            <code>{issued.api_key}</code>
            <p>MCP: {issued.mcp_path}</p>
            <p>ChatGPT Actions: {issued.openapi_path}</p>
            <p>Заголовок: Authorization: Bearer и этот ключ.</p>
          </div>
        )}
      </Modal>

      <Modal
        open={journalFor !== null}
        title={journalFor ? `Журнал · ${journalFor.name}` : "Журнал"}
        onClose={() => setJournalFor(null)}
        wide
      >
        <DataTable
          storageKey="external-agent-calls"
          rows={calls}
          rowKey={(row) => row.id}
          columns={[
            { key: "created_at", title: "Когда", width: 200, getValue: (row) => row.created_at || "" },
            { key: "tool", title: "Функция", width: 180 },
            {
              key: "filters",
              title: "Фильтры",
              width: 320,
              getValue: (row) => JSON.stringify(row.filters),
            },
          ]}
        />
      </Modal>
    </>
  );
}
