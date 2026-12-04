import { tr } from "../i18n";
import { ServerTag } from "../ServerTag";
import { useState } from "react";
import { fmtDate } from "../api";
import { useApi } from "../hooks";

const KINDS: Record<string, string> = {
  refresh_failed: tr("Обновление данных"), subscription_failed: tr("Подписка"), slow_report: tr("Медленный отчёт"),
  server_unavailable: tr("Сервер недоступен"), service_down: tr("Служба"), agent_silent: tr("Агент молчит"), high_cpu: tr("Нагрузка CPU"),
};

export default function Alerts() {
  const [open, setOpen] = useState(true);
  const { data, error } = useApi(`/api/alerts?open_only=${open}`);
  return (
    <>
      <div className="row between">
        <h1>{tr("Оповещения")}</h1>
        <label className="row"><input type="checkbox" checked={open} onChange={(e) => setOpen(e.target.checked)} />{" "}{tr("только открытые")}</label>
      </div>
      {error && <div className="banner error">{error}</div>}
      {data && (
        <div className="card">
          <table className="small">
            <thead><tr><th>{tr("Важность")}</th><th>{tr("Тип")}</th><th>{tr("Объект")}</th><th>{tr("Сообщение")}</th><th>{tr("Впервые")}</th><th>{tr("Последний раз")}</th></tr></thead>
            <tbody>
              {data.items.map((a: any) => (
                <tr key={a.id} className={a.resolved ? "muted" : ""}>
                  <td><span className={`pill ${a.severity === "critical" ? "bad" : "warn"}`}>{a.severity}</span></td>
                  <td>{KINDS[a.kind] || a.kind}</td><td><ServerTag id={a.server} />{a.path || tr("сервер")}</td><td className="wrap-text">{a.message}</td>
                  <td>{fmtDate(a.first_at)}</td><td>{fmtDate(a.last_at)}</td>
                </tr>
              ))}
            </tbody>
          </table>
          {!data.items.length && <div className="muted pad">{tr("Оповещений нет.")}</div>}
        </div>
      )}
    </>
  );
}
