import { locale, tr } from "../i18n";
import { ServerTag } from "../ServerTag";
import { type ReactNode, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { useServers } from "../servers";
import { fmtDate, fmtMs, post } from "../api";
import { useApi } from "../hooks";
import RefreshRunDetails from "../RefreshRunDetails";
import { PeriodPicker, TZ, TYPES, periodQuery } from "./Reports";

export function ExecTable({ rows, showPath }: { rows: any[]; showPath?: boolean }) {
  return (
    <table className="small">
      <thead>
        <tr>
          <th>{tr("Начало")}</th>{showPath && <th>{tr("Отчёт")}</th>}<th>{tr("Пользователь")}</th><th>{tr("Действие")}</th><th className="num">{tr("Всего")}</th>
          <th className="num">{tr("Данные")}</th><th className="num">{tr("Обработка")}</th><th className="num">{tr("Рендеринг")}</th>
          <th>{tr("Формат")}</th><th>{tr("Статус")}</th>
        </tr>
      </thead>
      <tbody>
        {rows.map((e, i) => (
          <tr key={e.execution_id + e.action + i}>
            <td>{fmtDate(e.start)}</td>
            {showPath && <td><ServerTag id={e.server} />{e.path}</td>}
            <td>{e.user}</td>
            <td>{e.action}</td>
            <td className="num">{fmtMs(e.duration_ms)}</td>
            <td className="num">{fmtMs(e.data_ms)}</td>
            <td className="num">{fmtMs(e.processing_ms)}</td>
            <td className="num">{fmtMs(e.rendering_ms)}</td>
            <td>{e.format}</td>
            <td className={e.status === "rsSuccess" ? "" : "bad-text"}>{e.status}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

function Bar({ value, max, bad }: { value: number; max: number; bad?: boolean }) {
  const w = max ? Math.max(2, Math.round((value / max) * 100)) : 0;
  return <div className="bar"><div className={`bar-fill ${bad ? "bad" : ""}`} style={{ width: `${w}%` }} /></div>;
}

const PHASES: [string, string][] = [["data_ms", tr("Получение данных")], ["processing_ms", tr("Обработка")], ["rendering_ms", tr("Отрисовка")]];
const PRIO: Record<string, string> = { high: tr("Высокий"), medium: tr("Средний"), low: tr("Низкий"), info: tr("Для сведения") };
const CATS: Record<string, string> = {
  data: tr("Источник данных"), timeout: tr("Тайм‑аут"), client: tr("Пользователь прервал"), params: tr("Параметры"), access: tr("Доступ"),
  render: tr("Рендеринг"), server: tr("Сервер отчётов"), other: tr("Прочее"),
};
const TABS: [string, string][] = [["analysis", tr("Анализ и рекомендации")], ["visits", tr("Посещения и ошибки")], ["logs", tr("Журналы PBIRS")], ["refresh", tr("Обновления и подписки")]];

function Conclusion({ items }: { items: any[] }) {
  return (
    <ul className="insights">
      {items.map((x: any, i: number) => <li key={i} className={`insight ${x.level === "action" ? "good" : x.level}`}>{x.text}</li>)}
    </ul>
  );
}

function Recommendations({ recs, pq }: { recs: any[]; pq: string }) {
  if (!recs.length) return <div className="muted">{tr("Проблем не найдено.")}</div>;
  return (
    <>
      {recs.map((r: any, i: number) => (
        <div key={i} className={`rec ${r.priority}`}>
          <div><span className={`badge ${r.priority}`}>{PRIO[r.priority]}</span> <b>{r.title}</b></div>
          <div className="muted">{r.detail}</div>
          <div><b>{tr("Что сделать:")}</b> {r.action}</div>
        </div>
      ))}
      <div className="muted small">{tr("Период рекомендаций совпадает с выбранным (")}{pq.startsWith("days=") ? tr("{0} дн.", pq.split("&")[0].slice(5)) : tr("свои даты")}).</div>
    </>
  );
}

type Explain = { text: string; model: string | null; source: "internal" | "fallback" | "rules"; masked?: boolean; reasons?: string[] };

function AiButton({ path, server, days, from, to }: { path: string; server: string; days: number; from: string; to: string }) {
  const [llm, setLlm] = useState<{ busy?: boolean; r?: Explain; error?: string }>({});
  async function explain() {
    setLlm({ busy: true });
    try {
      const body: any = { path, server, days: days || 7 };
      if (days === 0 && from) { body.date_from = from; if (to) body.date_to = to; }
      setLlm({ r: await post<Explain>("/api/reports/explain", body) });
    } catch (e: any) { setLlm({ error: String(e.message || e) }); }
  }
  const r = llm.r;
  const title = !r ? "" : r.source === "rules" ? tr("Разбор по правилам (без ИИ)")
    : r.source === "fallback" ? tr("Вывод ИИ — запасная модель {0}", r.model) : tr("Вывод ИИ ({0})", r.model);
  return (
    <>
      <button className="button" disabled={llm.busy} onClick={explain}>{llm.busy ? tr("Анализируем…") : tr("Вывод от ИИ по журналам и ошибкам")}</button>
      {r && (
        <div className="insight">
          <b>{title}:</b><div className="llm-answer">{r.text}</div>
          {r.source === "fallback" && r.masked && <div className="muted small">{tr("Логины, серверы и адреса были скрыты от внешней модели и подставлены обратно в ответ.")}</div>}
          {r.source === "rules" && !!r.reasons?.length && <div className="muted small">{tr("ИИ не использовался:")}{" "}{r.reasons.join("; ")}{tr(". Подключить модель — «Настройки → LLM».")}</div>}
          {r.source === "fallback" && !!r.reasons?.length && <div className="muted small">{r.reasons.join("; ")}</div>}
        </div>
      )}
      {llm.error && <div className="banner error">{llm.error}</div>}
    </>
  );
}

function AnalysisTab({ data, pq, ai }: { data: any; pq: string; ai: ReactNode }) {
  const a = data.analytics;
  const dg = data.diagnosis;
  const phaseTotal = PHASES.reduce((s, [k]) => s + (a.phases[k] || 0), 0);
  const trendMax = Math.max(1, ...a.trend.map((t: any) => t.runs));
  return (
    <>
      <div className="grid2">
        <div className="card">
          <h3>{tr("Рекомендации")}</h3>
          <Recommendations recs={data.recommendations} pq={pq} />
        </div>
        <div className="card">
          <h3>{tr("Выводы")}</h3>
          <Conclusion items={a.insights} />
          <h3 style={{ marginTop: 14 }}>{tr("По журналам PBIRS")}</h3>
          <Conclusion items={dg.conclusion} />
          <div style={{ marginTop: 10 }}>{ai}</div>
        </div>
      </div>
      <div className="grid2">
        <div className="card">
          <h3>{tr("Куда уходит время (среднее успешного выполнения)")}</h3>
          {phaseTotal ? PHASES.map(([k, label]) => (
            <div key={k} className="phase-row">
              <span>{label}</span><Bar value={a.phases[k]} max={phaseTotal} />
              <span className="num">{fmtMs(a.phases[k])} · {Math.round((a.phases[k] / phaseTotal) * 100)}%</span>
            </div>
          )) : <div className="muted">{tr("Нет успешных выполнений за период.")}</div>}
          {a.actions.length > 1 && (
            <table className="small" style={{ marginTop: 12 }}>
              <thead><tr><th>{tr("Действие")}</th><th className="num">{tr("Запусков")}</th><th className="num">{tr("Среднее")}</th><th className="num">{tr("Мин.")}</th><th className="num">{tr("Макс.")}</th><th className="num">95%</th></tr></thead>
              <tbody>
                {a.actions.map((x: any) => (
                  <tr key={x.action}><td>{x.action}</td><td className="num">{x.count}</td><td className="num">{fmtMs(x.avg_ms)}</td>
                    <td className="num">{fmtMs(x.min_ms)}</td><td className="num">{fmtMs(x.max_ms)}</td><td className="num">{fmtMs(x.p95_ms)}</td></tr>
                ))}
              </tbody>
            </table>
          )}
        </div>
        <div className="card">
          <h3>{tr("По дням")}</h3>
          <table className="small">
            <thead><tr><th>{tr("День")}</th><th>{tr("Запуски")}</th><th className="num">{tr("Ошибки")}</th><th className="num">{tr("Среднее")}</th><th className="num">{tr("Макс.")}</th></tr></thead>
            <tbody>
              {a.trend.map((t: any) => (
                <tr key={t.day}>
                  <td>{new Date(t.day).toLocaleDateString(locale)}</td>
                  <td><div className="row"><Bar value={t.runs} max={trendMax} bad={t.errors > 0} /><span className="num">{t.runs}</span></div></td>
                  <td className={`num ${t.errors ? "bad-text" : ""}`}>{t.errors}</td>
                  <td className="num">{fmtMs(t.avg_ms)}</td><td className="num">{fmtMs(t.max_ms)}</td>
                </tr>
              ))}
            </tbody>
          </table>
          {!a.trend.length && <div className="muted">{tr("За период отчёт не открывали.")}</div>}
        </div>
      </div>
    </>
  );
}

function VisitsTab({ path, pq, data }: { path: string; pq: string; data: any }) {
  const [user, setUser] = useState("");
  const [errorsOnly, setErrorsOnly] = useState(false);
  const [category, setCategory] = useState("");
  const [status, setStatus] = useState("");
  const qs = `report=${encodeURIComponent(path)}&${pq}&user=${encodeURIComponent(user)}&errors_only=${errorsOnly}&category=${category}&status=${encodeURIComponent(status)}`;
  const ex = useApi(`/api/executions?${qs}&limit=1000`);
  const a = data.analytics;
  return (
    <>
      <div className="card filters row wrap">
        <input placeholder={tr("Пользователь")} value={user} onChange={(e) => setUser(e.target.value)} />
        <select value={category} onChange={(e) => { setCategory(e.target.value); setStatus(""); }}>
          <option value="">{tr("Любой результат")}</option>
          {Object.entries(CATS).map(([k, v]) => <option key={k} value={k}>{tr("Ошибка:")}{" "}{v}</option>)}
        </select>
        <label className="row"><input type="checkbox" checked={errorsOnly} onChange={(e) => setErrorsOnly(e.target.checked)} />{" "}{tr("Только ошибки")}</label>
        {status && <span className="chip">{tr("код")}{" "}{status} <button className="link" onClick={() => setStatus("")}>×</button></span>}
        <span className="spacer" />
        <a className="button primary" href={`/api/export/executions.xlsx?${qs}&tz=${TZ}`}>{tr("Выгрузить в Excel")}</a>
      </div>
      <div>
        <div className="card scroll">
          <h3>{tr("Ошибки по типам и что с ними делать")}</h3>
          {a.errors.length ? (
            <table className="small">
              <thead><tr><th>{tr("Тип")}</th><th>{tr("Код")}</th><th className="num">{tr("Кол-во")}</th><th>{tr("Что значит и что делать")}</th><th>{tr("Кого затронуло")}</th><th>{tr("Последняя")}</th></tr></thead>
              <tbody>
                {a.errors.map((e: any) => (
                  <tr key={e.status} className="clickable" title={tr("Показать только эти ошибки")} onClick={() => { setStatus(e.status); setCategory(""); }}>
                    <td className={e.category === "client" ? "warn-text" : "bad-text"}>{e.category_label}</td>
                    <td><code>{e.status}</code></td><td className="num">{e.count}</td>
                    <td>{e.meaning} <span className="muted">{e.advice}</span></td>
                    <td>{e.users}{" "}{tr("польз.")}{e.top_users.length ? `: ${e.top_users.join(", ")}` : ""}</td>
                    <td>{fmtDate(e.last)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          ) : <div className="muted">{tr("Ошибок за период нет.")}</div>}
        </div>
        <div className="card scroll">
          <h3>{tr("Кто открывал")}</h3>
          <table className="small">
            <thead><tr><th>{tr("Пользователь")}</th><th className="num">{tr("Просмотры")}</th><th className="num">{tr("С ошибкой")}</th><th>{tr("Последний")}</th></tr></thead>
            <tbody>
              {data.users.map((u: any) => (
                <tr key={u.user} className="clickable" onClick={() => setUser(u.user)} title={tr("Показать только этого пользователя")}>
                  <td>{u.user}</td><td className="num">{u.views}</td>
                  <td className={`num ${u.errors ? "bad-text" : ""}`}>{u.errors}</td><td>{fmtDate(u.last)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>
      {ex.error && <div className="banner error">{ex.error}</div>}
      {ex.data && (
        <div className="card scroll">
          <h3>{tr("Запуски:")}{" "}{ex.data.total}</h3>
          <table className="small">
            <thead>
              <tr><th>{tr("Начало")}</th><th>{tr("Пользователь")}</th><th>{tr("Действие")}</th><th className="num">{tr("Всего")}</th><th className="num">{tr("Данные")}</th>
                <th className="num">{tr("Обработка")}</th><th className="num">{tr("Отрисовка")}</th><th>{tr("Формат")}</th><th>{tr("Результат")}</th></tr>
            </thead>
            <tbody>
              {ex.data.items.map((e: any, i: number) => (
                <tr key={e.execution_id + e.action + i}>
                  <td>{fmtDate(e.start)}</td><td>{e.user}</td><td>{e.action}</td>
                  <td className="num">{fmtMs(e.duration_ms)}</td><td className="num">{fmtMs(e.data_ms)}</td>
                  <td className="num">{fmtMs(e.processing_ms)}</td><td className="num">{fmtMs(e.rendering_ms)}</td><td>{e.format}</td>
                  <td className={e.error ? (e.error.category === "client" ? "warn-text" : "bad-text") : "good-text"} title={e.error ? `${e.error.meaning} ${e.error.advice}` : ""}>
                    {e.error ? `${e.error.category_label} (${e.status})` : "OK"}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
          {!ex.data.items.length && <div className="muted pad">{tr("Ничего не найдено.")}</div>}
          {ex.data.total > ex.data.items.length && <div className="muted pad">{tr("Показаны последние")}{" "}{ex.data.items.length}{" "}{tr("из")}{" "}{ex.data.total}{tr("; все строки — в выгрузке Excel.")}</div>}
        </div>
      )}
    </>
  );
}

function LogsTab({ path, pq, ai }: { path: string; pq: string; ai: ReactNode }) {
  const [level, setLevel] = useState("");
  const [cause, setCause] = useState("");
  const [q, setQ] = useState("");
  const { data, error, loading } = useApi(`/api/reports/logs?path=${encodeURIComponent(path)}&${pq}&level=${level}&cause=${cause}&q=${encodeURIComponent(q)}`);
  if (error) return <div className="banner error">{error}</div>;
  if (!data) return <div className="muted">{loading ? tr("Загрузка журналов…") : ""}</div>;
  const an = data.analysis;
  return (
    <>
      <div className="grid2">
        <div className="card">
          <h3>{tr("Вывод по журналам")}</h3>
          <Conclusion items={an.conclusion} />
          <div style={{ marginTop: 10 }}>{ai}</div>
          <div className="muted small" style={{ marginTop: 8 }}>
            {an.errors}{" "}{tr("ошибок и")}{" "}{an.warnings}{" "}{tr("предупреждений за период;")}{" "}{an.linked}{" "}{tr("записей называют отчёт явно")}
            {data.unlinked_included ? tr(", остальные — ошибки сервера в ту же минуту, что и сбои отчёта") : ""}.
            {an.agent.last_log ? tr(" Последняя запись от агента: {0}.", fmtDate(an.agent.last_log)) : ""}
          </div>
        </div>
        <div className="card scroll">
          <h3>{tr("Причины")}</h3>
          {an.causes.length ? (
            <table className="small">
              <thead><tr><th>{tr("Причина")}</th><th className="num">{tr("Раз")}</th><th>{tr("Откуда")}</th><th>{tr("Что сделать")}</th></tr></thead>
              <tbody>
                {an.causes.map((c: any) => (
                  <tr key={c.key} className="clickable" onClick={() => setCause(c.key)} title={tr("Показать эти записи")}>
                    <td className="bad-text">{c.cause}</td><td className="num">{c.count}</td><td>{c.source}</td><td>{c.advice}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          ) : <div className="muted">{tr("Известных причин не найдено.")}</div>}
          {an.unknown.length > 0 && (
            <>
              <h3 style={{ marginTop: 12 }}>{tr("Повторяющиеся ошибки без известного шаблона")}</h3>
              {an.unknown.slice(0, 5).map((u: any, i: number) => (
                <div key={i} className="log-line"><b>{u.count}{" "}{tr("раз:")}</b> {u.example}</div>
              ))}
            </>
          )}
        </div>
      </div>
      <div className="card filters row wrap">
        <select value={level} onChange={(e) => setLevel(e.target.value)}>
          <option value="">{tr("Все записи")}</option><option value="ERROR">{tr("Только ошибки")}</option><option value="WARN">{tr("Только предупреждения")}</option><option value="INFO">{tr("Ход обновлений и прочие сведения")}</option>
        </select>
        <select value={cause} onChange={(e) => setCause(e.target.value)}>
          <option value="">{tr("Любая причина")}</option>
          {an.causes.filter((c: any) => c.source === tr("журналы PBIRS")).map((c: any) => <option key={c.key} value={c.key}>{c.cause.slice(0, 60)}</option>)}
        </select>
        <input placeholder={tr("Поиск по тексту")} value={q} onChange={(e) => setQ(e.target.value)} />
        <span className="spacer" />
        <a className="button" href={`/api/export/executions.xlsx?report=${encodeURIComponent(path)}&${pq}&tz=${TZ}`}>{tr("Выгрузить в Excel")}</a>
      </div>
      <div className="card">
        <h3>{tr("Записи журналов:")}{" "}{data.total}</h3>
        {data.items.map((l: any) => (
          <details key={l.id} className="log-entry">
            <summary>
              <span className={l.level === "ERROR" ? "bad-text" : l.level === "WARN" ? "warn-text" : "muted"}>{l.level}</span>{" "}
              <span className="muted">{fmtDate(l.ts)} · {l.host} · {l.source}{l.linked ? "" : tr(" · рядом по времени")}</span>{" "}
              {l.cause && <b>{l.cause.cause} </b>}
              <span>{l.summary}</span>
            </summary>
            {l.cause && <div className="insight good">{tr("Что сделать:")}{" "}{l.cause.advice}</div>}
            <pre className="log-line">{l.message}</pre>
          </details>
        ))}
        {!data.items.length && <div className="muted">{tr("Записей нет.")}</div>}
      </div>
    </>
  );
}

function RefreshTab({ data }: { data: any }) {
  return (
    <>
      <div className="card scroll">
        <h3>{tr("Обновления данных")}</h3>
        <table className="small">
          <thead><tr><th>{tr("Начало")}</th><th>{tr("Конец")}</th><th>{tr("Статус")}</th><th>{tr("Причина и что сделать")}</th></tr></thead>
          <tbody>
            {data.refreshes.map((r: any, i: number) => (
              <tr key={i} title={r.message}>
                <td>{fmtDate(r.start)}</td><td>{fmtDate(r.end)}</td>
                <td className={r.ok ? "good-text" : "bad-text"}>{r.status}{!r.ok && r.message ? `: ${r.message.slice(0, 300)}` : ""}<RefreshRunDetails run={r} /></td>
                <td>{r.cause ? <><b>{r.cause.cause}</b> <span className="muted">{r.cause.advice}</span></> : r.ok ? "" : "—"}</td>
              </tr>
            ))}
          </tbody>
        </table>
        {!data.refreshes.length && <div className="muted">{tr("Нет плана обновления.")}</div>}
      </div>
      <div className="card scroll">
        <h3>{tr("Подписки")}</h3>
        {data.subscriptions.length ? (
          <table className="small">
            <thead><tr><th>{tr("Описание")}</th><th>{tr("Владелец")}</th><th>{tr("Расписание")}</th><th>{tr("Последний запуск")}</th><th>{tr("Статус")}</th></tr></thead>
            <tbody>
              {data.subscriptions.map((s: any) => (
                <tr key={s.id}>
                  <td>{s.description}</td><td>{s.owner}</td><td>{s.schedule}</td><td>{fmtDate(s.last_run)}</td>
                  <td className={s.ok ? "" : "bad-text"}>{s.last_status}</td>
                </tr>
              ))}
            </tbody>
          </table>
        ) : <div className="muted">{tr("Подписок нет.")}</div>}
      </div>
    </>
  );
}

export default function ReportDetail() {
  const servers = useServers();
  const [params, setParams] = useSearchParams();
  const path = params.get("path") || "";
  const server = params.get("server") || "default";  // отчёт определяется сервером и путём
  const tab = params.get("tab") || "analysis";
  const initFrom = params.get("date_from") || "";
  const [days, setDays] = useState(initFrom ? 0 : Number(params.get("days") || 30));
  const [from, setFrom] = useState(initFrom);
  const [to, setTo] = useState(params.get("date_to") || "");
  const pq = `${periodQuery(days, from, to)}&server=${encodeURIComponent(server)}`;
  const { data, error } = useApi(`/api/reports/detail?path=${encodeURIComponent(path)}&${pq}`);
  if (error) return <div className="banner error">{error}</div>;
  if (!data) return <div className="muted">{tr("Загрузка…")}</div>;
  const a = data.analytics;
  const d = a.duration;
  const ai = <AiButton path={path} server={server} days={days} from={from} to={to} />;
  const setTab = (t: string) => { const n = new URLSearchParams(params); n.set("tab", t); setParams(n, { replace: true }); };
  const issues = data.recommendations.filter((r: any) => r.priority === "high" || r.priority === "medium").length;
  return (
    <>
      <div className="row between">
        <div>
          <h1>{data.item.name}</h1>
          <div className="muted">{data.item.server_name && servers.multi ? `${data.item.server_name} · ` : ""}{path} · {TYPES[data.item.type] || data.item.type || "—"} · {fmtDate(data.from)} — {fmtDate(data.to)}</div>
        </div>
        <div className="row wrap">
          <PeriodPicker {...{ days, setDays, from, setFrom, to, setTo }} />
          <a className="button" href={`/api/export/executions.xlsx?report=${encodeURIComponent(path)}&${pq}&tz=${TZ}`} title={tr("Анализ, посещения, ошибки и журналы — в одном файле")}>{tr("Выгрузить в Excel")}</a>
        </div>
      </div>

      <div className="stats">
        <div className="stat"><div className="stat-value">{a.views}</div><div className="stat-label">{tr("просмотров ·")}{" "}{a.users}{" "}{tr("польз.")}</div></div>
        <div className="stat"><div className="stat-value">{fmtMs(d.avg_ms)}</div><div className="stat-label">{tr("среднее время")}</div></div>
        <div className="stat good"><div className="stat-value">{fmtMs(d.min_ms)}</div><div className="stat-label">{tr("минимум")}</div></div>
        <div className="stat warn"><div className="stat-value">{fmtMs(d.max_ms)}</div><div className="stat-label">{tr("максимум")}</div></div>
        <div className="stat"><div className="stat-value">{fmtMs(d.p95_ms)}</div><div className="stat-label">{tr("95% просмотров быстрее")}</div></div>
        <div className={`stat ${a.error_rate >= 5 ? "bad" : "good"}`}><div className="stat-value">{a.error_rate}%</div><div className="stat-label">{tr("просмотров с ошибкой (")}{a.error_runs})</div></div>
        <div className={`stat ${data.diagnosis.errors ? "bad" : "good"}`}><div className="stat-value">{data.diagnosis.errors}</div><div className="stat-label">{tr("ошибок в журналах PBIRS")}</div></div>
      </div>

      <div className="tabs report-tabs">
        {TABS.map(([k, label]) => (
          <button key={k} className={tab === k ? "active" : ""} onClick={() => setTab(k)}>
            {label}{k === "analysis" && issues ? <span className="badge high">{issues}</span> : null}
            {k === "logs" && data.diagnosis.errors ? <span className="badge high">{data.diagnosis.errors}</span> : null}
          </button>
        ))}
      </div>
      {tab === "analysis" && <AnalysisTab data={data} pq={pq} ai={ai} />}
      {tab === "visits" && <VisitsTab path={path} pq={pq} data={data} />}
      {tab === "logs" && <LogsTab path={path} pq={pq} ai={ai} />}
      {tab === "refresh" && <RefreshTab data={data} />}
    </>
  );
}
