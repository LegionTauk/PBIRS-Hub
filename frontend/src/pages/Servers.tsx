import { tr } from "../i18n";
import { useState } from "react";
import { useNavigate } from "react-router-dom";
import { fmtDate, fmtMs, post, put } from "../api";
import { useApi } from "../hooks";
import { useMe } from "../App";
import { selectedServer, setSelectedServer, useServers } from "../servers";

const STATUS: Record<string, [string, string]> = {
  ok: ["good", tr("работает")],
  warn: ["warn", tr("есть замечания")],
  bad: ["bad", tr("проблемы")],
  off: ["", tr("сбор выключен")],
  unknown: ["", tr("нет данных")],
};

function ServerCard({ s, auditor }: { s: any; auditor: boolean }) {
  const nav = useNavigate();
  const [tone, label] = STATUS[s.status] || ["", s.status];
  function open(to: string) {
    setSelectedServer(s.id);
    nav(to);
    location.reload();
  }
  return (
    <div className={`server-card ${s.status}`}>
      <div className="row between" style={{ marginBottom: 0 }}>
        <h3>{s.name}</h3>
        <span className={`pill ${tone}`}>{label}</span>
      </div>
      {auditor && s.url && <div className="muted small mono">{s.url}{s.default ? ` · ${tr("основной")}` : ""}</div>}
      <div className="kv">
        <div><b>{s.reports}</b><span>{tr("отчётов")}</span></div>
        <div><b>{s.views}</b><span>{tr("просмотров")}</span></div>
        <div><b>{s.users}</b><span>{tr("пользователей")}</span></div>
        <div><b className={s.error_rate >= 5 ? "bad-text" : ""}>{s.views ? `${s.error_rate}%` : "—"}</b><span>{tr("доля ошибок")}</span></div>
        <div><b>{fmtMs(s.avg_ms)}</b><span>{tr("среднее время")}</span></div>
        <div><b className={s.open_alerts ? "warn-text" : ""}>{s.open_alerts}</b><span>{tr("оповещений")}</span></div>
      </div>
      <div className="row wrap" style={{ marginBottom: 0 }}>
        {s.refresh_failed > 0 && <span className="pill bad">{tr("упавших обновлений: {0}", s.refresh_failed)}</span>}
        {s.subscriptions_failed > 0 && <span className="pill bad">{tr("упавших подписок: {0}", s.subscriptions_failed)}</span>}
        {auditor && Object.entries(s.probes || {}).map(([k, v]: any) => (
          <span key={k} className={`pill ${v.ok ? "good" : "bad"}`} title={v.error || fmtDate(v.ts)}>
            {k}: {v.ok ? tr("{0} мс", v.latency_ms) : tr("недоступен")}
          </span>
        ))}
        {auditor && s.availability != null && (
          <span className={`pill ${s.availability >= 99 ? "good" : "warn"}`} title={tr("Доля успешных проверок API за период")}>
            {tr("доступность {0}%", s.availability)}
          </span>
        )}
        {auditor && s.services_down > 0 && <span className="pill bad">{tr("служб остановлено: {0}", s.services_down)}</span>}
        {auditor && s.collectors_failing?.length > 0 && (
          <span className="pill warn" title={s.collectors_failing.join(", ")}>{tr("сборщики с ошибкой: {0}", s.collectors_failing.length)}</span>
        )}
      </div>
      {auditor && (
        <div className="small">
          {s.agents?.length ? s.agents.map((a: any) => (
            <div key={a.host} className={a.online ? "" : "warn-text"}>
              {tr("Агент")} {a.host}: {a.online ? tr("на связи") : tr("молчит с {0}", fmtDate(a.last_seen))}
              {a.cpu_percent != null && ` · CPU ${a.cpu_percent}%`}
              {a.memory_used_percent != null && ` · ${tr("память")} ${a.memory_used_percent}%`}
            </div>
          )) : <span className="muted">{tr("Агент не установлен: нет метрик и журналов сервера")}</span>}
        </div>
      )}
      <div className="row" style={{ marginTop: "auto" }}>
        <button className="button" onClick={() => open("/")}>{tr("Обзор сервера")}</button>
        <button className="link" onClick={() => open("/reports")}>{tr("Отчёты")}</button>
        {auditor && <button className="link" onClick={() => open("/server")}>{tr("Метрики")}</button>}
      </div>
    </div>
  );
}

const EMPTY = { id: "", name: "", url: "https://", auth: "kerberos", username: "", password: "", sql_dsn: "", enabled: true };
const MASK = "••••••••";

