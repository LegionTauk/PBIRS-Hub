import { locale, tr } from "./i18n";
import { withServer } from "./servers";
export class ApiError extends Error {
  constructor(public status: number, message: string) {
    super(message);
  }
}

export async function api<T = any>(path: string, init: RequestInit = {}): Promise<T> {
  const res = await fetch(withServer(path), {
    credentials: "same-origin",
    ...init,
    headers: { "Content-Type": "application/json", ...(init.headers || {}) },
  });
  if (res.status === 401 && !path.startsWith("/auth/")) {
    window.location.href = `/auth/login?next=${encodeURIComponent(location.pathname + location.search)}`;
    throw new ApiError(401, "not authenticated");
  }
  const text = await res.text();
  let data: any = null;
  if (text) {
    try {
      data = JSON.parse(text);
    } catch {
      // не JSON: страница ошибки прокси или «Internal Server Error» текстом
      if (res.ok) throw new ApiError(res.status, tr("Сервер вернул неожиданный ответ. Обновите страницу."));
    }
  }
  if (!res.ok) throw new ApiError(res.status, errorText(res.status, data?.detail, res.headers.get("X-Request-ID")));
  return data as T;
}

const STATUS_TEXT: Record<number, string> = {
  400: tr("Запрос не принят"),
  403: tr("Нет доступа"),
  404: tr("Не найдено"),
  413: tr("Слишком большой файл"),
  429: tr("Слишком много запросов, попробуйте позже"),
  500: tr("Внутренняя ошибка сервера"),
  502: tr("Сервер хаба недоступен (502)"),
  503: tr("Сервис временно недоступен"),
  504: tr("Сервер не ответил вовремя (504)"),
};

function errorText(status: number, detail: unknown, rid: string | null): string {
  if (typeof detail === "string" && detail) return detail;
  if (Array.isArray(detail)) return detail.map((d: any) => d?.msg || JSON.stringify(d)).join("; ");
  if (detail && typeof detail === "object") return (detail as any).message || JSON.stringify(detail);
  const base = STATUS_TEXT[status] || tr("Ошибка {0}", status);
  return rid ? tr("{0}. Номер запроса для администратора: {1}", base, rid) : base;
}

export const post = <T = any>(path: string, body?: unknown) =>
  api<T>(path, { method: "POST", body: body === undefined ? undefined : JSON.stringify(body) });
export const put = <T = any>(path: string, body: unknown) => api<T>(path, { method: "PUT", body: JSON.stringify(body) });
export const patch = <T = any>(path: string, body: unknown) =>
  api<T>(path, { method: "PATCH", body: JSON.stringify(body) });
export const del = <T = any>(path: string) => api<T>(path, { method: "DELETE" });

export interface Me {
  authenticated: boolean;
  methods: { local: boolean; oidc: boolean; password: boolean; oidc_label?: string; ldap_label?: string; domain?: string;
    demo?: { login: string; password: string } };
  photo?: { url: string; source: string; updated_at: string };
  sub?: string;
  username?: string;
  display_name?: string;
  auth_method?: string;
  mfa?: boolean;
  local?: boolean;
  must_change_password?: boolean;
  admin_needs_mfa?: boolean;
  roles?: { admin: boolean; auditor: boolean; analyst: boolean; toolkit: boolean };
  scopes?: string[][];
}

export function fmtDate(v?: string | null): string {
  if (!v) return "—";
  return new Date(v).toLocaleString(locale, { dateStyle: "short", timeStyle: "short" });
}

export function fmtMs(ms?: number): string {
  if (!ms) return "—";
  return ms < 1000 ? tr("{0} мс", ms) : tr("{0} с", (ms / 1000).toFixed(1));
}
