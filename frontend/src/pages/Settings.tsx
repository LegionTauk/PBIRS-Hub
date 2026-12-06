import { locale, tr } from "../i18n";
import { useEffect, useMemo, useRef, useState } from "react";
import { ApiError, api, del, fmtDate, patch, post } from "../api";
import { useMe } from "../App";
import { useApi } from "../hooks";

const MASK = "••••••••";
type F = {
  key: string; label: string; kind: string; help: string; choices: string[]; value: any; source: string;
  locked: boolean; env_value?: any; updated_by?: string; updated_at?: string; min?: number; max?: number;
};
type Section = { id: string; title: string; group: string; fields: F[]; last_change?: { at: string; by: string; reason: string } };
type Step = { step: string; ok: boolean; warn?: boolean; detail: string; ms: number };
type CheckResult = { ok: boolean; steps: Step[]; preview?: string };
type Draft = Record<string, any>;

const SOURCE: Record<string, string> = { admin: tr("изменено в админке"), env: tr("из .env"), default: tr("по умолчанию") };

const TABS: { id: string; title: string; group: "identity" | "infra" }[] = [
  { id: "overview", title: tr("Обзор"), group: "identity" },
  { id: "oidc", title: "Keycloak", group: "identity" },
  { id: "ldap", title: "Active Directory", group: "identity" },
  { id: "roles", title: tr("Группы и роли"), group: "identity" },
  { id: "ca", title: tr("Сертификаты УЦ"), group: "identity" },
  { id: "local", title: tr("Локальные учётки"), group: "identity" },
  { id: "photos", title: tr("Фото сотрудников"), group: "identity" },
  { id: "check", title: tr("Проверка сотрудника"), group: "identity" },
  { id: "changes", title: tr("Журнал изменений"), group: "identity" },
  { id: "general", title: tr("Общее"), group: "infra" },
  { id: "pbirs", title: "Power BI Report Server", group: "infra" },
  { id: "alerts", title: tr("Оповещения"), group: "infra" },
  { id: "llm", title: tr("LLM‑шлюз"), group: "infra" },
];

function copy(text: string) {
  navigator.clipboard?.writeText(text).catch(() => undefined);
}

