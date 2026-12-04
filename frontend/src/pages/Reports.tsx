import { tr } from "../i18n";
import { ServerTag } from "../ServerTag";
import { reportLink, withServer } from "../servers";
import { useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { fmtDate, fmtMs } from "../api";
import { useApi } from "../hooks";

export const TYPES: Record<string, string> = {
  PowerBIReport: "Power BI", Report: "Paginated", MobileReport: "Mobile", LinkedReport: "Linked",
  Dataset: tr("Набор данных"), DataSource: tr("Источник"), Kpi: "KPI", ExcelWorkbook: "Excel",
};

type SortKey = "path" | "views" | "users" | "avg_ms" | "min_ms" | "max_ms" | "errors" | "error_rate" | "last_view";

export function PeriodPicker({ days, setDays, from, setFrom, to, setTo }: {
  days: number; setDays: (v: number) => void; from: string; setFrom: (v: string) => void; to: string; setTo: (v: string) => void;
}) {
  const custom = days === 0;
  return (
    <>
      <select value={days} onChange={(e) => setDays(Number(e.target.value))} title={tr("Период")}>
        <option value={1}>{tr("1 день")}</option>
        <option value={7}>{tr("7 дней")}</option>
        <option value={30}>{tr("30 дней")}</option>
        <option value={90}>{tr("90 дней")}</option>
        <option value={0}>{tr("Свои даты…")}</option>
      </select>
      {custom && (
        <>
          <input type="date" value={from} onChange={(e) => setFrom(e.target.value)} title={tr("С")} />
          <input type="date" value={to} onChange={(e) => setTo(e.target.value)} title={tr("По")} />
        </>
      )}
    </>
  );
}

export const TZ = encodeURIComponent(Intl.DateTimeFormat().resolvedOptions().timeZone || "");

export function periodQuery(days: number, from: string, to: string): string {
  if (days === 0 && from) return `date_from=${from}${to ? `&date_to=${to}` : ""}`;
  return `days=${days || 7}`;
}

export default function Reports() {
  const [days, setDays] = useState(7);
  const [from, setFrom] = useState("");
  const [to, setTo] = useState("");
  const [q, setQ] = useState("");
  const [type, setType] = useState("");
  const [folder, setFolder] = useState("");
  const [errorsOnly, setErrorsOnly] = useState(false);
  const [issuesOnly, setIssuesOnly] = useState(false);
  const [slow, setSlow] = useState(0);
  const [used, setUsed] = useState("");
  const [sort, setSort] = useState<{ key: SortKey; desc: boolean }>({ key: "views", desc: true });

  const query = `/api/reports?${periodQuery(days, from, to)}&q=${encodeURIComponent(q)}&type=${type}`
    + `&folder=${encodeURIComponent(folder)}&errors_only=${errorsOnly}&slow_ms=${slow}&used=${used}`;
  const { data, error, loading } = useApi(query);

  const rows = useMemo(() => {
    const items = (data?.items || []).filter((r: any) => !issuesOnly || r.issues?.length);
    const { key, desc } = sort;
    items.sort((a: any, b: any) => {
      const x = a[key] ?? "", y = b[key] ?? "";
      const c = typeof x === "number" && typeof y === "number" ? x - y : String(x).localeCompare(String(y), "ru");
      return desc ? -c : c;
    });
    return items;
  }, [data, sort, issuesOnly]);

  const totals = useMemo(() => {
    const items = data?.items || [];
    const views = items.reduce((s: number, r: any) => s + r.views, 0);
    const errors = items.reduce((s: number, r: any) => s + r.errors, 0);
    return { reports: items.length, views, errors, rate: views ? Math.round((errors / views) * 1000) / 10 : 0,
      withErrors: items.filter((r: any) => r.errors).length };
  }, [data]);

  const th = (key: SortKey, label: string, num = true) => (
    <th className={`${num ? "num" : ""} sortable`} onClick={() => setSort((s) => ({ key, desc: s.key === key ? !s.desc : key !== "path" }))}>
      {label}{sort.key === key ? (sort.desc ? " ↓" : " ↑") : ""}
    </th>
  );

  const cat = data?.catalog;
  return (
    <>
      <div className="row between">
        <h1>{tr("Отчёты")}</h1>
        <div className="row wrap">
          <PeriodPicker {...{ days, setDays, from, setFrom, to, setTo }} />
          <a className="button" href={withServer(query.replace("/api/reports?", "/api/export/reports.xlsx?") + `&tz=${TZ}`)}>{tr("Выгрузить в Excel")}</a>
        </div>
      </div>
      <div className="card filters row wrap">
        <input placeholder={tr("Поиск по пути")} value={q} onChange={(e) => setQ(e.target.value)} />
        <input placeholder={tr("Папка, например /Финансы")} value={folder} onChange={(e) => setFolder(e.target.value)} />
        <select value={type} onChange={(e) => setType(e.target.value)}>
          <option value="">{tr("Все типы")}</option>
          {["PowerBIReport", "Report", "MobileReport", "LinkedReport", "ExcelWorkbook", "Dataset"].map((t) => (
            <option key={t} value={t}>{TYPES[t]}</option>
          ))}
        </select>
        <select value={slow} onChange={(e) => setSlow(Number(e.target.value))} title={tr("Максимальное время")}>
          <option value={0}>{tr("Любое время")}</option>
          <option value={5000}>{tr("Макс. дольше 5 с")}</option>
          <option value={15000}>{tr("Макс. дольше 15 с")}</option>
          <option value={60000}>{tr("Макс. дольше 1 мин")}</option>
        </select>
        <select value={used} onChange={(e) => setUsed(e.target.value)}>
          <option value="">{tr("Все")}</option>
          <option value="used">{tr("Открывали за период")}</option>
          <option value="unused">{tr("Не открывали")}</option>
        </select>
        <label className="row"><input type="checkbox" checked={errorsOnly} onChange={(e) => setErrorsOnly(e.target.checked)} />{" "}{tr("Только с ошибками")}</label>
        <label className="row"><input type="checkbox" checked={issuesOnly} onChange={(e) => setIssuesOnly(e.target.checked)} />{" "}{tr("Только с проблемами")}</label>
      </div>
      {error && <div className="banner error">{error}</div>}
      {cat && cat.error && <div className="banner error">{tr("Каталог не обновляется:")}{" "}{cat.error}</div>}
      {cat && !cat.error && cat.source === "rest" && (
        <div className="banner">{tr("Каталог загружен через REST API PBIRS, потому что база ReportServer недоступна. Время выполнения и ошибки появятся, когда заработает доступ к SQL.")}</div>
      )}
      {data && (
        <div className="stats">
          <div className="stat"><div className="stat-value">{totals.reports}</div><div className="stat-label">{tr("отчётов")}</div></div>
          <div className="stat"><div className="stat-value">{totals.views}</div><div className="stat-label">{tr("просмотров")}</div></div>
          <div className={`stat ${totals.errors ? "bad" : "good"}`}><div className="stat-value">{totals.errors}</div><div className="stat-label">{tr("просмотров с ошибкой")}</div></div>
          <div className={`stat ${totals.rate >= 5 ? "bad" : "good"}`}><div className="stat-value">{totals.rate}%</div><div className="stat-label">{tr("доля ошибок")}</div></div>
          <div className={`stat ${totals.withErrors ? "warn" : "good"}`}><div className="stat-value">{totals.withErrors}</div><div className="stat-label">{tr("отчётов с ошибками")}</div></div>
        </div>
      )}
      {data && (
        <div className="card scroll">
          <table>
            <thead>
              <tr>
                {th("path", tr("Путь"), false)}<th>{tr("Проблемы")}</th><th>{tr("Тип")}</th>{th("views", tr("Просмотры"))}{th("users", tr("Польз."))}
                {th("avg_ms", tr("Среднее"))}{th("min_ms", tr("Мин."))}{th("max_ms", tr("Макс."))}{th("errors", tr("Ошибки"))}
                {th("error_rate", tr("% ошибок"))}<th>{tr("Обновление данных")}</th>{th("last_view", tr("Последний просмотр"), false)}
              </tr>
            </thead>
            <tbody>
              {rows.map((r: any) => (
                <tr key={r.server + "|" + r.path}>
                  <td className="nowrap"><ServerTag id={r.server} /><Link to={reportLink(r.path, r.server, periodQuery(days, from, to))}>{r.path}</Link>
                    {!r.in_catalog && <span className="muted small" title={tr("Есть в журнале выполнений, но нет в загруженном каталоге")}> {tr("· нет в каталоге")}</span>}</td>
                  <td>
                    {r.issues?.length ? (
                      <Link to={reportLink(r.path, r.server, `${periodQuery(days, from, to)}&tab=analysis`)}
                        className={`badge ${r.issues[0].priority}`} title={r.issues.map((x: any) => x.title).join("\n")}>
                        {r.issues.length > 1 ? `${r.issues.length} · ` : ""}{r.issues[0].title.length > 30 ? r.issues[0].title.slice(0, 28) + "…" : r.issues[0].title}
                      </Link>
                    ) : <span className="muted">—</span>}
                  </td>
                  <td>{TYPES[r.type] || r.type || "—"}</td>
                  <td className="num">{r.views}</td>
                  <td className="num">{r.users}</td>
                  <td className="num">{fmtMs(r.avg_ms)}</td>
                  <td className="num">{fmtMs(r.min_ms)}</td>
                  <td className="num">{fmtMs(r.max_ms)}</td>
                  <td className={`num ${r.errors ? "bad-text" : ""}`}>{r.errors}</td>
                  <td className={`num ${r.error_rate >= 5 ? "bad-text" : ""}`}>{r.views ? `${r.error_rate}%` : "—"}</td>

                  <td>
                    {r.refresh ? (
                      <span className={r.refresh.ok ? "good-text" : "bad-text"} title={r.refresh.status}>
                        {r.refresh.ok ? "OK" : tr("Ошибка")} · {fmtDate(r.refresh.last_run)}
                      </span>
                    ) : "—"}
                  </td>
                  <td>{fmtDate(r.last_view)}</td>
                </tr>
              ))}
            </tbody>
          </table>
          {!rows.length && !loading && (
            <div className="muted pad">
              {cat && !cat.items
                ? tr("Каталог отчётов ещё не загружен. Список берётся из базы ReportServer (или из REST API PBIRS, если база недоступна) — проверьте сборщик «catalog» на странице «Обзор».")
                : tr("Нет отчётов по выбранным условиям. Отчёт попадает в список, если у вас есть на него права в PBIRS и выдача в хабе.")}
            </div>
          )}
          {data.total > data.items.length && <div className="muted pad">{tr("Показаны первые")}{" "}{data.items.length}{" "}{tr("из")}{" "}{data.total}{tr(", уточните фильтр.")}</div>}
        </div>
      )}
      {cat && <div className="muted small">{tr("Каталог:")}{" "}{cat.items}{" "}{tr("элементов")}{cat.synced_at ? tr(", обновлён {0}", fmtDate(cat.synced_at)) : ""}{cat.source ? ` (${cat.source === "rest" ? "REST API" : tr("база ReportServer")})` : ""}</div>}
    </>
  );
}
