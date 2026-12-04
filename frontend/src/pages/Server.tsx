import { tr } from "../i18n";
import { useState } from "react";
import { fmtDate } from "../api";
import { useApi } from "../hooks";
import { ServerTag } from "../ServerTag";

const LABELS: Record<string, string> = {
  cpu_percent: "CPU, %", memory_available_mb: tr("Свободная память, МБ"), memory_used_percent: tr("Память, %"),
  disk_free_percent: tr("Свободно на диске, %"),
};

function Spark({ points, label }: { points: [string, number][]; label: string }) {
  const values = points.map((p) => p[1]);
  const max = Math.max(...values, 1);
  const min = Math.min(...values, 0);
  const d = points.map((p, i) => `${(i / Math.max(points.length - 1, 1)) * 100},${30 - ((p[1] - min) / (max - min || 1)) * 28}`).join(" ");
  const last = values[values.length - 1];
  return (
    <div className="spark">
      <div className="row between small"><span>{LABELS[label] || label}</span><b>{last?.toFixed(1)}</b></div>
      <svg viewBox="0 0 100 30" preserveAspectRatio="none" role="img" aria-label={label}><polyline points={d} /></svg>
    </div>
  );
}

export default function Server() {
  const [hours, setHours] = useState(6);
  const { data, error } = useApi(`/api/server?hours=${hours}`);
  if (error) return <div className="banner error">{error}</div>;
  if (!data) return <div className="muted">{tr("Загрузка…")}</div>;
  return (
    <>
      <div className="row between">
        <h1>{tr("Сервер")}</h1>
        <select value={hours} onChange={(e) => setHours(Number(e.target.value))}>
          <option value={1}>{tr("1 час")}</option><option value={6}>{tr("6 часов")}</option><option value={24}>{tr("24 часа")}</option><option value={168}>{tr("7 дней")}</option>
        </select>
      </div>
      {Object.entries(data.metrics).map(([host, metrics]: any) => (
        <div className="card" key={host}>
          <h3>{host}</h3>
          <div className="sparks">
            {Object.entries(metrics).map(([name, pts]: any) => <Spark key={name} label={name} points={pts} />)}
          </div>
        </div>
      ))}
      {!Object.keys(data.metrics).length && <div className="banner">{tr("Агент ещё не присылал данные. Установите его на сервер PBIRS (см. agent-windows/README.md).")}</div>}
      <div className="card scroll">
        <h3>{tr("Проверки доступности")}</h3>
        <table className="small">
          <thead><tr><th>{tr("Время")}</th><th>{tr("Цель")}</th><th>{tr("Задержка")}</th><th>{tr("Ошибка")}</th></tr></thead>
          <tbody>
            {data.probes.filter((p: any) => !p.ok).slice(-50).reverse().map((p: any, i: number) => (
              <tr key={i}><td>{fmtDate(p.ts)}</td><td><ServerTag id={p.server} />{p.target}</td><td>{p.latency_ms}{" "}{tr("мс")}</td><td className="bad-text">{p.error}</td></tr>
            ))}
          </tbody>
        </table>
        {!data.probes.some((p: any) => !p.ok) && <div className="muted">{tr("Сбоев за период нет (")}{data.probes.length}{" "}{tr("проверок).")}</div>}
      </div>
      <div className="card scroll">
        <h3>{tr("Ошибки в журналах PBIRS")}</h3>
        <table className="small">
          <thead><tr><th>{tr("Время")}</th><th>{tr("Сервер")}</th><th>{tr("Файл")}</th><th>{tr("Сообщение")}</th></tr></thead>
          <tbody>
            {data.logs.map((l: any, i: number) => (
              <tr key={i}><td>{fmtDate(l.ts)}</td><td><ServerTag id={l.server} />{l.host}</td><td>{l.source}</td><td className="wrap-text mono">{l.message}</td></tr>
            ))}
          </tbody>
        </table>
      </div>
    </>
  );
}