function download(name: string, text: string, type = "application/json") {
  const url = URL.createObjectURL(new Blob([text], { type }));
  const a = document.createElement("a");
  a.href = url; a.download = name; a.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

function CheckView({ r }: { r?: CheckResult | "busy" }) {
  if (!r) return null;
  if (r === "busy") return <div className="banner">{tr("Проверка…")}</div>;
  return (
    <div className={`banner ${r.ok ? "good" : "error"}`}>
      {r.steps.map((x, i) => (
        <div key={i} className="check-step">
          <span className={x.ok ? "good-text" : "bad-text"}>{x.ok ? "✓" : "✕"}</span> <b>{x.step}</b>
          {x.detail ? `: ${x.detail}` : ""} <span className="muted small">{x.ms}{" "}{tr("мс")}</span>
        </div>
      ))}
      {r.preview && <img className="photo-preview" src={r.preview} alt={tr("превью")} />}
    </div>
  );
}

function FieldInput({ f, value, onChange }: { f: F; value: any; onChange: (v: any) => void }) {
  const dis = f.locked;
  if (f.kind === "bool")
    return <input type="checkbox" disabled={dis} checked={!!value} onChange={(e) => onChange(e.target.checked)} />;
  if (f.kind === "choice")
    return (
      <select disabled={dis} value={value} onChange={(e) => onChange(e.target.value)}>
        {f.choices.map((c) => <option key={c}>{c}</option>)}
      </select>
    );
  if (["list", "servers", "hosts"].includes(f.kind))
    return <textarea disabled={dis} rows={3} value={Array.isArray(value) ? value.join("\n") : value}
      onChange={(e) => onChange(e.target.value)} />;
  if (f.kind === "secret")
    return <input type="password" disabled={dis} autoComplete="new-password" value={value === MASK ? "" : value}
      placeholder={f.value === MASK ? tr("задан — оставьте пустым, чтобы не менять") : tr("не задан")}
      onChange={(e) => onChange(e.target.value === "" && f.value === MASK ? MASK : e.target.value)} />;
  return <input disabled={dis} type={f.kind === "int" || f.kind === "float" ? "number" : "text"} value={value ?? ""}
    min={f.min ?? undefined} max={f.max ?? undefined} step={f.kind === "float" ? "0.1" : undefined}
    onChange={(e) => onChange(e.target.value)} />;
}

function Fields({ s, draft, setDraft, skip = [] }: { s: Section; draft: Draft; setDraft: (d: Draft) => void; skip?: string[] }) {
  return (
    <div className="settings-grid">
      {s.fields.filter((f) => !skip.includes(f.key)).map((f) => {
        const value = f.key in draft ? draft[f.key] : f.value;
        const wide = ["list", "servers", "hosts"].includes(f.kind);
        const input = <FieldInput f={f} value={value} onChange={(v) => setDraft({ ...draft, [f.key]: v })} />;
        return (
          <label key={f.key} className={`setting${f.kind === "bool" ? " bool" : ""}${wide ? " wide" : ""}`}>
            <span className="setting-label">
              {f.label}
              {f.source === "admin" ? (
                <span className="pill good small" title={`${f.updated_by ? tr("изменил {0} {1}", f.updated_by, fmtDate(f.updated_at)) : ""}${f.env_value !== null && f.env_value !== undefined ? tr("; в .env: {0}", JSON.stringify(f.env_value)) : ""}`}>
                  {SOURCE.admin}
                </span>
              ) : f.source !== "default" ? <span className="pill small muted-pill">{SOURCE[f.source]}</span> : null}
              {f.locked && <span className="pill small">{tr("заблокировано")}</span>}
              {f.key in draft && <span className="pill warn small">{tr("не сохранено")}</span>}
            </span>
            {f.kind === "bool"
              ? <span className="bool-row">{input}<span className="bool-text">{value ? tr("включено") : tr("выключено")}</span></span>
              : input}
            {f.help && <span className="setting-hint">{f.help}</span>}
          </label>
        );
      })}
    </div>
  );
}

function SectionHead({ s, onReset, children }: { s: Section; onReset: () => void; children?: any }) {
  const me = useMe();
  const hasAdmin = s.fields.some((f) => f.source === "admin");
  return (
    <div className="section-head">
      <div>
        <h2>{s.title}</h2>
        <div className="muted small">
          {s.last_change ? <>{tr("Последнее изменение:")}{" "}{fmtDate(s.last_change.at)}, {s.last_change.by} — «{s.last_change.reason}»</> : tr("Изменений из админки не было")}
        </div>
      </div>
      <div className="row wrap-right">
        {children}
        {me.roles!.admin && hasAdmin && <button className="button" onClick={onReset}>{tr("Сбросить к .env")}</button>}
      </div>
    </div>
  );
}

function useCheck(draft: Draft) {
  const [res, setRes] = useState<Record<string, CheckResult | "busy">>({});
  async function run(kind: string, extra: Record<string, string> = {}, key = kind) {
    setRes((r) => ({ ...r, [key]: "busy" }));
    try {
      setRes((r) => ({ ...r, [key]: undefined as any }));
      const out = await post<CheckResult>(`/api/admin/settings/test/${kind}`, { values: draft, ...extra });
      setRes((r) => ({ ...r, [key]: out }));
    } catch (e: any) {
      setRes((r) => ({ ...r, [key]: { ok: false, steps: [{ step: tr("Ошибка"), ok: false, detail: e.message, ms: 0 }] } }));
    }
  }
  return { res, run };
}

// ------------------------------------------------------------------ Обзор
function Overview({ go }: { go: (t: string) => void }) {
  const { data, reload, loading } = useApi<any>("/api/admin/identity/overview");
  const me = useMe();
  const [busy, setBusy] = useState(false);
  if (!data) return <div className="muted">{tr("Загрузка…")}</div>;
  const m = data.methods;
  async function sync() {
    setBusy(true);
    try { await post("/api/admin/sync/ad"); } finally { setBusy(false); reload(); }
  }
  return (
    <>
      <div className="section-head"><h2>{tr("Обзор входа и каталога")}</h2>
        <button className="button" onClick={reload} disabled={loading}>{loading ? "…" : tr("Обновить")}</button></div>
      <div className="stats">
        {[[tr("Локальные учётки"), m.local], ["Keycloak", m.oidc], [tr("Пароль домена"), m.ldap]].map(([t, on]) => (
          <div key={t as string} className={`stat ${on ? "good" : ""}`}><div className="stat-value small-value">{on ? tr("включён") : tr("выключен")}</div><div className="stat-label">{t}</div></div>
        ))}
        <div className={`stat ${data.pending ? "warn" : ""}`} onClick={() => go("changes")}><div className="stat-value">{data.pending}</div><div className="stat-label">{tr("заявок ждут подтверждения")}</div></div>
        <div className={`stat ${data.lockouts ? "warn" : ""}`} onClick={() => go("local")}><div className="stat-value">{data.lockouts}</div><div className="stat-label">{tr("логинов с неудачными входами")}</div></div>
      </div>
      <div className="grid2">
        <div className="card">
          <h3>{tr("Состояние")}</h3>
          <div className="status-row"><span className={`dot ${data.keycloak ? (data.keycloak.ok ? "ok" : "bad") : ""}`} />
            Keycloak: {data.keycloak ? data.keycloak.detail : tr("выключен")}</div>
          {data.controllers.length === 0 && <div className="status-row"><span className="dot" />{tr("Active Directory: выключен")}</div>}
          {data.controllers.map((c: any) => (
            <div key={c.url} className="status-row"><span className={`dot ${c.ok ? "ok" : "bad"}`} />{c.url}: {c.detail}</div>
          ))}
          <div className="status-row">
            <span className={`dot ${data.last_sync ? (data.last_sync.ok ? "ok" : "bad") : ""}`} />
            {tr("Последний синк AD:")}{" "}{data.last_sync ? `${fmtDate(data.last_sync.at)} ${data.last_sync.ok ? JSON.stringify(data.last_sync.stats) : data.last_sync.error}` : tr("не было")}
            {me.roles!.admin && data.controllers.length > 0 && <button className="link" disabled={busy} onClick={sync}>{busy ? "…" : tr("Синхронизировать сейчас")}</button>}
          </div>
        </div>
        <div className="card">
          <h3>{tr("Каталог")}</h3>
          <table className="small"><tbody>
            <tr><td>{tr("Пользователей в зеркале AD")}</td><td className="num">{data.counts.users}</td></tr>
            <tr><td>{tr("Групп")}</td><td className="num">{data.counts.groups}</td></tr>
            <tr><td>{tr("Членств")}</td><td className="num">{data.counts.memberships}</td></tr>
            <tr><td>{tr("Локальных учёток")}</td><td className="num">{data.counts.local_users}</td></tr>
            <tr><td>{tr("Именных администраторов")}</td><td className="num">{data.counts.named_admins}</td></tr>
            <tr><td>{tr("Фото из Keycloak / AD")}</td><td className="num">{data.photos.keycloak} / {data.photos.ad}</td></tr>
          </tbody></table>
        </div>
      </div>
      <div className="card">
        <h3>{tr("Сертификаты УЦ")}</h3>
        <CertList certs={data.certs} />
      </div>
    </>
  );
}

function CertList({ certs }: { certs: any[] }) {
  if (!certs?.length) return <div className="muted small">{tr("Своих сертификатов нет: используется системное доверие и certs/ пакета.")}</div>;
  return (
    <table className="small">
      <thead><tr><th>{tr("Кому выдан")}</th><th>{tr("Кем")}</th><th>{tr("До")}</th><th>{tr("УЦ")}</th><th>{tr("Отпечаток SHA‑256")}</th></tr></thead>
      <tbody>
        {certs.map((c, i) => c.error ? <tr key={i}><td colSpan={5} className="bad-text">{c.error}</td></tr> : (
          <tr key={i}>
            <td>{c.subject}</td><td>{c.issuer}</td>
            <td className="nowrap">{fmtDate(c.not_after)} {c.expired ? <span className="pill bad">{tr("истёк")}</span> : c.expires_soon ? <span className="pill warn">{tr("через")}{" "}{c.days_left}{" "}{tr("дн.")}</span> : null}</td>
            <td>{c.is_ca ? tr("да") : tr("нет")}</td><td className="mono tiny">{c.fingerprint}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

// ------------------------------------------------------------------ Keycloak
function KeycloakHelp({ draft }: { draft: Draft }) {
  const [open, setOpen] = useState(false);
  const [data, setData] = useState<any>(null);
  useEffect(() => {
    if (!open) return;
    const t = setTimeout(() => post("/api/admin/identity/keycloak-setup", { values: draft, origin: location.origin }).then(setData).catch(() => undefined), 300);
    return () => clearTimeout(t);
  }, [open, JSON.stringify(draft)]);
  return (
    <div className="card">
      <button className="link strong" onClick={() => setOpen(!open)}>{open ? "▾" : "▸"}{" "}{tr("Что настроить в Keycloak")}</button>
      {open && data && (
        <>
          <p className="muted small">{tr("Готовое задание для администраторов Keycloak. Адреса — по адресу, с которого открыта админка (")}{location.origin}).</p>
          <table className="small"><tbody>
            {data.items.map((i: any) => (
              <tr key={i.name}><td className="nowrap"><b>{i.name}</b></td><td className={i.copy ? "mono" : ""}>{i.value}</td>
                <td>{i.copy && <button className="link" onClick={() => copy(i.value)}>{tr("копировать")}</button>}</td></tr>
            ))}
          </tbody></table>
          <div className="row" style={{ marginTop: 10 }}>
            <button className="button" onClick={() => download("keycloak-client.json", JSON.stringify(data.client, null, 2))}>{tr("JSON клиента для импорта")}</button>
            <button className="button" onClick={() => copy(data.text)}>{tr("Скопировать инструкцию")}</button>
          </div>
          <p className="muted small">{tr("Если сертификат Keycloak выпущен внутренним УЦ, добавьте корень в «Сертификаты УЦ».")}</p>
        </>
      )}
    </div>
  );
}

// ------------------------------------------------------------------ Сертификаты
function CaEditor({ s, draft, setDraft }: { s: Section; draft: Draft; setDraft: (d: Draft) => void }) {
  const f = s.fields.find((x) => x.key === "corp_ca_pem")!;
  const value: string = "corp_ca_pem" in draft ? draft.corp_ca_pem : f.value || "";
  const [parsed, setParsed] = useState<{ certs?: any[]; error?: string }>({});
  const [hint, setHint] = useState<string | null>(null);
  useEffect(() => {
    const t = setTimeout(() => {
      if (!value.trim()) return setParsed({ certs: [] });
      post("/api/admin/identity/ca/parse", { pem: value }).then((r) => setParsed(r)).catch((e) => setParsed({ error: e.message }));
    }, 300);
    return () => clearTimeout(t);
  }, [value]);

  async function onFiles(files: FileList | null) {
    if (!files) return;
    let text = value.trim();
    setHint(null);
    for (const file of Array.from(files)) {
      const buf = new Uint8Array(await file.arrayBuffer());
      const s = new TextDecoder().decode(buf);
      if (!s.includes("-----BEGIN CERTIFICATE-----")) {
        setHint(tr("{0} — не PEM (похоже на DER). Преобразуйте: openssl x509 -inform der -in \"{1}\" -out ca.pem", file.name, file.name));
        continue;
      }
      text = (text ? text + "\n" : "") + s.trim();
    }
    setDraft({ ...draft, corp_ca_pem: text + "\n" });
  }

  return (
    <div className="card">
      <p className="muted small">
        {tr("Один список для всех исходящих TLS: Keycloak, LDAPS, PBIRS, LLM, SMTP, загрузка фото. Сначала проверяется системное доверие (и certs/ пакета), затем — эти корни. Имя сервера проверяется всегда. Изменения действуют без перезапуска.")}
      </p>
      <textarea className="pem" rows={10} value={value} placeholder="-----BEGIN CERTIFICATE-----"
        onChange={(e) => setDraft({ ...draft, corp_ca_pem: e.target.value })} />
      <div className="row" style={{ marginTop: 8 }}>
        <label className="button">{tr("Загрузить .crt/.pem/.cer")}<input type="file" multiple accept=".crt,.pem,.cer" hidden onChange={(e) => onFiles(e.target.files)} /></label>
        <button className="button" onClick={() => setDraft({ ...draft, corp_ca_pem: "" })}>{tr("Очистить")}</button>
        <span className="muted small">{parsed.error ? "" : tr("сертификатов: {0}", parsed.certs?.length ?? 0)}</span>
      </div>
      {hint && <div className="banner warn">{hint}</div>}
      {parsed.error && <div className="banner error">{parsed.error}</div>}
      {!!parsed.certs?.length && <CertList certs={parsed.certs} />}
    </div>
  );
}

// ------------------------------------------------------------------ Роли: именные администраторы
function NamedAdmins() {
  const me = useMe();
  const { data, reload } = useApi<any>("/api/admin/local-admins");
  const [q, setQ] = useState("");
  const [found, setFound] = useState<any>(null);
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => {
    if (q.length < 2) return setFound(null);
    const t = setTimeout(() => api(`/api/admin/directory/search?q=${encodeURIComponent(q)}`).then(setFound), 250);
    return () => clearTimeout(t);
  }, [q]);
  async function act(fn: () => Promise<any>) {
    setErr(null);
    try { await fn(); reload(); } catch (e: any) { setErr(e.message); }
  }
  return (
    <div className="card">
      <h3>{tr("Именные администраторы")}</h3>
      <p className="muted small">{tr("Сотрудники AD с правами администратора независимо от группы. Нужны, чтобы включить «только именные администраторы».")}</p>
      {err && <div className="banner error">{err}</div>}
      {me.roles!.admin && (
        <div className="fields"><label className="field grow" style={{ maxWidth: 420 }}>
          <span className="field-label">{tr("Добавить администратора")}</span>
          <div className="picker">
          <input placeholder={tr("Найти сотрудника в зеркале AD")} value={q} onChange={(e) => setQ(e.target.value)} />
          {found && (
            <div className="dropdown">
              {found.users.map((u: any) => (
                <div key={u.principal} onClick={() => act(async () => { await post("/api/admin/local-admins", { user_guid: u.principal.slice(5) }); setQ(""); })}>👤 {u.label}</div>
              ))}
              {!found.users.length && <div className="muted">{tr("Не найдено")}</div>}
            </div>
          )}
          </div>
        </label></div>
      )}
      <table className="small">
        <thead><tr><th>{tr("Сотрудник")}</th><th>{tr("Добавил")}</th><th>{tr("Когда")}</th><th /></tr></thead>
        <tbody>
          {data?.items.map((a: any) => (
            <tr key={a.user_guid}><td>{a.username}</td><td>{a.added_by}</td><td>{fmtDate(a.added_at)}</td>
              <td>{me.roles!.admin && <button className="link danger" onClick={() => act(() => del(`/api/admin/local-admins/${a.user_guid}`))}>{tr("убрать")}</button>}</td></tr>
          ))}
          {!data?.items.length && <tr><td colSpan={4} className="muted">{tr("Нет")}</td></tr>}
        </tbody>
      </table>
    </div>
  );
}

// ------------------------------------------------------------------ Локальные учётки и блокировки
function LocalUsers() {
  const me = useMe();
  const { data, reload } = useApi<any>("/api/admin/local-users");
  const locks = useApi<any>("/api/admin/identity/lockouts");
  const [name, setName] = useState("");
  const [shown, setShown] = useState<{ user: string; password: string } | null>(null);
  const [setFor, setSetFor] = useState<string | null>(null);
  const [pw, setPw] = useState("");
  const [err, setErr] = useState<string | null>(null);

  async function act(fn: () => Promise<any>) {
    setErr(null);
    try {
      const r = await fn();
      if (r?.temporary_password) setShown({ user: r.username, password: r.temporary_password });
      reload(); locks.reload();
    } catch (e: any) { setErr(e.message); }
  }
  return (
    <>
      <div className="card">
        <h3>{tr("Учётные записи")}</h3>
        <p className="muted small">
          {tr("Локальные учётки — администраторы хаба: первичная настройка, подрядчики, аварийный вход. Логин можно сделать таким же, как в домене: это будет тот же сотрудник. Временный пароль показывается один раз. Минимальная длина:")}{" "}{data?.min_length}.
        </p>
        {err && <div className="banner error">{err}</div>}
        {shown && (
          <div className="banner warn">{tr("Временный пароль для")}{" "}<b>{shown.user}</b>: <code>{shown.password}</code>{" "}
            <button className="link" onClick={() => copy(shown.password)}>{tr("копировать")}</button>
            <button className="link" onClick={() => setShown(null)}>{tr("скрыть")}</button></div>
        )}
        <div className="fields">
          <label className="field">
            <span className="field-label">{tr("Новая учётка")}</span>
            <input placeholder={tr("Логин")} value={name} onChange={(e) => setName(e.target.value)} />
          </label>
          <button className="button primary" disabled={name.length < 2}
            onClick={() => act(async () => { const r = await post("/api/admin/local-users", { username: name }); setName(""); return r; })}>{tr("Создать")}</button>
        </div>
        {setFor && (
          <div className="fields">
            <label className="field">
              <span className="field-label">{tr("Пароль для")}{" "}<b>{setFor}</b></span>
              <input type="password" autoComplete="new-password" value={pw} onChange={(e) => setPw(e.target.value)} />
            </label>
            <button className="button primary" onClick={() => act(async () => { await patch(`/api/admin/local-users/${setFor}`, { password_action: "set", password: pw, must_change: true }); setSetFor(null); setPw(""); })}>{tr("Задать (сменить при входе)")}</button>
            <button className="link" onClick={() => setSetFor(null)}>{tr("отмена")}</button>
          </div>
        )}
        <table className="small">
          <thead><tr><th>{tr("Логин")}</th><th>{tr("Состояние")}</th><th>{tr("Последний вход")}</th><th>{tr("Создал")}</th><th>{tr("Пароль")}</th><th /></tr></thead>
          <tbody>
            {data?.items.map((u: any) => (
              <tr key={u.username}>
                <td>{u.username}{me.local && me.username === u.username ? tr(" (вы)") : ""}</td>
                <td>{!u.enabled ? <span className="pill bad">{tr("отключена")}</span> : !u.has_password ? <span className="pill">{tr("без пароля")}</span>
                  : u.must_change ? <span className="pill warn">{tr("временный пароль")}</span> : <span className="pill good">{tr("активна")}</span>}</td>
                <td>{fmtDate(u.last_login)}</td><td>{u.created_by}</td>
                <td className="nowrap">
                  <button className="link" onClick={() => act(() => patch(`/api/admin/local-users/${u.username}`, { password_action: "generate" }))}>{tr("временный")}</button>
                  <button className="link" onClick={() => setSetFor(u.username)}>{tr("задать")}</button>
                  {u.has_password && <button className="link danger" onClick={() => act(() => patch(`/api/admin/local-users/${u.username}`, { password_action: "delete" }))}>{tr("удалить")}</button>}
                </td>
                <td className="nowrap">
                  <button className="link" onClick={() => act(() => patch(`/api/admin/local-users/${u.username}`, { enabled: !u.enabled }))}>{u.enabled ? tr("отключить") : tr("включить")}</button>
                  <button className="link danger" onClick={() => act(() => del(`/api/admin/local-users/${u.username}`))}>{tr("удалить учётку")}</button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <div className="card">
        <h3>{tr("Защита от перебора")}</h3>
        <table className="small">
          <thead><tr><th>{tr("Логин")}</th><th className="num">{tr("Неудач")}</th><th>{tr("Состояние")}</th><th>{tr("Снимется через")}</th><th /></tr></thead>
          <tbody>
            {locks.data?.items.map((l: any) => (
              <tr key={l.login}><td>{l.login}</td><td className="num">{l.failures}</td>
                <td>{l.locked ? <span className="pill bad">{tr("заблокирован")}</span> : "—"}</td><td>{Math.ceil(l.ttl / 60)}{" "}{tr("мин")}</td>
                <td><button className="link" onClick={() => act(() => del(`/api/admin/identity/lockouts/${encodeURIComponent(l.login)}`))}>{tr("снять блокировку")}</button></td></tr>
            ))}
            {!locks.data?.items.length && <tr><td colSpan={5} className="muted">{tr("Неудачных входов нет")}</td></tr>}
          </tbody>
        </table>
      </div>
    </>
  );
}

// ------------------------------------------------------------------ Фото
function Photos({ draft }: { draft: Draft }) {
  const { data, reload } = useApi<any>("/api/admin/identity/photos");
  const { res, run } = useCheck(draft);
  const [login, setLogin] = useState("");
  const [picture, setPicture] = useState("");
  const [msg, setMsg] = useState<string | null>(null);
  return (
    <>
      <div className="card">
        <h3>{tr("Сводка")}</h3>
        {data && (
          <div className="small">
            {tr("Из Keycloak:")}{" "}<b>{data.keycloak}</b>{" "}{tr("· из AD:")}{" "}<b>{data.ad}</b>{" "}{tr("· последнее обновление:")}{" "}{fmtDate(data.last_update)}{" "}{tr("· регламентный синк:")}{" "}{fmtDate(data.last_run)}
            {data.last_error && <div className="bad-text">{tr("Последняя ошибка:")}{" "}{data.last_error}</div>}
          </div>
        )}
        <div className="row" style={{ marginTop: 8 }}>
          <button className="button" onClick={async () => { await post("/api/admin/identity/photos/sync"); setMsg(tr("Обновление из AD запущено в фоне")); setTimeout(reload, 4000); }}>{tr("Обновить из AD сейчас")}</button>
          {msg && <span className="muted small">{msg}</span>}
        </div>
      </div>
      <div className="card">
        <h3>{tr("Проверка")}</h3>
        <div className="fields">
          <label className="field">
            <span className="field-label">{tr("Логин в AD")}</span>
            <input placeholder="ivanov" value={login} onChange={(e) => setLogin(e.target.value)} />
          </label>
          <label className="field grow">
            <span className="field-label">{tr("Значение picture (необязательно)")}</span>
            <input placeholder="https://… / base64" value={picture} onChange={(e) => setPicture(e.target.value)} />
          </label>
          <button className="button" onClick={() => run("photos", { login, picture })}>{tr("Проверить")}</button>
        </div>
        <CheckView r={res.photos} />
      </div>
    </>
  );
}

// ------------------------------------------------------------------ Проверка сотрудника
function CheckUser() {
  const [login, setLogin] = useState("");
  const [r, setR] = useState<any>(null);
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  async function go() {
    setBusy(true); setErr(null);
    try { setR(await api(`/api/admin/identity/check-user?login=${encodeURIComponent(login)}`)); } catch (e: any) { setErr(e.message); } finally { setBusy(false); }
  }
  return (
    <div className="card">
      <h2>{tr("Проверка сотрудника")}</h2>
      <p className="muted small">{tr("Найден ли в AD, включён ли, его группы, какие роли получит и станет ли администратором.")}</p>
      <div className="fields">
        <label className="field grow" style={{ maxWidth: 420 }}>
          <span className="field-label">{tr("Логин сотрудника")}</span>
          <input placeholder={tr("CORP\\ivanov или ivanov@corp.local")} value={login} onChange={(e) => setLogin(e.target.value)} onKeyDown={(e) => e.key === "Enter" && go()} />
        </label>
        <button className="button primary" disabled={login.length < 2 || busy} onClick={go}>{busy ? "…" : tr("Проверить")}</button>
      </div>
      {err && <div className="banner error">{err}</div>}
      {r && (
        <table className="small"><tbody>
          <tr><td>{tr("Зеркало AD")}</td><td>{r.mirror ? (r.mirror.error || tr("{0}, {1}, синк {2}", r.mirror.display_name || r.mirror.sam, r.mirror.enabled ? tr("включён") : tr("отключён"), fmtDate(r.mirror.synced_at))) : tr("не найден")}</td></tr>
          <tr><td>{tr("AD сейчас")}</td><td>{!r.live ? tr("AD выключен") : r.live.error ? <span className="bad-text">{r.live.error}</span> : r.live.found ? `${r.live.enabled ? tr("включён") : tr("отключён")}, ${r.live.dn}` : tr("не найден")}</td></tr>
          <tr><td>{tr("Группы")}</td><td>{(r.live?.groups || []).join(", ") || "—"}</td></tr>
          <tr><td>{tr("Локальная учётка")}</td><td>{r.local ? `${r.local.username}: ${r.local.enabled ? tr("включена") : tr("отключена")}${r.local.has_password ? "" : tr(", без пароля")}` : tr("нет")}</td></tr>
          <tr><td>{tr("Роли")}</td><td>{Object.entries(r.roles).filter(([, v]) => v).map(([k]) => ({ admin: tr("администратор"), auditor: tr("аудитор"), analyst: tr("аналитик"), toolkit: tr("набор .pbix") } as any)[k]).join(", ") || tr("доступа нет")}</td></tr>
          <tr><td>{tr("Администратор")}</td><td>{r.admin.local ? tr("да (локальная учётка)") : r.admin.named ? tr("да (именной)") : r.admin.by_group ? (r.admin.without_mfa ? tr("да (группа AD)") : tr("только при входе с MFA")) : tr("нет")}</td></tr>
          <tr><td>{tr("Активных сессий")}</td><td>{r.sessions} {r.sessions > 0 && <button className="link danger" onClick={async () => { await post("/api/admin/identity/sessions/revoke", { sub: r.sub }); go(); }}>{tr("завершить все")}</button>}</td></tr>
        </tbody></table>
      )}
    </div>
  );
}

// ------------------------------------------------------------------ Журнал изменений
function Changes({ onChanged }: { onChanged: () => void }) {
  const me = useMe();
  const { data, reload } = useApi<any>("/api/admin/settings/changes");
  const [err, setErr] = useState<string | null>(null);
  const STATUS: Record<string, [string, string]> = {
    applied: [tr("применено"), "good"], pending: [tr("ждёт подтверждения"), "warn"], rejected: [tr("отклонено"), "bad"],
    rolled_back: [tr("откачено"), ""], stale: [tr("устарело"), ""],
  };
  async function act(id: number, action: string) {
    setErr(null);
    let reason = "";
    if (action === "rollback") {
      reason = prompt(tr("Причина отката (не короче 5 символов)")) || "";
      if (!reason) return;
    }
    try { await post(`/api/admin/settings/changes/${id}/${action}`, { reason }); reload(); onChanged(); } catch (e: any) { setErr(e.message); }
  }
  return (
    <div className="card scroll">
      <h2>{tr("Журнал изменений настроек")}</h2>
      {err && <div className="banner error">{err}</div>}
      <table className="small">
        <thead><tr><th>#</th><th>{tr("Когда")}</th><th>{tr("Кто")}</th><th>{tr("Причина")}</th><th>{tr("Изменения")}</th><th>{tr("Статус")}</th><th /></tr></thead>
        <tbody>
          {data?.items.map((c: any) => (
            <tr key={c.id}>
              <td>{c.id}</td><td className="nowrap">{fmtDate(c.at)}</td><td>{c.actor}</td><td>{c.reason}</td>
              <td>{Object.entries(c.diff).map(([k, v]: any) => (
                <div key={k}><code>{k}</code>: <span className="muted">{JSON.stringify(v.old)}</span> → {JSON.stringify(v.new)}</div>
              ))}{c.weakening && <span className="pill warn">{tr("ослабление")}</span>} {c.forced && <span className="pill bad">{tr("сохранено вопреки предупреждениям")}</span>}</td>
              <td><span className={`pill ${STATUS[c.status]?.[1] || ""}`}>{STATUS[c.status]?.[0] || c.status}</span>
                {c.decided_by && <div className="muted tiny">{c.decided_by}, {fmtDate(c.decided_at)}</div>}</td>
              <td className="nowrap">{me.roles!.admin && c.status === "pending" && c.actor !== me.username && (
                <><button className="link" onClick={() => act(c.id, "approve")}>{tr("подтвердить")}</button><button className="link danger" onClick={() => act(c.id, "reject")}>{tr("отклонить")}</button></>
              )}
                {me.roles!.admin && c.status === "pending" && c.actor === me.username && <span className="muted tiny">{tr("подтверждает другой администратор")}</span>}
                {me.roles!.admin && c.status === "applied" && <button className="link" onClick={() => act(c.id, "rollback")}>{tr("откатить")}</button>}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

// ------------------------------------------------------------------ страница
export default function Settings() {
  const me = useMe();
  const { data, error, reload } = useApi<{ sections: Section[]; secrets_ready: boolean; four_eyes: boolean; pending: number }>("/api/admin/settings");
  const [tab, setTab] = useState(() => location.hash.slice(1) || "overview");
  const [draft, setDraft] = useState<Draft>({});
  const [sections, setSections] = useState<Section[] | null>(null);
  const [reason, setReason] = useState("");
  const [warnings, setWarnings] = useState<string[] | null>(null);
  const [result, setResult] = useState<{ ok: boolean; text: string } | null>(null);
  const [busy, setBusy] = useState(false);
  const [adLogin, setAdLogin] = useState("");
  const [adPassword, setAdPassword] = useState("");
  const reasonRef = useRef<HTMLInputElement>(null);
  const { res, run } = useCheck(draft);
  const list = sections || data?.sections;
  const byId = useMemo(() => Object.fromEntries((list || []).map((s) => [s.id, s])), [list]);
  const labels = useMemo(() => Object.fromEntries((list || []).flatMap((s) => s.fields.map((f) => [f.key, f.label]))), [list]);

  useEffect(() => { history.replaceState(null, "", `#${tab}`); }, [tab]);
  useEffect(() => {
    const warn = (e: BeforeUnloadEvent) => { if (Object.keys(draft).length) e.preventDefault(); };
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [draft]);

  if (error) return <div className="banner error">{error}</div>;
  if (!list) return <div className="muted">{tr("Загрузка…")}</div>;
  const isAdmin = me.roles!.admin;
  const dirty = Object.keys(draft);

  function applied(res: any, text: string) {
    if (res?.sections) setSections(res.sections);
    setResult({ ok: true, text });
    reload();
  }

  async function save(force = false) {
    if (reason.trim().length < 5) { setResult({ ok: false, text: tr("Укажите причину изменения (не короче 5 символов)") }); reasonRef.current?.focus(); return; }
    setBusy(true); setResult(null);
    try {
      const r = await fetch("/api/admin/settings", { method: "PUT", credentials: "same-origin", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ values: draft, reason, force }) });
      const body = await r.json().catch(() => ({}));
      if (r.status === 409) { setWarnings(body.warnings); return; }
      if (r.status === 202) { setDraft({}); setReason(""); setWarnings(null); setResult({ ok: true, text: tr("{0} (заявка #{1})", body.detail, body.pending) }); reload(); return; }
      if (!r.ok) throw new ApiError(r.status, body.detail || tr("Ошибка {0}. Номер запроса: {1}", r.status, r.headers.get("X-Request-ID") || "—"));
      setDraft({}); setReason(""); setWarnings(null);
      applied(body, body.changed.length ? tr("Сохранено: {0}. Действует сразу на всех процессах.", body.changed.length) : tr("Изменений нет"));
    } catch (e: any) { setResult({ ok: false, text: e.message }); } finally { setBusy(false); }
  }

  async function resetSection(s: Section) {
    if (reason.trim().length < 5) { setResult({ ok: false, text: tr("Для сброса укажите причину внизу (не короче 5 символов)") }); reasonRef.current?.focus(); return; }
    const keys = s.fields.filter((f) => f.source === "admin").map((f) => f.key);
    try {
      const r = await post("/api/admin/settings/reset", { keys, reason });
      setReason("");
      applied(r, tr("«{0}»: сброшено к значениям .env", s.title));
    } catch (e: any) { setResult({ ok: false, text: e.message }); }
  }

  const checkBtn = (kind: string, label: string, extra: Record<string, string> = {}) => (
    <button key={kind} className="button" onClick={() => run(kind, extra)} disabled={res[kind] === "busy"}>{res[kind] === "busy" ? tr("Проверка…") : label}</button>
  );

  function sectionBody(id: string) {
    const s = byId[id];
    if (!s) return null;
    const head = (children?: any) => <SectionHead s={s} onReset={() => resetSection(s)}>{children}</SectionHead>;
    switch (id) {
      case "oidc":
        return <>{head(checkBtn("oidc", tr("Проверить")))}<CheckView r={res.oidc} />
          <div className="card"><Fields s={s} draft={draft} setDraft={setDraft} /></div>
          <KeycloakHelp draft={draft} /></>;
      case "ldap":
        return <>{head(checkBtn("ldap", tr("Проверить"), { login: adLogin, password: adPassword }))}
          <div className="card">
            <div className="fields" style={{ margin: 0 }}>
              <div className="lead muted small">{tr("Проверить заодно сотрудника (необязательно):")}</div>
              <label className="field">
                <span className="field-label">{tr("Логин")}</span>
                <input placeholder="ivanov" value={adLogin} onChange={(e) => setAdLogin(e.target.value)} />
              </label>
              <label className="field">
                <span className="field-label">{tr("Пароль")}</span>
                <input type="password" placeholder={tr("настоящая проверка входа")} autoComplete="new-password" value={adPassword} onChange={(e) => setAdPassword(e.target.value)} />
              </label>
            </div>
          </div>
          <CheckView r={res.ldap} />
          <div className="card"><Fields s={s} draft={draft} setDraft={setDraft} /></div></>;
      case "roles":
        return <>{head()}<div className="card"><Fields s={s} draft={draft} setDraft={setDraft} /></div><NamedAdmins /></>;
      case "ca":
        return <>{head(<>{checkBtn("oidc", tr("Проверить Keycloak"))}{checkBtn("ldap", tr("Проверить AD"))}</>)}
          <CheckView r={res.oidc} /><CheckView r={res.ldap} />
          <CaEditor s={s} draft={draft} setDraft={setDraft} /></>;
      case "local":
        return <>{head()}<div className="card"><Fields s={s} draft={draft} setDraft={setDraft} /></div>{isAdmin && <LocalUsers />}</>;
      case "photos":
        return <>{head()}<div className="card"><Fields s={s} draft={draft} setDraft={setDraft} /></div><Photos draft={draft} /></>;
      case "pbirs":
        return <>{head(<>{checkBtn("pbirs", tr("Проверить PBIRS"))}{checkBtn("sql", tr("Проверить SQL"))}</>)}<CheckView r={res.pbirs} /><CheckView r={res.sql} />
          <div className="card"><Fields s={s} draft={draft} setDraft={setDraft} /></div><SqlHelp /></>;
      case "alerts":
        return <>{head(checkBtn("alerts", tr("Проверить SMTP и вебхук")))}<CheckView r={res.alerts} /><div className="card"><Fields s={s} draft={draft} setDraft={setDraft} /></div></>;
      case "llm":
        return <>{head(checkBtn("llm", tr("Проверить")))}<CheckView r={res.llm} /><div className="card"><Fields s={s} draft={draft} setDraft={setDraft} /></div></>;
      case "general":
        return <>{head()}<div className="card"><Fields s={s} draft={draft} setDraft={setDraft} /></div><Storage isAdmin={isAdmin} /></>;
      default:
        return <>{head()}<div className="card"><Fields s={s} draft={draft} setDraft={setDraft} /></div></>;
    }
  }

  return (
    <div className="settings-page">
      <h1>{tr("Настройки")}</h1>
      {!data?.secrets_ready && <div className="banner error">{tr("В .env не задан HUB_SECRET_KEY: пароли и секреты сохранить нельзя. Запустите install.sh ещё раз — он создаст ключ.")}</div>}
      <div className="settings-layout">
        <nav className="subnav">
          <div className="subnav-group">{tr("Вход и каталог")}</div>
          {TABS.filter((t) => t.group === "identity").map((t) => (
            <button key={t.id} className={tab === t.id ? "active" : ""} onClick={() => setTab(t.id)}>
              {t.title}{t.id === "changes" && data?.pending ? <span className="pill warn tiny">{data.pending}</span> : null}
              {byId[t.id]?.fields.some((f) => f.key in draft) && <span className="dirty-dot" />}
            </button>
          ))}
          <div className="subnav-group">{tr("Подключения хаба")}</div>
          {TABS.filter((t) => t.group === "infra").map((t) => (
            <button key={t.id} className={tab === t.id ? "active" : ""} onClick={() => setTab(t.id)}>
              {t.title}{byId[t.id]?.fields.some((f) => f.key in draft) && <span className="dirty-dot" />}
            </button>
          ))}
        </nav>
        <div className="settings-body">
          {result && <div className={`banner ${result.ok ? "good" : "error"}`}>{result.text}</div>}
          {tab === "overview" && <Overview go={setTab} />}
          {tab === "check" && <CheckUser />}
          {tab === "changes" && <Changes onChanged={() => reload()} />}
          {!["overview", "check", "changes"].includes(tab) && sectionBody(tab)}
        </div>
      </div>
      {isAdmin && (dirty.length > 0 || warnings) && (
        <div className="change-bar">
          {warnings ? (
            <div className="change-warn">
              <b>{tr("Сохранение может лишить доступа или сломать вход:")}</b>
              <ul>{warnings.map((w, i) => <li key={i}>{w}</li>)}</ul>
              <div className="row">
                <button className="button danger" disabled={busy} onClick={() => save(true)}>{tr("Сохранить всё равно")}</button>
                <button className="button" onClick={() => setWarnings(null)}>{tr("Вернуться к правке")}</button>
                <span className="muted small">{tr("Принудительное сохранение записывается в аудит.")}</span>
              </div>
            </div>
          ) : (
            <div className="row change-row">
              <span className="change-list" title={dirty.map((k) => labels[k] || k).join(", ")}>
                {tr("Изменено:")}{" "}<b>{dirty.length}</b> — {dirty.slice(0, 4).map((k) => labels[k] || k).join(", ")}{dirty.length > 4 ? "…" : ""}
              </span>
              <input ref={reasonRef} className="reason" placeholder={tr("Причина изменения (обязательно)")} value={reason} onChange={(e) => setReason(e.target.value)} />
              <button className="button" onClick={() => { setDraft({}); setWarnings(null); }}>{tr("Отменить")}</button>
              <button className="button primary" disabled={busy} onClick={() => save(false)}>{busy ? tr("Проверка…") : tr("Проверить и сохранить")}</button>
              {data?.four_eyes && <span className="muted tiny">{tr("«четыре глаза»: ослабления подтвердит другой администратор")}</span>}
            </div>
          )}
        </div>
      )}
    </div>
  );
}

function fmtBytes(n?: number | null): string {
  if (n == null) return "—";
  const u = [tr("Б"), tr("КБ"), tr("МБ"), tr("ГБ"), tr("ТБ")];
  let i = 0, v = n;
  while (v >= 1024 && i < u.length - 1) { v /= 1024; i++; }
  return `${v < 10 && i ? v.toFixed(1) : Math.round(v)} ${u[i]}`;
}

function Storage({ isAdmin }: { isAdmin: boolean }) {
  const { data, error, loading, reload } = useApi<any>("/api/admin/storage");
  const [kinds, setKinds] = useState<string[]>(["logs"]);
  const [days, setDays] = useState(30);
  const [vacuum, setVacuum] = useState("analyze");
  const [why, setWhy] = useState("");
  const [busy, setBusy] = useState(false);
  const [out, setOut] = useState<{ ok: boolean; text: string } | null>(null);

  const items: any[] = data?.items || [];
  const byKey = Object.fromEntries(items.map((i) => [i.key, i]));
  const toggle = (k: string) => setKinds((ks) => (ks.includes(k) ? ks.filter((x) => x !== k) : [...ks, k]));
  const disk = data?.disk;
  const diskPct = disk ? Math.round((disk.used / disk.total) * 100) : 0;

  async function purge() {
    setOut(null);
    if (!kinds.length) { setOut({ ok: false, text: tr("Выберите, что чистить") }); return; }
    if (why.trim().length < 5) { setOut({ ok: false, text: tr("Укажите причину (не короче 5 символов) — она попадёт в журнал аудита") }); return; }
    const what = kinds.map((k) => byKey[k]?.label || k).join(", ");
    const when = days ? tr("старше {0} дн.", days) : tr("ВСЕ записи, за всё время");
    if (!window.confirm(tr("Удалить {0}:\n{1}?\n\nВосстановить данные будет нельзя.", when, what)
      + (vacuum === "full" ? tr("\n\nVACUUM FULL заблокирует эти таблицы до окончания сжатия.") : ""))) return;
    setBusy(true);
    try {
      const r = await post("/api/admin/storage/purge", { kinds, older_than_days: days, vacuum, reason: why });
      const parts = Object.entries(r.deleted).map(([k, n]) => `${byKey[k]?.label || k}: ${n}`);
      const size = r.db_before != null && r.db_after != null
        ? tr(" База: {0} → {1}.", fmtBytes(r.db_before), fmtBytes(r.db_after)) : "";
      setOut({ ok: true, text: tr("Удалено записей: {0} ({1}).{2}", r.total, parts.join("; "), size)
        + (vacuum !== "full" && r.total ? tr(" Место внутри базы освобождено для новых данных; чтобы вернуть его диску, выполните очистку с «VACUUM FULL».") : "") });
      setWhy("");
      reload();
    } catch (e: any) { setOut({ ok: false, text: e.message }); } finally { setBusy(false); }
  }

  return (
    <div className="card">
      <div className="row between">
        <h3>{tr("Место, которое занимает хаб")}</h3>
        <button className="button" onClick={reload} disabled={loading}>{loading ? tr("Обновление…") : tr("Обновить")}</button>
      </div>
      {error && <div className="banner error">{error}</div>}
      {data && (
        <>
          <div className="stats">
            <div className="stat"><div className="stat-value">{fmtBytes(data.database?.bytes)}</div><div className="stat-label">{tr("база данных (")}{data.database?.dialect})</div></div>
            <div className="stat"><div className="stat-value">{data.redis ? fmtBytes(data.redis.used) : "—"}</div><div className="stat-label">Redis{data.redis?.max ? tr(" из {0}", fmtBytes(data.redis.max)) : ""}</div></div>
            {disk && <div className={`stat ${diskPct >= 90 ? "bad" : diskPct >= 80 ? "warn" : "good"}`}><div className="stat-value">{fmtBytes(disk.free)}</div><div className="stat-label">{tr("свободно на диске (")}{diskPct}{tr("% занято из")}{" "}{fmtBytes(disk.total)})</div></div>}
            <div className="stat"><div className="stat-value">{data.retention_days}</div><div className="stat-label">{tr("дней хранится история")}</div></div>
          </div>
          <p className="muted small">{tr("История старше «Хранить историю, дней» удаляется автоматически раз в сутки. Ниже — что сколько занимает сейчас (размер таблиц вместе с индексами).")}</p>
          <div className="scroll">
            <table>
              <thead><tr>{isAdmin && <th></th>}<th>{tr("Данные")}</th><th className="num">{tr("Записей")}</th><th className="num">{tr("Размер")}</th><th>{tr("Самая старая запись")}</th></tr></thead>
              <tbody>
                {items.map((i) => (
                  <tr key={i.key}>
                    {isAdmin && <td><input type="checkbox" checked={kinds.includes(i.key)} onChange={() => toggle(i.key)} /></td>}
                    <td>{i.label}</td><td className="num">{i.rows.toLocaleString(locale)}</td>
                    <td className="num">{fmtBytes(i.bytes)}</td><td>{fmtDate(i.oldest)}</td>
                  </tr>
                ))}
                {(data.other || []).map((o: any) => (
                  <tr key={o.table} className="muted">
                    {isAdmin && <td></td>}<td>{o.label}</td><td className="num">—</td><td className="num">{fmtBytes(o.bytes)}</td><td></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      )}
      {isAdmin && data && (
        <>
          <h3 className="subhead">{tr("Принудительная очистка")}</h3>
          <p className="muted small">{tr("Если место нужно освободить срочно: отметьте данные в таблице выше и выберите срок. Журнал аудита не чистится никогда; открытые оповещения не удаляются.")}</p>
          <div className="fields">
            <label className="field narrow">
              <span className="field-label">{tr("Удалить записи старше")}</span>
              <select value={days} onChange={(e) => setDays(Number(e.target.value))}>
                {[1, 3, 7, 14, 30, 60, 90, 180, 365].map((d) => <option key={d} value={d}>{d}{" "}{tr("дн.")}</option>)}
                <option value={0}>{tr("все, за всё время")}</option>
              </select>
            </label>
            <label className="field grow">
              <span className="field-label">{tr("После удаления")}</span>
              <select value={vacuum} onChange={(e) => setVacuum(e.target.value)}>
                <option value="analyze">{tr("обновить статистику (быстро)")}</option>
                <option value="full">{tr("сжать таблицы — VACUUM FULL (вернуть место диску)")}</option>
                <option value="">{tr("ничего")}</option>
              </select>
            </label>
            <label className="field grow">
              <span className="field-label">{tr("Причина (попадёт в журнал аудита)")}</span>
              <input placeholder={tr("Причина, например «кончается место на диске»")} value={why} onChange={(e) => setWhy(e.target.value)} />
            </label>
            <button className="button danger" onClick={purge} disabled={busy || !kinds.length}>{busy ? tr("Очистка…") : tr("Очистить")}</button>
          </div>
          {days === 0 && <div className="banner warn">{tr("Будут удалены все выбранные данные, включая сегодняшние: графики и аналитика за прошлые дни станут пустыми.")}</div>}
          {vacuum === "full" && <div className="banner warn">{tr("VACUUM FULL переписывает таблицы целиком и блокирует их на время работы (от секунд до нескольких минут на больших журналах). Сбор данных в это время подождёт. Нужно свободное место примерно с размер самой таблицы.")}</div>}
          {out && <div className={`banner ${out.ok ? "" : "error"}`}>{out.text}</div>}
        </>
      )}
    </div>
  );
}

function SqlHelp() {
  const [open, setOpen] = useState(false);
  const { data } = useApi<any>(open ? "/api/admin/sql-setup" : null);
  const port = data?.port || (data?.instance ? tr("<порт экземпляра>") : 1433);
  return (
    <div className="card">
      <button className="link strong" onClick={() => setOpen(!open)}>{open ? "▾" : "▸"}{" "}{tr("Что настроить на SQL Server")}</button>
      {open && data && (
        <>
          <p className="muted small">
            {tr("Задание для администратора SQL Server. Хаб только читает базу каталога PBIRS: журнал выполнений (просмотры, время, ошибки) и права на отчёты. Без этого доступа хаб работает через REST API, но без времени выполнения и ошибок.")}
          </p>
          <table className="small"><tbody>
            <tr><td className="nowrap"><b>{tr("Логин")}</b></td><td className="mono">{data.login}</td><td>{tr("только чтение: SQL-логин или учётка AD")}</td></tr>
            <tr><td className="nowrap"><b>{tr("База")}</b></td><td className="mono">{data.database}</td><td>{tr("SELECT на ExecutionLog3, Catalog, PolicyUserRole, Users, Roles")}</td></tr>
            <tr><td className="nowrap"><b>{tr("Сеть")}</b></td><td className="mono">{data.server || tr("<сервер>")}:{port}</td>
              <td>{tr("TCP с сервера хаба. Для именованного экземпляра укажите порт в строке подключения: SERVER=хост,порт")}</td></tr>
            <tr><td className="nowrap"><b>{tr("Шифрование")}</b></td><td className="mono">Encrypt=yes</td>
              <td>{tr("имя в SERVER= как в сертификате SQL; корпоративный УЦ — в «Сертификаты УЦ»")}</td></tr>
            <tr><td className="nowrap"><b>{tr("Журнал PBIRS")}</b></td><td className="mono">EnableExecutionLogging = True</td>
              <td>{tr("свойства сервера отчётов → «Ведение журнала»")}</td></tr>
          </tbody></table>
          <div className="row" style={{ marginTop: 10 }}>
            <button className="button" onClick={() => copy(data.script)}>{tr("Скопировать SQL-скрипт")}</button>
            <button className="button" onClick={() => download("pbirs-hub-readonly.sql", data.script, "text/plain")}>{tr("Скачать .sql")}</button>
          </div>
          <p className="muted small">{tr("В скрипте подставлены логин и база из строки подключения. Задайте в нём пароль, выполните в SSMS, затем нажмите «Проверить SQL» — хаб по шагам проверит DNS, порт, вход, права на каждую таблицу и журнал выполнений.")}</p>
        </>
      )}
    </div>
  );
}
