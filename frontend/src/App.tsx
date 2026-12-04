import { LangSwitch } from "./LangSwitch";
import { tr } from "./i18n";
import { createContext, useCallback, useContext, useEffect, useState } from "react";
import { NavLink, Navigate, Route, Routes, useLocation } from "react-router-dom";
import { api, post, type Me } from "./api";
import Login from "./pages/Login";
import Overview from "./pages/Overview";
import Reports from "./pages/Reports";
import ReportDetail from "./pages/ReportDetail";
import Refreshes from "./pages/Refreshes";
import Subscriptions from "./pages/Subscriptions";
import Usage from "./pages/Usage";
import Alerts from "./pages/Alerts";
import Server from "./pages/Server";
import Servers from "./pages/Servers";
import { ServersContext, selectedServer, setSelectedServer, type ServersInfo } from "./servers";
import Admin from "./pages/Admin";
import Toolkit from "./pages/Toolkit";
import Settings from "./pages/Settings";
import ChangePassword from "./pages/ChangePassword";
import Profile, { Avatar } from "./pages/Profile";

const MeContext = createContext<Me | null>(null);
export const useMe = () => useContext(MeContext)!;

export default function App() {
  const [me, setMe] = useState<Me | null>(null);
  const [srv, setSrv] = useState<Omit<ServersInfo, "reload">>({ items: [], multi: false });
  const loc = useLocation();

  useEffect(() => {
    api<Me>("/auth/me").then(setMe).catch(() => setMe({ authenticated: false, methods: { local: true, oidc: false, password: false } }));
  }, []);

  const loadServers = useCallback(() => {
    api<{ items: any[]; multi: boolean }>("/api/servers")
      .then((d) => {
        setSrv({ items: d.items, multi: d.multi });
        const sel = selectedServer();
        if (sel && !d.items.some((s) => s.id === sel)) { setSelectedServer(""); location.reload(); }  // сервер удалили
      })
      .catch(() => setSrv({ items: [], multi: false }));
  }, []);
  const canMonitor = !!me?.authenticated && !!(me.roles?.admin || me.roles?.auditor || me.roles?.analyst);
  useEffect(() => { if (canMonitor) loadServers(); }, [canMonitor, loadServers]);

  if (loc.pathname === "/login") return <Login methods={me?.methods} />;
  if (loc.pathname === "/password" && sessionStorage.getItem("hub_change")) return <ChangePassword forced />;
  if (!me) return <div className="center muted">{tr("Загрузка…")}</div>;
  if (!me.authenticated) {
    window.location.href = `/auth/login?next=${encodeURIComponent(loc.pathname + loc.search)}`;
    return null;
  }
  const r = me.roles!;
  const hasAccess = r.admin || r.auditor || r.analyst;

  async function logout() {
    const res = await post<{ redirect: string }>("/auth/logout");
    window.location.href = res.redirect;
  }

  return (
    <MeContext.Provider value={me}>
      <ServersContext.Provider value={{ ...srv, reload: loadServers }}>
      <div className="layout">
        <aside className="nav">
          <div className="brand">PBIRS Hub</div>
          {hasAccess && srv.multi && (
            <select className="server-select" value={selectedServer()} title={tr("Сервер PBIRS")}
              onChange={(e) => { setSelectedServer(e.target.value); location.reload(); }}>
              <option value="">{tr("Все серверы ({0})", srv.items.length)}</option>
              {srv.items.map((s) => <option key={s.id} value={s.id}>{s.name}</option>)}
            </select>
          )}
          {hasAccess && (
            <>
              <NavLink to="/" end>{tr("Обзор")}</NavLink>
              {(srv.multi || r.admin) && <NavLink to="/servers">{tr("Серверы")}</NavLink>}
              <NavLink to="/reports">{tr("Отчёты")}</NavLink>
              <NavLink to="/refreshes">{tr("Обновления данных")}</NavLink>
              <NavLink to="/subscriptions">{tr("Подписки")}</NavLink>
              <NavLink to="/usage">{tr("Кто что открывает")}</NavLink>
              <NavLink to="/alerts">{tr("Оповещения")}</NavLink>
            </>
          )}
          {r.auditor && <NavLink to="/server">{tr("Сервер")}</NavLink>}
          {r.toolkit && <NavLink to="/toolkit">{tr("Набор для .pbix")}</NavLink>}
          {r.auditor && <NavLink to="/admin">{tr("Администрирование")}</NavLink>}
          {r.auditor && <NavLink to="/settings">{tr("Настройки")}</NavLink>}
          <div className="spacer" />
          <div className="who">
            <NavLink to="/profile" className="who-link"><Avatar size={32} /><span>{me.display_name}</span></NavLink>
            <div className="muted small">
              {me.username} · {{ oidc: "Keycloak", ldap: tr("пароль AD"), local: tr("локальная учётка") }[me.auth_method || ""] || me.auth_method}
              {me.mfa ? " · MFA" : ""}
            </div>
            <button className="link" onClick={logout}>{tr("Выйти")}</button>
            <LangSwitch />
          </div>
        </aside>
        <main className="main">
          {me.admin_needs_mfa && (
            <div className="banner warn">
              {tr("Вы в группе администраторов, но вошли без MFA, поэтому права — как у обычного сотрудника.")}{" "}
              <a href={`/auth/login/oidc?mfa=1&next=${encodeURIComponent(loc.pathname)}`}>{tr("Войти с MFA")}</a>
            </div>
          )}
          {!hasAccess && !r.toolkit ? (
            <div className="card">
              <h2>{tr("Доступ не выдан")}</h2>
              <p>{tr("Попросите администратора хаба выдать вам доступ к мониторингу. Вы увидите отчёты из тех папок PBIRS, на которые у вас есть права.")}</p>
            </div>
          ) : (
            <Routes>
              <Route path="/" element={!hasAccess ? <Navigate to="/toolkit" /> : me.local && !me.methods.oidc && !me.methods.password && !me.methods.demo ? <Navigate to="/settings" /> : <Overview />} />
              <Route path="/reports" element={<Reports />} />
              <Route path="/reports/detail" element={<ReportDetail />} />
              <Route path="/refreshes" element={<Refreshes />} />
              <Route path="/subscriptions" element={<Subscriptions />} />
              <Route path="/usage" element={<Usage />} />
              <Route path="/insights" element={<Navigate to="/reports" />} />
              <Route path="/visits" element={<Navigate to="/reports" />} />
              <Route path="/alerts" element={<Alerts />} />
              <Route path="/server" element={<Server />} />
              <Route path="/servers" element={<Servers />} />
              <Route path="/toolkit" element={<Toolkit />} />
              <Route path="/admin" element={<Admin />} />
              <Route path="/settings" element={<Settings />} />
              <Route path="/password" element={<Navigate to="/profile" />} />
              <Route path="/profile" element={<Profile />} />
              <Route path="*" element={<Navigate to="/" />} />
            </Routes>
          )}
        </main>
      </div>
      </ServersContext.Provider>
    </MeContext.Provider>
  );
}
