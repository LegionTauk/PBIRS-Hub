import { tr } from "../i18n";
import { useState } from "react";
import { del, fmtDate, post } from "../api";
import { useApi } from "../hooks";

export default function Toolkit() {
  const tokens = useApi("/api/toolkit/tokens");
  const config = useApi("/api/toolkit/config");
  const [name, setName] = useState("");
  const [token, setToken] = useState<string | null>(null);

  async function create() {
    const r = await post("/api/toolkit/tokens", { name, days: 90 });
    setToken(r.token); setName(""); tokens.reload();
  }

  const cfg = config.data ? JSON.stringify(
    { ...config.data, Llm: { ...config.data.Llm, ApiKey: token || config.data.Llm.ApiKey } }, null, 2) : "";

  return (
    <>
      <h1>{tr("Набор для работы с открытым .pbix")}</h1>
      <div className="card">
        <h3>{tr("Как это работает")}</h3>
        <ol>
          <li>{tr("Откройте отчёт в Power BI Desktop (для Report Server).")}</li>
          <li>{tr("Запустите")}{" "}<code>pbix-toolkit list</code>{" "}{tr("— он найдёт открытые модели.")}</li>
          <li>
            {tr("Подключите LLM:")}{" "}<code>pbix-toolkit chat</code>{" "}{tr("(встроенный чат через OpenAI‑совместимый API) или")}{" "}<code>pbix-toolkit mcp</code>{" "}{tr("(MCP‑сервер для Claude Desktop, VS Code, Cursor и других клиентов).")}
          </li>
          <li>{tr("Просите: «найди медленные меры», «почему визуал продаж грузится 20 секунд», «предложи меру YoY для выручки», «проверь модель по best practices».")}</li>
          <li>{tr("Изменения мер включаются флагом")}{" "}<code>--allow-write</code>{tr("; сохраняете файл вы сами (Ctrl+S).")}</li>
        </ol>
      </div>
      <div className="card">
        <h3>{tr("Личные токены")}</h3>
        <p className="muted small">{tr("Токен нужен pbix-toolkit для LLM‑шлюза хаба. Ключ провайдера LLM остаётся на сервере, запросы попадают в аудит.")}</p>
        <div className="form inline">
          <input placeholder={tr("Название (например, рабочий ноутбук)")} value={name} onChange={(e) => setName(e.target.value)} />
          <button className="button primary" disabled={!name} onClick={create}>{tr("Создать токен на 90 дней")}</button>
        </div>
        {token && <div className="banner warn">{tr("Скопируйте токен, он показывается один раз:")}{" "}<code className="mono">{token}</code></div>}
        <table className="small">
          <thead><tr><th>{tr("Название")}</th><th>{tr("Токен")}</th><th>{tr("Создан")}</th><th>{tr("Использован")}</th><th>{tr("Истекает")}</th><th></th></tr></thead>
          <tbody>
            {tokens.data?.items.map((t: any) => (
              <tr key={t.id} className={t.revoked ? "muted" : ""}>
                <td>{t.name}</td><td className="mono">{t.prefix}…</td><td>{fmtDate(t.created_at)}</td>
                <td>{fmtDate(t.last_used_at)}</td><td>{fmtDate(t.expires_at)}</td>
                <td>{!t.revoked && <button className="link danger" onClick={() => del(`/api/toolkit/tokens/${t.id}`).then(tokens.reload)}>{tr("отозвать")}</button>}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <div className="card">
        <h3>pbix-toolkit.json</h3>
        <p className="muted small">{tr("Положите файл рядом с pbix-toolkit.exe или в")}{" "}<code>%APPDATA%\pbix-toolkit\</code>.</p>
        <pre className="code">{cfg}</pre>
        <button className="button" onClick={() => navigator.clipboard.writeText(cfg)}>{tr("Скопировать")}</button>
      </div>
    </>
  );
}
