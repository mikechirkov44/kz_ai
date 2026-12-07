import { networkErrorMessage } from "./networkError";

export function resolveApiBaseUrl(raw: string | undefined, prod = false): string {
  if (prod && (raw === undefined || raw === "")) return "";
  if (raw === undefined) return "http://localhost:8000";
  return raw.replace(/\/$/, "");
}

const API_URL = import.meta.env.PROD
  ? String(import.meta.env.VITE_API_URL ?? "").replace(/\/$/, "")
  : resolveApiBaseUrl(import.meta.env.VITE_API_URL);

export type Tokens = {
  access_token: string;
  refresh_token: string;
  expires_in: number;
  must_change_password?: boolean;
};

export type Counterparty = {
  id: string;
  name: string;
  source_id: string;
  is_promo: boolean;
  work_type?: string | null;
  work_type_label?: string | null;
  work_type_percent?: number;
  shops?: string[];
  manager_id?: string | null;
  manager_name?: string | null;
};

export type Me = {
  id: string;
  email: string;
  role: string;
  region?: string | null;
  full_name?: string | null;
  active: boolean;
  password_changed_at?: string | null;
  must_change_password?: boolean;
};

export const ROLE_LABELS: Record<string, string> = {
  admin: "Админ",
  regional_director: "Рег. директор",
  manager: "Менеджер",
  analytic: "Аналитик",
};

export function canSeeAdmin(role?: string | null): boolean {
  return role === "admin";
}

export function canAssignManagers(role?: string | null): boolean {
  return role === "admin" || role === "regional_director";
}

let refreshPromise: Promise<boolean> | null = null;

function authHeaders(): HeadersInit {
  const token = localStorage.getItem("access_token");
  return token ? { Authorization: `Bearer ${token}` } : {};
}

export function clearSession() {
  localStorage.removeItem("access_token");
  localStorage.removeItem("refresh_token");
}

function redirectToLogin() {
  clearSession();
  if (!window.location.pathname.startsWith("/login")) {
    window.location.assign("/login");
  }
}

export const REPORT_TIMEOUT_MESSAGE = "Сервер не успел посчитать отчёт";
export const FILE_CHECK_TIMEOUT_MESSAGE = "Сервер не успел проверить файл";

export function fileCheckError(err: unknown, fallback: string): string {
  const message = err instanceof Error ? err.message : fallback;
  if (message === REPORT_TIMEOUT_MESSAGE) return FILE_CHECK_TIMEOUT_MESSAGE;
  return message;
}

export function parseError(text: string, status: number): string {
  try {
    const json = JSON.parse(text) as { detail?: unknown };
    const detail = json.detail;
    if (typeof detail === "string") {
      if (detail === "Invalid token" || detail === "Not authenticated" || detail === "User inactive") {
        return "Сессия истекла — войдите снова";
      }
      if (detail === "Account locked") return "Аккаунт временно заблокирован";
      return detail;
    }
    if (Array.isArray(detail)) {
      return detail.map((d) => (typeof d === "object" && d && "msg" in d ? String(d.msg) : String(d))).join("; ");
    }
  } catch {
    /* plain text */
  }
  if (status === 401) return "Сессия истекла — войдите снова";
  if (status === 429) return "Слишком много запросов, подождите минуту";
  if (status === 504 || /gateway time-out/i.test(text)) return REPORT_TIMEOUT_MESSAGE;
  if (text.trimStart().startsWith("<")) return `Ошибка ${status}`;
  return text || `Ошибка ${status}`;
}

async function tryRefresh(): Promise<boolean> {
  const refresh = localStorage.getItem("refresh_token");
  if (!refresh) return false;
  try {
    const res = await fetch(`${API_URL}/api/v1/auth/refresh`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ refresh_token: refresh }),
    });
    if (!res.ok) return false;
    const tokens = (await res.json()) as Tokens;
    localStorage.setItem("access_token", tokens.access_token);
    localStorage.setItem("refresh_token", tokens.refresh_token);
    return true;
  } catch {
    return false;
  }
}

async function refreshOnce(): Promise<boolean> {
  if (!refreshPromise) {
    refreshPromise = tryRefresh().finally(() => {
      refreshPromise = null;
    });
  }
  return refreshPromise;
}

