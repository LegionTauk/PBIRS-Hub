import { tr } from "../i18n";
import { ServerTag } from "../ServerTag";
import { fmtDate } from "../api";
import { useApi } from "../hooks";

export default function Subscriptions() {
  const { data, error } = useApi("/api/subscriptions");
  return (
    <>
      <h1>{tr("Подписки")}</h1>
      {error && <div className="banner error">{error}</div>}
      {data && (
        <div className="card scroll">
          <table className="small">
            <thead><tr><th>{tr("Отчёт")}</th><th>{tr("Описание")}</th><th>{tr("Доставка")}</th><th>{tr("Владелец")}</th><th>{tr("Расписание")}</th><th>{tr("Последний запуск")}</th><th>{tr("Статус")}</th></tr></thead>
            <tbody>
              {data.items.map((s: any) => (
                <tr key={s.server + s.id} className={s.active ? "" : "muted"}>
                  <td><ServerTag id={s.server} />{s.path}</td><td>{s.description}</td><td>{s.delivery}</td><td>{s.owner}</td><td>{s.schedule}</td>
                  <td>{fmtDate(s.last_run)}</td>
                  <td className={s.ok ? "" : "bad-text"}>{s.active ? s.last_status : tr("отключена")}</td>
                </tr>
              ))}
            </tbody>
          </table>
          {!data.items.length && <div className="muted pad">{tr("Подписок нет.")}</div>}
        </div>
      )}
    </>
  );
}
