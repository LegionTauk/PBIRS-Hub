import { useState } from "react";
import { api, fmtDate } from "./api";
import { tr } from "./i18n";

// Упавший запуск обновления: полный текст ошибки (как «Показать сведения об ошибке» в PBIRS)
// и журнал обновления — строки журналов PBIRS за время запуска, подгружаются по раскрытию.
export default function RefreshRunDetails({ run }: { run: any }) {
  const [log, setLog] = useState<any>(null);
  const [error, setError] = useState<string | null>(null);
  if (run.ok) return null;

  const load = (open: boolean) => {
    if (!open || log || !run.id) return;
    api(`/api/refreshes/log?id=${encodeURIComponent(run.id)}&server=${encodeURIComponent(run.server || "default")}`)
      .then(setLog)
      .catch((e) => setError(String(e.message || e)));
  };

  return (
    <div className="refresh-run">
      {run.error && <div><b>{tr("Первая ошибка:")}</b>{" "}{run.error}</div>}
      {run.details ? (
        <details className="log-entry">
          <summary>{tr("Полный текст ошибки")}{run.session_id ? <span className="muted"> · SessionID {run.session_id}</span> : null}</summary>
          <pre className="log-line">{run.details}</pre>
        </details>
      ) : (
        <div className="muted">{tr("PBIRS не передал полный текст ошибки. Он подтянется из базы ReportServer, если у учётки хаба есть SELECT на dbo.SubscriptionHistory.")}</div>
      )}
      <details className="log-entry" onToggle={(e) => load((e.target as HTMLDetailsElement).open)}>
        <summary>{tr("Журнал обновления")}</summary>
        {error && <div className="banner error">{error}</div>}
        {!log && !error && <div className="muted">{tr("Загрузка…")}</div>}
        {log && (
          <>
            {log.items.map((l: any) => (
              <details key={l.id} className="log-entry">
                <summary>
                  <span className={l.level === "ERROR" ? "bad-text" : l.level === "WARN" ? "warn-text" : "muted"}>{l.level}</span>{" "}
                  <span className="muted">{fmtDate(l.ts)} · {l.host} · {l.source}</span>{" "}
                  {l.cause && <b>{l.cause.cause} </b>}
                  <span>{l.summary}</span>
                </summary>
                {l.cause && <div className="insight good">{tr("Что сделать:")}{" "}{l.cause.advice}</div>}
                <pre className="log-line">{l.message}</pre>
              </details>
            ))}
            {!log.items.length && (
              <div className="muted">
                {log.agent?.connected
                  ? tr("В журналах PBIRS за время этого обновления записей нет.")
                  : tr("Журналы PBIRS в хаб не поступают: установите агент хаба на сервер PBIRS («Администрирование → Агенты»).")}
              </div>
            )}
          </>
        )}
      </details>
    </div>
  );
}
