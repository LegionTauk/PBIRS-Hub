import { lang, setLang } from "./i18n";

/** RU / EN: выбор сохраняется в браузере, страница перезагружается. */
export function LangSwitch() {
  return (
    <span className="lang-switch small">
      {(["ru", "en"] as const).map((l) => (
        <button key={l} className={`link ${l === lang ? "strong" : "muted"}`} disabled={l === lang} onClick={() => setLang(l)}>
          {l.toUpperCase()}
        </button>
      ))}
    </span>
  );
}