async function request(path: string, init: RequestInit = {}, retried = false): Promise<Response> {
  const headers = new Headers(init.headers || {});
  const auth = authHeaders();
  Object.entries(auth).forEach(([k, v]) => headers.set(k, v as string));
  if (!(init.body instanceof FormData) && !headers.has("Content-Type") && init.body) {
    headers.set("Content-Type", "application/json");
  }
  try {
    const res = await fetch(`${API_URL}${path}`, { ...init, headers });
    if (res.status !== 401 || path.startsWith("/api/v1/auth/login") || path.startsWith("/api/v1/auth/refresh")) {
      return res;
    }
    if (retried) {
      redirectToLogin();
      return res;
    }
    const ok = await refreshOnce();
    if (!ok) {
      redirectToLogin();
      return res;
    }
    return request(path, init, true);
  } catch (err) {
    throw new Error(networkErrorMessage(err));
  }
}

export async function api<T>(path: string, init: RequestInit = {}): Promise<T> {
  const res = await request(path, init);
  if (!res.ok) {
    const text = await res.text();
    throw new Error(parseError(text, res.status));
  }
  if (res.status === 204) return undefined as T;
  return res.json() as Promise<T>;
}

/** Download binary (xlsx) with auth. */
export async function downloadFile(path: string, fallbackName = "export.xlsx"): Promise<void> {
  const res = await request(path);
  if (!res.ok) {
    const text = await res.text();
    throw new Error(parseError(text, res.status));
  }
  const disposition = res.headers.get("Content-Disposition") || "";
  const match = /filename="?([^";]+)"?/i.exec(disposition);
  const filename = match?.[1] || fallbackName;
  const blob = await res.blob();
  if (blob.size < 4) throw new Error("Пустой файл");
  const head = new Uint8Array(await blob.slice(0, 2).arrayBuffer());
  if (filename.endsWith(".xlsx") && !(head[0] === 0x50 && head[1] === 0x4b)) {
    throw new Error("Сервер вернул не Excel-файл — войдите снова и повторите");
  }
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(url);
}

export async function login(email: string, password: string): Promise<Tokens> {
  return api<Tokens>("/api/v1/auth/login", {
    method: "POST",
    body: JSON.stringify({ email, password }),
  });
}

export async function changePassword(currentPassword: string, newPassword: string): Promise<Me> {
  return api<Me>("/api/v1/auth/change-password", {
    method: "POST",
    body: JSON.stringify({ current_password: currentPassword, new_password: newPassword }),
  });
}

export function listCounterparties(params: {
  promo_only?: boolean;
  motivation_only?: boolean;
  source_id?: string;
  q?: string;
} = {}): Promise<Counterparty[]> {
  const sp = new URLSearchParams();
  if (params.promo_only) sp.set("promo_only", "true");
  if (params.motivation_only) sp.set("motivation_only", "true");
  if (params.source_id) sp.set("source_id", params.source_id);
  if (params.q) sp.set("q", params.q);
  const qs = sp.toString();
  return api<Counterparty[]>(`/api/v1/counterparties${qs ? `?${qs}` : ""}`);
}

export type ODataSourceOption = {
  source_id: string;
  label: string;
  enabled: boolean;
};

export type NomenclatureItem = {
  id: string;
  article?: string | null;
  barcode?: string | null;
  name?: string | null;
  source_id: string;
};

export function listNomenclature(params: { q?: string; pageSize?: number } = {}): Promise<NomenclatureItem[]> {
  const sp = new URLSearchParams({ page: "1", page_size: String(params.pageSize ?? 30) });
  if (params.q) sp.set("q", params.q);
  return api<{ items: NomenclatureItem[] }>(`/api/v1/catalogs/nomenclature?${sp}`).then((data) => data.items);
}

export function listODataSources(): Promise<ODataSourceOption[]> {
  return api<ODataSourceOption[]>("/api/v1/odata/sources");
}

export function formatMoney(value: number | string | null | undefined): string {
  const n = Number(value ?? 0);
  return n.toLocaleString("ru-RU", { maximumFractionDigits: 2 });
}

export function gradeClass(grade: string): string {
  if (grade.includes("Доп") || grade.includes("500 001") || grade.includes("от 500") || grade.includes("350 001")) {
    return "grade-high";
  }
  if (grade.includes("200 001") || grade.includes("100 001") || grade.includes("100–200") || grade.includes("100-200")) {
    return "grade-mid";
  }
  return "grade-low";
}

export { API_URL };
