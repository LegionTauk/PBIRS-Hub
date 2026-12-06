import { tr } from "../i18n";
import { ServerTag } from "../ServerTag";
import { useServers } from "../servers";
import { useEffect, useState } from "react";
import { api, del, fmtDate, post } from "../api";
import { useMe } from "../App";
import { useApi } from "../hooks";

function Grants() {
  const me = useMe();
  const { data, reload } = useApi("/api/admin/grants");
  const [q, setQ] = useState("");
  const [found, setFound] = useState<any>(null);
  const [picked, setPicked] = useState<{ principal: string; label: string } | null>(null);
  const [scopes, setScopes] = useState("");
  const [toolkit, setToolkit] = useState(true);
  const [note, setNote] = useState("");
  const [preview, setPreview] = useState<any>(null);
  const [err, setErr] = useState<string | null>(null);

  useEffect(() => {
    if (q.length < 2) return setFound(null);
    const t = setTimeout(() => api(`/api/admin/directory/search?q=${encodeURIComponent(q)}`).then(setFound), 250);
    return () => clearTimeout(t);
  }, [q]);

  async function save() {
    if (!picked) return;
    setErr(null);
    try {
      await post("/api/admin/grants", {
        principal: picked.principal, principal_label: picked.label, toolkit, note,
        scope_paths: scopes.split(/[\n,;]/).map((s) => s.trim()).filter(Boolean),
      });
      setPicked(null); setScopes(""); setNote(""); setQ("");
      reload();
    } catch (e: any) { setErr(e.message); }
  }

  async function check(principal: string) {
    if (!principal.startsWith("user:")) return;
    setPreview(await api(`/api/admin/preview?user_guid=${encodeURIComponent(principal.slice(5))}`));
  }

  return (
    <div className="card">
      <h3>{tr("Доступ аналитиков")}</h3>
      <p className="muted small">
        {tr("Аналитик видит только отчёты из папок, на которые у него (или его группы AD) есть права в PBIRS. Ограничение по папкам ниже сужает видимость ещё сильнее.")}
      </p>
      {me.roles!.admin && (
        <div className="fields">
          <label className="field">
          <span className="field-label">{tr("Кому")}</span>
          <div className="picker">
            <input placeholder={tr("Сотрудник или группа AD")} value={picked ? picked.label : q}
              onChange={(e) => { setPicked(null); setQ(e.target.value); }} />
            {!picked && found && (
              <div className="dropdown">
                {[...found.users, ...found.groups].map((x: any) => (
                  <div key={x.principal} onClick={() => setPicked({ principal: x.principal, label: x.label })}>
                    {x.principal.startsWith("group:") ? "👥 " : "👤 "}{x.label}
                  </div>
                ))}
                {!found.users.length && !found.groups.length && <div className="muted">{tr("Не найдено в зеркале AD")}</div>}
              </div>
            )}
          </div>
          </label>
          <label className="field grow">
            <span className="field-label">{tr("Папки")}</span>
            <input placeholder={tr("Папки через запятую (пусто = все, где есть права в PBIRS)")} value={scopes}
              onChange={(e) => setScopes(e.target.value)} />
          </label>
          <label className="field">
            <span className="field-label">{tr("Комментарий")}</span>
            <input placeholder={tr("Например, номер заявки")} value={note} onChange={(e) => setNote(e.target.value)} />
          </label>
          <div className="actions">
            <label className="check"><input type="checkbox" checked={toolkit} onChange={(e) => setToolkit(e.target.checked)} />{tr("набор .pbix и LLM")}</label>
            <button className="button primary" disabled={!picked} onClick={save}>{tr("Выдать")}</button>
          </div>
        </div>
      )}
      {err && <div className="banner error">{err}</div>}
      <table className="small">
        <thead><tr><th>{tr("Кому")}</th><th>{tr("Папки")}</th><th>.pbix/LLM</th><th>{tr("Комментарий")}</th><th>{tr("Выдал")}</th><th></th></tr></thead>
        <tbody>
          {data?.items.map((g: any) => (
            <tr key={g.id}>
              <td>{g.principal.startsWith("group:") ? "👥 " : "👤 "}{g.label}</td>
              <td>{g.scope_paths.length ? g.scope_paths.join(", ") : <span className="muted">{tr("все по правам PBIRS")}</span>}</td>
              <td>{g.toolkit ? tr("да") : tr("нет")}</td>
              <td>{g.note}</td>
              <td>{g.created_by} · {fmtDate(g.created_at)}</td>
              <td className="nowrap">
                {g.principal.startsWith("user:") && <button className="link" onClick={() => check(g.principal)}>{tr("что видит")}</button>}
                {me.roles!.admin && <button className="link danger" onClick={() => del(`/api/admin/grants/${g.id}`).then(reload)}>{tr("отозвать")}</button>}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      {preview && (
        <div className="banner">
          <b>{preview.user}</b>: {preview.sees_everything ? tr("видит всё") : tr("видит {0} элементов", preview.visible_count)}
          {preview.sample?.length ? <div className="small mono">{preview.sample.slice(0, 15).join("  ·  ")}</div> : null}
          <button className="link" onClick={() => setPreview(null)}>{tr("закрыть")}</button>
        </div>
      )}
    </div>
  );
}

function Agents() {
  const me = useMe();
  const { data, reload } = useApi("/api/admin/agents");
  const servers = useServers();
  const [host, setHost] = useState("");
  const [server, setServer] = useState("default");
  const [token, setToken] = useState<string | null>(null);
  async function create() {
    const r = await post("/api/admin/agents", { host, server });
    setToken(r.token); setHost(""); reload();
  }
  return (
    <div className="card">
      <h3>{tr("Агенты на серверах PBIRS")}</h3>
      {me.roles!.admin && (
        <div className="fields">
          <label className="field">
            <span className="field-label">{tr("Имя Windows-сервера")}</span>
            <input placeholder={tr("Имя сервера (как в $env:COMPUTERNAME)")} value={host} onChange={(e) => setHost(e.target.value)} />
          </label>
          {servers.items.length > 1 && (
            <label className="field">
              <span className="field-label">{tr("Сервер PBIRS, на котором стоит агент")}</span>
              <select value={server} onChange={(e) => setServer(e.target.value)}>
                {servers.items.map((s) => <option key={s.id} value={s.id}>{s.name}</option>)}
              </select>
            </label>
          )}
          <button className="button primary" disabled={!host} onClick={create}>{tr("Выпустить токен")}</button>
        </div>
      )}
      {token && (
        <div className="banner warn">
          {tr("Токен показывается один раз:")}{" "}<code className="mono">{token}</code>
          <div>{tr("Установка агента на сервере PBIRS (от администратора):")}</div>
          <code className="mono">msiexec /i pbirs-hub-agent.msi /qn HUBURL={window.location.origin} TOKEN={token}</code>
          <div className="muted">{tr("Или запустите MSI и введите адрес и токен в мастере. MSI есть в каждом релизе на GitHub.")}</div>
        </div>
      )}
      <table className="small">
        <thead><tr><th>{tr("Сервер")}</th><th>{tr("Токен")}</th><th>{tr("Последние данные")}</th><th>{tr("Истекает")}</th><th></th></tr></thead>
        <tbody>
          {data?.items.map((a: any) => (
            <tr key={a.id} className={a.revoked ? "muted" : ""}>
              <td><ServerTag id={a.server} />{a.host}</td><td className="mono">{a.prefix}…</td><td>{fmtDate(a.last_used_at)}</td><td>{fmtDate(a.expires_at)}</td>
              <td>{!a.revoked && me.roles!.admin && <button className="link danger" onClick={() => del(`/api/admin/agents/${a.id}`).then(reload)}>{tr("отозвать")}</button>}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function Sync() {
  const me = useMe();
  const { data, reload } = useApi("/api/admin/sync-runs");
  const [busy, setBusy] = useState("");
  async function run(kind: string) {
    setBusy(kind);
    try { await post(`/api/admin/sync/${kind}`); } finally { setBusy(""); reload(); }
  }
  return (
    <div className="card">
      <div className="row between">
        <h3>{tr("Синхронизация")}</h3>
        {me.roles!.admin && (
          <div className="row">
            <button className="button" disabled={!!busy} onClick={() => run("catalog")}>{busy === "catalog" ? "…" : tr("Каталог PBIRS")}</button>
            <button className="button" disabled={!!busy} onClick={() => run("ad")}>{busy === "ad" ? "…" : "Active Directory"}</button>
          </div>
        )}
      </div>
      <table className="small">
        <thead><tr><th>{tr("Что")}</th><th>{tr("Начало")}</th><th>{tr("Итог")}</th></tr></thead>
        <tbody>
          {data?.items.slice(0, 10).map((r: any, i: number) => (
            <tr key={i}>
              <td>{r.kind === "ad" ? "AD" : tr("Каталог")}</td><td>{fmtDate(r.started_at)}</td>
              <td className={r.ok ? "" : "bad-text"}>{r.ok ? JSON.stringify(r.stats) : r.error}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function Audit() {
  const { data } = useApi("/api/admin/audit?limit=100");
  const [chain, setChain] = useState<any>(null);
  const llm = useApi("/api/admin/llm-usage");
  return (
    <div className="grid2">
      <div className="card scroll">
        <div className="row between">
          <h3>{tr("Журнал аудита")}</h3>
          <div className="row">
            <button className="button" onClick={async () => setChain(await api("/api/admin/audit/verify"))}>{tr("Проверить цепочку")}</button>
            <a className="button" href="/api/admin/audit.csv?days=90">{tr("CSV за 90 дней")}</a>
          </div>
        </div>
        {chain && <div className={`banner ${chain.ok ? "good" : "error"}`}>{chain.ok ? tr("Цепочка цела: {0} записей", chain.checked) : tr("Цепочка нарушена на записи #{0}", chain.broken_id)}</div>}
        <table className="small">
          <thead><tr><th>{tr("Время")}</th><th>{tr("Кто")}</th><th>{tr("Действие")}</th><th>{tr("Объект")}</th></tr></thead>
          <tbody>
            {data?.items.map((a: any, i: number) => (
              <tr key={i} title={JSON.stringify(a.details)}><td>{fmtDate(a.ts)}</td><td>{a.actor}</td><td>{a.action}</td><td>{a.target}</td></tr>
            ))}
          </tbody>
        </table>
      </div>
      <div className="card scroll">
        <h3>{tr("LLM‑шлюз за 30 дней")}</h3>
        <table className="small">
          <thead><tr><th>{tr("Пользователь")}</th><th>{tr("Модель")}</th><th className="num">{tr("Запросы")}</th><th className="num">{tr("Токены")}</th></tr></thead>
          <tbody>
            {llm.data?.items.map((u: any, i: number) => (
              <tr key={i}><td>{u.user}</td><td>{u.model}</td><td className="num">{u.requests}</td><td className="num">{u.prompt_tokens + u.completion_tokens}</td></tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}

export default function Admin() {
  return (
    <>
      <h1>{tr("Администрирование")}</h1>
      <Grants />
      <Agents />
      <Sync />
      <Audit />
    </>
  );
}