function ServerForm({ initial, onDone }: { initial: any | null; onDone: () => void }) {
  const editing = !!initial;
  const [f, setF] = useState<any>(initial ? { ...initial, password: initial.has_password ? MASK : "", sql_dsn: initial.has_sql ? MASK : "" } : EMPTY);
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false);
  const [test, setTest] = useState<any>(null);
  const set = (k: string, v: any) => setF({ ...f, [k]: v });

  async function save() {
    setBusy(true); setErr("");
    try {
      if (editing) await put(`/api/admin/servers/${initial.id}`, f);
      else await post("/api/admin/servers", f);
      onDone();
    } catch (e: any) { setErr(e.message); } finally { setBusy(false); }
  }
  async function check(kind: string) {
    setTest({ kind, loading: true });
    try { setTest({ kind, ...(await post("/api/admin/servers/test", { ...f, kind })) }); }
    catch (e: any) { setTest({ kind, ok: false, steps: [{ step: tr("Проверка"), ok: false, detail: e.message }] }); }
  }
  return (
    <div className="card">
      <h3>{editing ? tr("Сервер «{0}»", initial.name) : tr("Новый сервер PBIRS")}</h3>
      <div className="settings-grid">
        <label className="setting"><span className="setting-label">{tr("Id (латиница, цифры, дефис)")}</span><input value={f.id} disabled={editing} placeholder="branch-spb" onChange={(e) => set("id", e.target.value)} /></label>
        <label className="setting"><span className="setting-label">{tr("Название")}</span><input value={f.name} placeholder={tr("Филиал Санкт-Петербург")} onChange={(e) => set("name", e.target.value)} /></label>
        <label className="setting"><span className="setting-label">{tr("Адрес PBIRS (без /reports)")}</span><input value={f.url} onChange={(e) => set("url", e.target.value)} /></label>
        <label className="setting"><span className="setting-label">{tr("Аутентификация")}</span>
          <select value={f.auth} onChange={(e) => set("auth", e.target.value)}>
            <option value="kerberos">Kerberos</option><option value="ntlm">NTLM</option><option value="none">{tr("без аутентификации")}</option>
          </select>
        </label>
        {f.auth === "ntlm" && (
          <>
            <label className="setting"><span className="setting-label">{tr("Учётка для NTLM")}</span><input value={f.username} placeholder="CORP\svc-pbirs-hub" onChange={(e) => set("username", e.target.value)} /></label>
            <label className="setting"><span className="setting-label">{tr("Пароль для NTLM")}</span><input type="password" value={f.password} onChange={(e) => set("password", e.target.value)} /></label>
          </>
        )}
        <label className="setting wide"><span className="setting-label">{tr("Строка подключения к ReportServer")}</span>
          <input type="password" value={f.sql_dsn} placeholder="DRIVER={ODBC Driver 18 for SQL Server};SERVER=…;DATABASE=ReportServer;UID=…;PWD=…;Encrypt=yes" onChange={(e) => set("sql_dsn", e.target.value)} />
          <span className="setting-hint">{tr("Без неё каталог и права читаются через REST API, но журнала просмотров (ExecutionLog3) не будет.")}</span>
        </label>
        <label className="setting bool">
          <span className="setting-label">{tr("Сбор данных")}</span>
          <span className="bool-row"><input type="checkbox" checked={f.enabled} onChange={(e) => set("enabled", e.target.checked)} /><span className="bool-text">{tr("Собирать данные с этого сервера")}</span></span>
        </label>
      </div>
      {err && <div className="banner error">{err}</div>}
      {test && (
        <div className="card">
          {test.loading ? <span className="muted">{tr("Проверяю…")}</span> : test.steps?.map((st: any, i: number) => (
            <div key={i} className="status-row">
              <span className={st.ok ? (st.warn ? "warn-text" : "good-text") : "bad-text"}>{st.ok ? "✓" : "✕"}</span>
              <b>{st.step}</b><span className="muted">{st.detail}</span>
            </div>
          ))}
        </div>
      )}
      <div className="form-actions">
        <button className="button" onClick={() => check("pbirs")}>{tr("Проверить REST API")}</button>
        <button className="button" onClick={() => check("sql")}>{tr("Проверить SQL")}</button>
        <span className="spacer" />
        <button className="button" onClick={onDone}>{tr("Отмена")}</button>
        <button className="button primary" disabled={busy || !f.name || !f.url || (!editing && !f.id)} onClick={save}>{tr("Сохранить")}</button>
      </div>
    </div>
  );
}

