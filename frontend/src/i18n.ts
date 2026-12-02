// Язык интерфейса: русский или английский. Ключ перевода — русская строка, перевод — в i18n/en.json.
import en from "./i18n/en.json";

export type Lang = "ru" | "en";

function detect(): Lang {
  try {
    const saved = localStorage.getItem("hub_lang");
    if (saved === "ru" || saved === "en") return saved;
  } catch { /* приватный режим */ }
  return (navigator.language || "").toLowerCase().startsWith("ru") ? "ru" : "en";
}

export const lang: Lang = detect();
export const locale = lang === "en" ? "en-GB" : "ru-RU";

function remember(l: Lang) {
  // сервер отвечает на том же языке: cookie уходит и с запросами API, и со ссылками на выгрузки
  document.cookie = `hub_lang=${l}; path=/; max-age=31536000; SameSite=Lax`;
}

try {
  remember(lang);
  document.documentElement.lang = lang;
} catch { /* нет document */ }

const dict: Record<string, string> = lang === "en" ? (en as Record<string, string>) : {};

/** Перевод строки; {0}, {1}… — подстановки по порядку. */
export function tr(s: string, ...args: unknown[]): string {
  const r = dict[s] || s;
  return args.length ? r.replace(/\{(\d+)\}/g, (_, i) => String(args[Number(i)] ?? "")) : r;
}

export function setLang(l: Lang) {
  try { localStorage.setItem("hub_lang", l); } catch { /* ignore */ }
  remember(l);
  location.reload();
}
