import { tr } from "../i18n";
import { useState } from "react";
import { Link } from "react-router-dom";
import { fmtDate } from "../api";
import { useApi } from "../hooks";
import { selectedServer, serverName, useServers } from "../servers";

function Stat({ label, value, tone, to }: { label: string; value: number | string; tone?: string; to?: string }) {
  const body = (
    <div className={`stat ${tone || ""}`}>
      <div className="stat-value">{value}</div>
      <div className="stat-label">{label}</div>
    </div>
  );
  return to ? <Link to={to} className="plain">{body}</Link> : body;
}

function Timeline({ points }: { points: { t: string; executions: number; errors: number }[] }) {
  if (!points.length) return <div className="muted">{tr("Нет выполнений за период.")}</div>;
  const max = Math.max(...points.map((p) => p.executions), 1);
  const w = 100 / points.length;
  return (
    <svg viewBox="0 0 100 40" preserveAspectRatio="none" className="timeline" role="img" aria-label={tr("Выполнения по времени")}>
      {points.map((p, i) => {
        const h = (p.executions / max) * 38;
        const he = (p.errors / max) * 38;
        return (
          <g key={p.t}>
            <title>{tr("{0}: {1} выполнений, {2} ошибок", fmtDate(p.t), p.executions, p.errors)}</title>
            <rect x={i * w + w * 0.1} y={40 - h} width={w * 0.8} height={h} className="tl-bar" />
            {p.errors > 0 && <rect x={i * w + w * 0.1} y={40 - he} width={w * 0.8} height={he} className="tl-err" />}
          </g>
        );
      })}
    </svg>
  );
}

function ServersStrip() {
  const servers = useServers();
  if (!servers.multi || selectedServer()) return null;
  const tone: Record<string, string> = { ok: "good", warn: "warn", bad: "bad" };
  return (
    <div className="card">
      <div className="row between"><h3>{tr("Серверы PBIRS")}</h3><Link to="/servers">{tr("Все серверы →")}</Link></div>
      <div className="row wrap">
        {servers.items.map((s) => (
          <span key={s.id} className={`pill ${tone[s.status] || ""}`} title={tr("{0} просмотров, {1} ошибок за 24 часа", s.views, s.errors)}>
            {s.name}: {s.views} / {s.errors}
          </span>
        ))}
      </div>
    </div>
  );
}

export default function Overview() {
  const servers = useServers();
  const [hours, setHours] = useState(24);
  const { data, error } = useApi(`/api/overview?hours=${hours}`);
  if (error) return <div className="banner error">{error}</div>;
  if (!data) return <div className="muted">{tr("Загрузка…")}</div>;
  const srv = data.server;
  const sel = selectedServer();
  return (
    <>
      <div className="row between">
        <h1>{tr("Обзор")}{servers.multi && <span className="muted"> · {sel ? serverName(servers.items, sel) : tr("все серверы")}</span>}</h1>
        <select value={hours} onChange={(e) => setHours(Number(e.target.value))}>
          <option value={24}>{tr("24 часа")}</option>
          <option value={168}>{tr("7 дней")}</option>
          <option value={720}>{tr("30 дней")}</option>
        </select>
      </div>
      <div className="stats">
        <Stat label={tr("отчётов")} value={data.reports} to="/reports" />
        <Stat label={tr("просмотров")} value={data.views} to="/usage" />
        <Stat label={tr("пользователей")} value={data.users} to="/usage" />
        <Stat label={tr("ошибок выполнения")} value={data.errors} tone={data.errors ? "bad" : "good"} to="/reports" />
        <Stat label={tr("упавших обновлений")} value={data.refresh_failed} tone={data.refresh_failed ? "bad" : "good"} to="/refreshes" />
        <Stat label={tr("упавших подписок")} value={data.subscriptions_failed} tone={data.subscriptions_failed ? "bad" : "good"} to="/subscriptions" />
        <Stat label={tr("открытых оповещений")} value={data.open_alerts} tone={data.open_alerts ? "warn" : "good"} to="/alerts" />
      </div>
      <ServersStrip />
      <div className="card">
        <h3>{tr("Выполнения и ошибки")}</h3>
        <Timeline points={data.timeline} />
      </div>
      {srv && (
        <div className="card">
          <h3>{tr("Сервер")}</h3>
          <div className="row wrap">
            {Object.entries(srv.probes).map(([k, v]: any) => (
              <span key={k} className={`pill ${v.ok ? "good" : "bad"}`} title={v.error || ""}>
                {k}: {v.ok ? tr("{0} мс", v.latency_ms) : tr("недоступен")}
              </span>
            ))}
            {srv.services.map((s: any) => (
              <span key={s.host + s.service} className={`pill ${s.status === "Running" ? "good" : "bad"}`}>
                {s.host} · {s.service}: {s.status}
              </span>
            ))}
          </div>
          {srv.collectors.length > 0 && <table className="small">
            <thead><tr><th>{tr("Сборщик")}</th><th>{tr("Последний запуск")}</th><th>{tr("Состояние")}</th></tr></thead>
            <tbody>
              {srv.collectors.map((c: any) => (
                <tr key={c.name}>
                  <td>{c.name}</td>
                  <td>{fmtDate(c.last_run)}</td>
                  <td className={!c.ok ? "bad-text" : c.error ? "warn-text" : "good-text"}>{c.ok ? (c.error || "OK") : c.error}</td>
                </tr>
              ))}
            </tbody>
          </table>}
        </div>
      )}
    </>
  );
}
