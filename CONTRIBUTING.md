# Contributing

Thanks for your interest in PBIRS Hub. Bug reports, fixes and new analysis rules are all welcome.

## Before you start

* For a bug, open an issue with the hub version, what you did, what you expected and what happened. Remove
  server names, logins and report paths you cannot share.
* For a larger change, open an issue first so we can agree on the approach.
* For a security issue, follow [SECURITY.md](SECURITY.md) instead.

## Development setup

See "Development" in the [README](README.md). The demo mode (`DEMO_MODE=true`) gives you realistic data without
PBIRS, Active Directory or an LLM.

## Checks

Run these before opening a pull request. CI runs the same.

```bash
cd backend && pytest -q                        # SQLite
TEST_POSTGRES_URL=postgresql+psycopg://postgres:postgres@localhost:5432/postgres pytest -q
cd frontend && npx tsc --noEmit -p . && npm run build
cd agent-windows && dotnet build -c Release    # if you touched the agent
```

## Translations

The UI and server messages are written in Russian and translated to English. Every user-visible string
needs an English translation, and `backend/tests/test_i18n.py` fails if one is missing.

* **Frontend**: wrap the text in `tr("…")` from `src/i18n.ts` and add the key to `frontend/src/i18n/en.json`.
  Use `{0}`, `{1}` for values: `tr("Отчётов: {0}", n)`.
* **Backend**: write the Russian string as usual and add it to `backend/app/i18n/en.json`. f-strings become
  templates: `f"Медленный отчёт {path}"` is translated with the key `"Медленный отчёт {0}"`. Build whole
  sentences in one f-string rather than gluing pieces together, so the template matches.
* Strings that must not be translated (regular expressions, prompts, demo data) go to
  `backend/app/i18n/untranslated.json`.
* Report paths, logins and PBIRS log lines are data and are never translated.

## Style

* Python: type hints, short functions, no new dependencies without a reason.
* TypeScript: strict mode, no `any` in new code where it can be avoided.
* Keep the hub read-only towards PBIRS and the ReportServer database.
* Add or update a test for every behaviour change. External systems are mocked in tests.

## License

By contributing you agree that your contribution is licensed under the [MIT License](LICENSE).
