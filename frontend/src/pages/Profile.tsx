import { tr } from "../i18n";
import { fmtDate, post } from "../api";
import { useMe } from "../App";
import { useApi } from "../hooks";
import ChangePassword from "./ChangePassword";

export function Avatar({ size = 36 }: { size?: number }) {
  const me = useMe();
  const initials = (me.display_name || me.username || "?").split(/\s+/).map((x) => x[0]).slice(0, 2).join("").toUpperCase();
  return me.photo ? <img className="avatar" style={{ width: size, height: size }} src={me.photo.url} alt="" />
    : <span className="avatar initials" style={{ width: size, height: size, fontSize: size * 0.4 }}>{initials}</span>;
}

export default function Profile() {
  const me = useMe();
  const { data, reload } = useApi<any>("/auth/sessions");
  const SRC: Record<string, string> = { keycloak: "Keycloak", ad: "Active Directory" };
  return (
    <>
      <h1>{tr("Профиль")}</h1>
      <div className="card row">
        <Avatar size={72} />
        <div>
          <div className="strong">{me.display_name}</div>
          <div className="muted small">{me.username} · {me.auth_method}{me.mfa ? " · MFA" : ""}</div>
          <div className="muted small">{me.photo ? tr("Фото из {0}, обновлено {1}", SRC[me.photo.source] || me.photo.source, fmtDate(me.photo.updated_at)) : tr("Фото нет")}</div>
        </div>
      </div>
      <div className="card">
        <div className="row between"><h3>{tr("Мои сессии")}</h3>
          <button className="button" onClick={async () => { await post("/auth/sessions/terminate-others"); reload(); }}>{tr("Завершить остальные")}</button></div>
        <table className="small">
          <thead><tr><th>{tr("Способ")}</th><th>IP</th><th>{tr("Браузер")}</th><th>{tr("Начало")}</th><th>{tr("Активность")}</th></tr></thead>
          <tbody>{data?.items.map((s: any) => (
            <tr key={s.id}><td>{s.method}{s.current ? tr(" (эта)") : ""}</td><td>{s.ip}</td><td className="wrap-text">{s.ua}</td>
              <td>{fmtDate(new Date(s.created * 1000).toISOString())}</td><td>{fmtDate(new Date(s.last * 1000).toISOString())}</td></tr>
          ))}</tbody>
        </table>
      </div>
      {me.local && <ChangePassword forced={false} />}
    </>
  );
}
