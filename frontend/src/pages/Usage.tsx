import { tr } from "../i18n";
import { ServerTag } from "../ServerTag";
import { reportLink } from "../servers";
import { useState } from "react";
import { Link } from "react-router-dom";
import { useApi } from "../hooks";
import { ExecTable } from "./ReportDetail";

export default function Usage() {
  const [days, setDays] = useState(30);
  const [user, setUser] = useState("");
  const { data, error } = useApi(`/api/usage?days=${days}`);
  const execs = useApi(user ? `/api/executions?hours=${days * 24}&user=${encodeURIComponent(user)}&limit=300` : null);
  return (
    <>
      <div className="row between">
        <h1>{tr("Кто что открывает")}</h1>
        <select value={days} onChange={(e) => setDays(Number(e.target.value))}>
          <option value={7}>{tr("7 дней")}</option><option value={30}>{tr("30 дней")}</option><option value={90}>{tr("90 дней")}</option>
        </select>
      </div>
      {error && <div className="banner error">{error}</div>}
      {data && (
        <div className="grid2">
          <div className="card">
            <h3>{tr("Пользователи")}</h3>
            <table className="small">
              <thead><tr><th>{tr("Пользователь")}</th><th className="num">{tr("Просмотры")}</th><th className="num">{tr("Отчётов")}</th></tr></thead>
              <tbody>
                {data.top_users.map((u: any) => (
                  <tr key={u.user} className="clickable" onClick={() => setUser(u.user)}>
                    <td>{u.user}</td><td className="num">{u.views}</td><td className="num">{u.reports}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <div className="card">
            <h3>{tr("Отчёты")}</h3>
            <table className="small">
              <thead><tr><th>{tr("Отчёт")}</th><th className="num">{tr("Просмотры")}</th><th className="num">{tr("Польз.")}</th></tr></thead>
              <tbody>
                {data.top_reports.map((r: any) => (
                  <tr key={r.server + r.path}>
                    <td><ServerTag id={r.server} /><Link to={reportLink(r.path, r.server)}>{r.path}</Link></td>
                    <td className="num">{r.views}</td><td className="num">{r.users}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}
      {user && execs.data && (
        <div className="card scroll">
          <div className="row between"><h3>{tr("Действия:")}{" "}{user}</h3><button className="link" onClick={() => setUser("")}>{tr("закрыть")}</button></div>
          <ExecTable rows={execs.data.items} showPath />
        </div>
      )}
      {data && data.unused.length > 0 && (
        <div className="card">
          <h3>{tr("Не открывались за период (")}{data.unused.length})</h3>
          <ul className="cols">{data.unused.map((u: any) => <li key={u.server + u.path}><ServerTag id={u.server} />{u.path}</li>)}</ul>
        </div>
      )}
    </>
  );
}
