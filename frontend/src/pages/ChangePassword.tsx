import { tr } from "../i18n";
import { useEffect, useState, type FormEvent } from "react";
import { api, post } from "../api";

/** forced — первый вход по временному паролю (сессии ещё нет, есть одноразовый токен смены). */
/** forced — первый вход по временному паролю (сессии ещё нет, есть одноразовый токен смены). */
export default function ChangePassword({ forced }: { forced: boolean }) {
  const pending = forced ? JSON.parse(sessionStorage.getItem("hub_change") || "null") : null;
  const [csrf, setCsrf] = useState("");
  const [current, setCurrent] = useState("");
  const [next, setNext] = useState("");
  const [repeat, setRepeat] = useState("");
  const [msg, setMsg] = useState<string | null>(null);
  const [ok, setOk] = useState(false);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    api<{ csrf: string }>("/auth/csrf").then((r) => setCsrf(r.csrf));
  }, []);

  if (forced && !pending) {
    window.location.href = "/login?local=1";
    return null;
  }

  async function submit(e: FormEvent) {
    e.preventDefault();
    if (next !== repeat) return setMsg(tr("Пароли не совпадают"));
    setBusy(true);
    setMsg(null);
    try {
      if (forced) {
        await post("/auth/password/initial", { change_token: pending.token, current_password: current, new_password: next, csrf });
        sessionStorage.removeItem("hub_change");
        window.location.href = pending.next && pending.next !== "/" ? pending.next : "/settings";
      } else {
        await post("/auth/password", { current_password: current, new_password: next, csrf });
        setOk(true); setCurrent(""); setNext(""); setRepeat("");
      }
    } catch (ex: any) {
      setMsg(ex.message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className={forced ? "login" : ""}>
      <div className="card narrow">
        <h1>{forced ? tr("Смените временный пароль") : tr("Смена пароля")}</h1>
        {forced && <p className="muted">{tr("Первый вход")}{" "}{pending.user}{tr(". Задайте свой пароль — после этого откроются настройки.")}</p>}
        {!forced && <p className="muted small">{tr("После смены все другие сессии этой учётки завершатся.")}</p>}
        {msg && <div className="banner error">{msg}</div>}
        {ok && <div className="banner good">{tr("Пароль изменён.")}</div>}
        <form className="form" onSubmit={submit}>
          <input type="password" placeholder={forced ? tr("Временный пароль") : tr("Текущий пароль")} value={current} autoComplete="current-password"
            onChange={(e) => setCurrent(e.target.value)} required />
          <input type="password" placeholder={tr("Новый пароль")} value={next} autoComplete="new-password"
            onChange={(e) => setNext(e.target.value)} required minLength={8} />
          <input type="password" placeholder={tr("Новый пароль ещё раз")} value={repeat} autoComplete="new-password"
            onChange={(e) => setRepeat(e.target.value)} required />
          <div className="muted small">{tr("Не короче 12 символов (или как задал администратор), три вида из четырёх: строчные, заглавные, цифры, спецсимволы; без логина внутри.")}</div>
          <button className="button primary" disabled={busy || !csrf}>{busy ? tr("Сохранение…") : tr("Сохранить")}</button>
        </form>
      </div>
    </div>
  );
}
