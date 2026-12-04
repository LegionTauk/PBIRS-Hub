import { tr } from "../i18n";
import { ServerTag } from "../ServerTag";
import { reportLink } from "../servers";
import { useState } from "react";
import { Link } from "react-router-dom";
import { fmtDate } from "../api";
import { useApi } from "../hooks";
import RefreshRunDetails from "../RefreshRunDetails";

export default function Refreshes() {
  const [failed, setFailed] = useState(false);
  const { data, error } = useApi(`/api/refreshes?failed_only=${failed}`);
  return (
    <>
      <div className="row between">
        <h1>{tr("Обновления данных")}</h1>
        <label className="row"><input type="checkbox" checked={failed} onChange={(e) => setFailed(e.target.checked)} />{" "}{tr("только с ошибками")}</label>
      </div>
      {error && <div className="banner error">{error}</div>}
      {data && (
        <>
          <div className="card scroll">
            <h3>{tr("Планы обновления")}</h3>
            <table className="small">
              <thead><tr><th>{tr("Отчёт")}</th><th>{tr("План")}</th><th>{tr("Расписание")}</th><th>{tr("Владелец")}</th><th>{tr("Последний запуск")}</th><th>{tr("Статус")}</th></tr></thead>
              <tbody>
                {data.plans.map((p: any) => (
                  <tr key={p.server + p.id}>
                    <td><ServerTag id={p.server} /><Link to={reportLink(p.path, p.server)}>{p.path}</Link></td>
                    <td>{p.description}</td><td>{p.schedule}</td><td>{p.owner}</td><td>{fmtDate(p.last_run)}</td>
                    <td className={p.ok ? "good-text" : "bad-text"}>{p.last_status}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <div className="card scroll">
            <h3>{tr("История")}</h3>
            <table className="small">
              <thead><tr><th>{tr("Начало")}</th><th>{tr("Отчёт")}</th><th>{tr("Длительность")}</th><th>{tr("Статус")}</th><th>{tr("Сообщение")}</th></tr></thead>
              <tbody>
                {data.runs.map((r: any, i: number) => (
                  <tr key={i}>
                    <td>{fmtDate(r.start)}</td><td><ServerTag id={r.server} />{r.path}</td>
                    <td>{r.start && r.end ? tr("{0} с", Math.round((+new Date(r.end) - +new Date(r.start)) / 1000)) : "—"}</td>
                    <td className={r.ok ? "good-text" : "bad-text"}>{r.status}</td>
                    <td className="wrap-text">{r.message}{r.cause && <div><b>{r.cause.cause}</b> <span className="muted">{r.cause.advice}</span></div>}<RefreshRunDetails run={r} /></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      )}
    </>
  );
}
