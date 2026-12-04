// Несколько серверов PBIRS: выбранный сервер (пусто — все) хранится в браузере и добавляется к запросам API.
import { createContext, useContext } from "react";

export interface ServerSummary {
  id: string;
  name: string;
  default: boolean;
  enabled: boolean;
  status: string;
  [k: string]: any;
}

export interface ServersInfo {
  items: ServerSummary[];
  multi: boolean;
  reload: () => void;
}

export const ServersContext = createContext<ServersInfo>({ items: [], multi: false, reload: () => {} });
export const useServers = () => useContext(ServersContext);

const KEY = "hub_server";

export function selectedServer(): string {
  try {
    return localStorage.getItem(KEY) || "";
  } catch {
    return "";
  }
}

export function setSelectedServer(id: string) {
  try {
    if (id) localStorage.setItem(KEY, id);
    else localStorage.removeItem(KEY);
  } catch { /* приватный режим */ }
}

// Эти разделы API не зависят от выбранного сервера
const GLOBAL = ["/api/admin", "/api/settings", "/api/toolkit", "/api/agent", "/api/servers", "/api/photos"];

/** Добавить ?server= к запросу мониторинга, если в интерфейсе выбран один сервер. Явный server= не трогаем. */
export function withServer(path: string): string {
  const sid = selectedServer();
  if (!sid || !path.startsWith("/api/") || GLOBAL.some((g) => path.startsWith(g))) return path;
  if (/[?&]server=/.test(path)) return path;
  return path + (path.includes("?") ? "&" : "?") + `server=${encodeURIComponent(sid)}`;
}

/** Имя сервера по id (для подписей в таблицах). */
export function serverName(items: ServerSummary[], id: string | undefined): string {
  if (!id) return "";
  return items.find((s) => s.id === id)?.name || id;
}

/** Ссылка на страницу отчёта: отчёт определяется сервером и путём. */
export function reportLink(path: string, server?: string, extra = ""): string {
  return `/reports/detail?path=${encodeURIComponent(path)}${server ? `&server=${encodeURIComponent(server)}` : ""}${extra ? `&${extra}` : ""}`;
}