function ManageServers({ onChange }: { onChange: () => void }) {
  const me = useMe();
  const { data, reload } = useApi("/api/admin/servers");
  const [edit, setEdit] = useState<any | null | undefined>(undefined);  // undefined — форма закрыта, null — новый
  const [delState, setDel] = useState<{ id: string; purge: boolean } | null>(null);
  const [err, setErr] = useState("");
  const admin = me.roles!.admin;

  function done() { setEdit(undefined); reload(); onChange(); }
  async function remove() {
    if (!delState) return;
    try {
      await post(`/api/admin/servers/${delState.id}/delete`, { purge: delState.purge });
      if (selectedServer() === delState.id) setSelectedServer("");
      setDel(null); done();
    } catch (e: any) { setErr(e.message); }
  }
  return (
    <>
      <div className="card">
        <div className="row between">
          <h3>{tr("Управление серверами")}</h3>
          {admin && edit === undefined && <button className="button primary" onClick={() => setEdit(null)}>{tr("Добавить сервер")}</button>}
        </div>
        <p className="muted small">
          {tr("Основной сервер настраивается в «Настройки → Power BI Report Server». Дополнительные серверы собираются тем же worker по тем же интервалам; Kerberos использует общий keytab хаба. Агент на каждом сервере выпускается в «Администрирование → Агенты» с выбором сервера.")}
        </p>
        {err && <div className="banner error">{err}</div>}
        <table className="small">
          <thead><tr><th>{tr("Название")}</th><th>Id</th><th>{tr("Адрес")}</th><th>{tr("Вход")}</th><th>SQL</th><th>{tr("Сбор")}</th><th></th></tr></thead>
          <tbody>
            {data?.items.map((s: any) => (
              <tr key={s.id}>
                <td>{s.name}{s.default && <span className="muted"> · {tr("основной")}</span>}</td>
                <td className="mono">{s.id}</td>
                <td className="mono">{s.url}</td>
                <td>{s.auth}</td>
                <td>{s.has_sql ? "✓" : <span className="warn-text" title={tr("Нет журнала просмотров")}>—</span>}</td>
                <td className={s.enabled ? "good-text" : "muted"}>{s.enabled ? tr("включён") : tr("выключен")}</td>
                <td className="nowrap">
                  {admin && !s.default && <button className="link" onClick={() => setEdit(s)}>{tr("изменить")}</button>}{" "}
                  {admin && !s.default && <button className="link danger" onClick={() => setDel({ id: s.id, purge: false })}>{tr("удалить")}</button>}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
        {delState && (
          <div className="banner warn">
            <div>{tr("Удалить сервер «{0}»? Его агенты будут отозваны.", delState.id)}</div>
            <label className="check" style={{ margin: "8px 0" }}><input type="checkbox" checked={delState.purge} onChange={(e) => setDel({ ...delState, purge: e.target.checked })} /> {tr("Удалить и собранные данные (просмотры, каталог, журналы, метрики)")}</label>
            <div className="row">
              <button className="button danger" onClick={remove}>{tr("Удалить")}</button>
              <button className="link" onClick={() => setDel(null)}>{tr("Отмена")}</button>
            </div>
          </div>
        )}
      </div>
      {edit !== undefined && <ServerForm key={edit?.id || "new"} initial={edit} onDone={done} />}
    </>
  );
}

export default function Servers() {
  const me = useMe();
  const servers = useServers();
  const [hours, setHours] = useState(24);
  const { data, error, reload } = useApi(`/api/servers?hours=${hours}`);
  const auditor = me.roles!.auditor;
  const items: any[] = data?.items || [];
  const total = (k: string) => items.reduce((sum, s) => sum + (s[k] || 0), 0);
  const views = total("views"), errors = total("errors");
  return (
    <>
      <div className="row between">
        <h1>{tr("Серверы")}</h1>
        <select value={hours} onChange={(e) => setHours(Number(e.target.value))}>
          <option value={24}>{tr("24 часа")}</option>
          <option value={168}>{tr("7 дней")}</option>
          <option value={720}>{tr("30 дней")}</option>
        </select>
      </div>
      {error && <div className="banner error">{error}</div>}
      {data && (
        <>
          <div className="stats">
            <div className="stat"><div className="stat-value">{items.length}</div><div className="stat-label">{tr("серверов")}</div></div>
            <div className={`stat ${items.some((s) => s.status === "bad") ? "bad" : items.some((s) => s.status === "warn") ? "warn" : "good"}`}>
              <div className="stat-value">{items.filter((s) => s.status === "bad" || s.status === "warn").length}</div>
              <div className="stat-label">{tr("с проблемами или замечаниями")}</div>
            </div>
            <div className="stat"><div className="stat-value">{views}</div><div className="stat-label">{tr("просмотров всего")}</div></div>
            <div className={`stat ${errors ? "bad" : "good"}`}><div className="stat-value">{views ? `${Math.round((errors / views) * 1000) / 10}%` : "—"}</div><div className="stat-label">{tr("доля ошибок по всем серверам")}</div></div>
            <div className={`stat ${total("refresh_failed") ? "bad" : "good"}`}><div className="stat-value">{total("refresh_failed")}</div><div className="stat-label">{tr("упавших обновлений")}</div></div>
          </div>
          <div className="servers-grid">
            {items.map((s) => <ServerCard key={s.id} s={s} auditor={auditor} />)}
          </div>
          {items.length === 1 && <div className="banner">{tr("Пока подключён один сервер. Добавьте остальные серверы PBIRS — хаб будет следить за всеми сразу, а в меню появится выбор сервера.")}</div>}
        </>
      )}
      {auditor && <ManageServers onChange={() => { reload(); servers.reload(); }} />}
    </>
  );
}
