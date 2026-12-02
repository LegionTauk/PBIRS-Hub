import { LangSwitch } from "../LangSwitch";
import { tr } from "../i18n";
import { useEffect, useState, type FormEvent } from "react";
import { api, post, type Me } from "../api";

const ERRORS: Record<string, string> = {
  idp_unavailable: tr("Keycloak недоступен. Войдите другим способом ниже."),
  idp_disabled: tr("Вход через Keycloak выключен."),
  idp_access_denied: tr("Keycloak отказал во входе (access_denied)."),
  not_linked: tr("Ваша учётная запись Keycloak не связана с учётной записью AD. Обратитесь к администратору."),
  disabled: tr("Учётная запись отключена в Active Directory."),
  state: tr("Сессия входа устарела. Попробуйте ещё раз."),
  token: tr("Не удалось проверить ответ Keycloak. Попробуйте ещё раз."),
};

export default function Login({ methods }: { methods?: Me["methods"] }) {
  const params = new URLSearchParams(location.search);
  const rawNext = params.get("next") || "/";
  const next = rawNext.startsWith("/") && !rawNext.startsWith("//") && !rawNext.includes("\\") ? rawNext : "/";
  const err = params.get("error");
  const m = methods || { local: true, oidc: false, password: false };
  const [csrf, setCsrf] = useState("");
  const [username, setUsername] = useState(m.demo?.login || "");
  const [password, setPassword] = useState(m.demo?.password || "");
  const [message, setMessage] = useState<string | null>(err ? ERRORS[err] || tr("Ошибка входа ({0})", err) : null);
  const [busy, setBusy] = useState(false);
  const showForm = m.local || m.password;

  useEffect(() => {
    api<{ csrf: string }>("/auth/csrf").then((r) => setCsrf(r.csrf));
  }, []);
  useEffect(() => {
    if (m.demo) { setUsername((u) => u || m.demo!.login); setPassword((v) => v || m.demo!.password); }
  }, [m.demo?.login]);

  async function submit(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setMessage(null);
    try {
      const r = await post<{ must_change_password?: boolean; change_token?: string }>("/auth/login/password", { username, password, csrf, method: "" });
      if (r.must_change_password && r.change_token) {
        sessionStorage.setItem("hub_change", JSON.stringify({ token: r.change_token, user: username, next }));
        window.location.href = "/password";
        return;
      }
      window.location.href = next;
    } catch (ex: any) {
      setMessage(ex.message);
    } finally {
      setBusy(false);
      setPassword("");
    }
  }

  const label = m.password && m.local ? tr("{0}{1} или локальная учётка", m.ldap_label || tr("Пароль домена"), m.domain ? ` ${m.domain}` : "")
    : m.password ? `${m.ldap_label || tr("Пароль домена")}${m.domain ? ` ${m.domain}` : ""}` : tr("Локальная учётная запись");

  return (
    <div className="login">
      <div className="card narrow">
        <div className="row between"><h1>PBIRS Hub</h1><LangSwitch /></div>
        <p className="muted">{tr("Мониторинг Power BI Report Server")}</p>
        {m.demo && <div className="banner">{tr("Демо-режим: тестовые данные, PBIRS не подключён. Вход: {0} / {1}", m.demo.login, m.demo.password)}</div>}
        {params.get("logged_out") && <div className="banner">{tr("Вы вышли.")}</div>}
        {message && <div className="banner error">{message}</div>}
        {m.oidc && (
          <a className="button primary block" href={`/auth/login/oidc?next=${encodeURIComponent(next)}`}>
            {m.oidc_label || tr("Войти через корпоративный SSO")}
          </a>
        )}
        {showForm && (
          <form onSubmit={submit} className="form">
            <div className="muted small">{m.oidc ? tr("или ") : ""}{label}</div>
            <input placeholder={m.password ? tr("Логин ({0}\\ivanov или ivanov)", m.domain || "CORP") : tr("Логин")} value={username}
              onChange={(e) => setUsername(e.target.value)} autoComplete="username" required maxLength={256} />
            <input type="password" placeholder={tr("Пароль")} value={password}
              onChange={(e) => setPassword(e.target.value)} autoComplete="current-password" required maxLength={1024} />
            <button className={m.oidc ? "button" : "button primary"} disabled={busy || !csrf}>{busy ? tr("Проверка…") : tr("Войти")}</button>
          </form>
        )}
        {!m.oidc && !showForm && <div className="banner error">{tr("Ни один способ входа не включён. Администратору: python -m app.manage identity-reset")}</div>}
      </div>
    </div>
  );
}
