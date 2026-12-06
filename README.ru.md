# PBIRS Hub

[English](README.md) · **Русский**

Сервис для Power BI Report Server (on‑prem): мониторинг, доступ аналитиков по их правам на папки
PBIRS, вход через Keycloak + AD и набор для работы LLM с моделью, открытой в Power BI Desktop.

![Упавший отчёт: от обзора до причины в журналах PBIRS](docs/screenshots/demo.gif)

| Папка | Что внутри |
|---|---|
| `docs/ARCHITECTURE.ru.md` | Архитектура, источники данных, модель прав, безопасность, что нужно от администраторов |
| `docs/AUTH.ru.md` | Вход, каталог, роли, задания для администраторов Keycloak и AD |
| `docs/SQL_SERVER.md` | Настройка SQL Server: логин только на чтение, права, сеть, типовые ошибки |
| `docs/MULTI_SERVER.ru.md` | Несколько серверов PBIRS в одном хабе: добавление, агенты, права, обновление |
| `backend/` | API и сборщики: Python 3.12 (Ubuntu 24.04 LTS), FastAPI, PostgreSQL, Redis |
| `frontend/` | Веб‑интерфейс: React 19 + TypeScript |
| `agent-windows/` | Служба для сервера PBIRS (.NET 10): метрики, службы, ошибки журналов |
| `pbix-toolkit/` | Инструмент для ПК аналитика (.NET 10): MCP‑сервер и чат с LLM для открытого .pbix |
| `deploy/` | Kerberos, TLS, порядок развёртывания |

## Попробовать без PBIRS (демо)

```bash
docker compose -f docker-compose.demo.yml up -d --build
```

Откройте http://localhost:8080, вход `demo` / `Demo-Password-2026`. Тестовые данные за 30 дней, PBIRS, AD и LLM не нужны.

## Быстрый старт

```bash
cp .env.example .env        # заполнить
docker compose up -d --build
docker compose exec api python -m app.manage add-admin <ваш логин>
```

Подробно: `deploy/README.ru.md`. Агент: `agent-windows/README.ru.md`. Набор для .pbix: `pbix-toolkit/README.ru.md`.

## Разработка

```bash
cd backend && python -m venv .venv && . .venv/bin/activate && pip install -r requirements-dev.txt
pytest                                   # 80+ тестов, внешние системы подменены
uvicorn app.main:app --reload            # нужен Redis и DATABASE_URL (можно sqlite:///hub.db)

cd frontend && npm install && npm run dev   # прокси на localhost:8000
```
