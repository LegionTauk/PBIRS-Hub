"""Команды обслуживания.

  python -m app.manage add-admin <sAMAccountName>   — сделать именным администратором (аварийный вход в админку)
  python -m app.manage sync-ad                       — синк AD сейчас
  python -m app.manage sync-catalog                  — синк каталога PBIRS сейчас
  python -m app.manage agent-token <host>            — выпустить токен агента
  python -m app.manage bootstrap-admin              — первый администратор, если его нет (пароль печатается один раз)
  python -m app.manage set-password <логин>          — временный локальный пароль со сменой при входе (создаст учётку);
                                                       без stdin генерирует и печатает, со stdin задаёт свой
  python -m app.manage hash-password                 — хеш пароля из stdin (для автоматизации)
  python -m app.manage demo                          — демо-данные за 30 дней и учётка demo (пустая база)
  python -m app.manage identity-reset                — удалить из БД настройки входа (Keycloak, AD, роли, УЦ, локальные,
                                                       фото): начинают действовать значения .env
  python -m app.manage settings-reset [ключ ...]     — сбросить любые настройки из админки к .env
  python -m app.manage audit-verify                  — проверить цепочку хешей журнала аудита
"""
from __future__ import annotations

import sys

from sqlalchemy import func, select

from .audit import audit
from .auth import directory, local, tokens
from .db import create_all, session_scope
from .models import DirectoryUser, LocalAdmin, LocalUser
from .monitoring import collectors


def main(argv: list[str]) -> int:
    create_all()
    if not argv:
        print(__doc__)
        return 1
    cmd, *args = argv
    with session_scope() as db:
        if cmd == "add-admin" and args:
            u = db.scalar(select(DirectoryUser).where(func.lower(DirectoryUser.sam) == args[0].lower()))
            if u is None:
                print("Пользователь не найден в зеркале AD. Сначала: python -m app.manage sync-ad "
                      "или войдите им паролем AD.")
                return 2
            db.merge(LocalAdmin(user_guid=u.guid, username=u.sam, added_by="cli"))
            db.commit()
            audit(db, "cli", "admin.add", u.sam)
            print(f"{u.sam} теперь администратор")
        elif cmd == "sync-ad":
            print(directory.full_sync(db))
        elif cmd == "sync-catalog":
            print(collectors.sync_catalog_auto(db))
        elif cmd == "agent-token" and args:
            token, _ = tokens.issue(db, "agent", f"agent {args[0]}", host=args[0], owner_name="cli", days=365)
            audit(db, "cli", "agent.create", args[0])
            print(token)
        elif cmd == "bootstrap-admin":
            from .config import base_settings

            b = base_settings()
            password = local.bootstrap(db, b.bootstrap_admin_login, b.bootstrap_admin_name)
            if password is None:
                print("Администратор уже есть — новый не создан. Новый пароль: python -m app.manage set-password <логин>")
                return 0
            audit(db, "install", "local_user.create", b.bootstrap_admin_login.lower())
            print(f"Логин:            {b.bootstrap_admin_login.lower()}\nВременный пароль: {password}\n"
                  "(показывается один раз, нигде не сохраняется; смените при первом входе)")
        elif cmd in ("set-password", "reset-local-password"):
            name = (args[0] if args else "admin").lower()
            given = "" if sys.stdin.isatty() else sys.stdin.readline().rstrip("\n")
            if given:
                problem = local.check_policy(given, name)
                if problem:
                    print(problem)
                    return 2
            password = given or local.generate_password()
            u = db.get(LocalUser, name)
            if u is None:
                u = LocalUser(username=name, display_name="Локальный администратор", created_by="cli",
                              stamp=local.new_stamp())
                db.add(u)
                db.commit()
            u.enabled = True
            local.set_password(db, u, password, must_change=True)
            audit(db, "cli", "local_user.set_password", name)
            if given:
                print(f"Пароль для {name} задан (сменить при входе)")
            else:
                print(f"Логин: {name}\nВременный пароль: {password}\n(смените при входе)")
        elif cmd == "hash-password":
            print(local.hash_password(sys.stdin.readline().rstrip("\n")))
        elif cmd == "identity-reset":
            from . import settings_store

            keys = [k for k, f in settings_store.EDITABLE.items()
                    if f.section in ("oidc", "ldap", "roles", "ca", "local", "photos")]
            n = settings_store.reset(db, keys, "cli", "identity-reset (аварийный сброс)")
            audit(db, "cli", "identity.reset", reset=n)
            print(f"Сброшено настроек входа: {n}. Действуют значения из .env.")
        elif cmd == "settings-reset":
            from . import settings_store

            print(f"сброшено: {settings_store.reset(db, args or None, 'cli', 'settings-reset')}")
        elif cmd == "demo":
            from . import demo

            demo.ensure_demo_user(db)
            print(demo.seed(db))
            print(f"Демо: {demo.DEMO_LOGIN} / {demo.DEMO_PASSWORD}")
        elif cmd == "audit-verify":
            from .audit import verify_chain

            res = verify_chain(db)
            print(res)
            return 0 if res["ok"] else 3
        else:
            print(__doc__)
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
