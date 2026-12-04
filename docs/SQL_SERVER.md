# Настройка SQL Server для PBIRS Hub

[English](SQL_SERVER.en.md) · **Русский**

Хаб читает базу каталога **ReportServer** напрямую. Только оттуда можно получить:

* журнал выполнений `ExecutionLog3`: кто и когда открыл отчёт, сколько он строился, по фазам, с какой ошибкой;
* права на отчёты (`PolicyUserRole`, `Users`, `Roles`). По ним хаб показывает каждому сотруднику только его отчёты.

Без доступа к SQL хаб работает через REST API PBIRS. Каталог, планы обновления и подписки будут видны, но время выполнения, просмотры и ошибки нет.

Хаб только читает: в базе ReportServer он ничего не пишет и не меняет.

## 1. Что нужно от администратора SQL Server

| Что | Зачем |
|---|---|
| Логин только на чтение (SQL-логин или сервисная учётка AD) | подключение хаба |
| `SELECT` на 5–6 объектов базы ReportServer | см. скрипт ниже |
| TCP-порт экземпляра открыт с сервера хаба | обычно 1433 |
| Сертификат SQL Server, которому доверяет хаб | шифрование `Encrypt=yes` |
| Включённый журнал выполнений PBIRS | источник всей аналитики |

## 2. Логин и права: готовый скрипт

Скрипт лежит в хабе: «Настройки → PBIRS → Что настроить на SQL Server» → «Скачать .sql» (логин и база в нём уже подставлены из строки подключения). В исходниках это [`backend/app/resources/reportserver-readonly.sql`](../backend/app/resources/reportserver-readonly.sql). Его выполняет администратор SQL Server в SSMS или через sqlcmd. Перед запуском:

1. Задайте пароль в `CREATE LOGIN`, длинный и случайный.
2. Если база называется не `ReportServer` (например, `ReportServer$PBIRS`), исправьте `USE [ReportServer]`.
3. Если нужна учётка AD вместо SQL-логина, раскомментируйте блок B. Для неё в контейнере должен работать Kerberos, см. раздел 6.

Скрипт выдаёт `SELECT` только на нужные объекты:

```sql
GRANT SELECT ON dbo.ExecutionLog3     TO [pbirs_hub_ro];
GRANT SELECT ON dbo.Catalog           TO [pbirs_hub_ro];
GRANT SELECT ON dbo.PolicyUserRole    TO [pbirs_hub_ro];
GRANT SELECT ON dbo.Users             TO [pbirs_hub_ro];
GRANT SELECT ON dbo.Roles             TO [pbirs_hub_ro];
GRANT SELECT ON dbo.ConfigurationInfo TO [pbirs_hub_ro];  -- необязательно
GRANT SELECT ON dbo.SubscriptionHistory TO [pbirs_hub_ro]; -- необязательно: полный текст ошибок обновления данных
```

`ExecutionLog3` — представление. Прав на него достаточно, отдельные права на `ExecutionLogStorage` не нужны, потому что владелец у них общий (`dbo`).

Если администратору проще выдать роль, подойдёт `ALTER ROLE db_datareader ADD MEMBER [pbirs_hub_ro];`. Это шире, чем нужно, но тоже только чтение.

В конце скрипт проверяет доступ от имени нового логина (`EXECUTE AS LOGIN`). Все три запроса должны вернуть строки без ошибок.

## 3. Журнал выполнений PBIRS

Проверьте в базе ReportServer:

```sql
SELECT Name, Value FROM dbo.ConfigurationInfo
WHERE Name IN (N'EnableExecutionLogging', N'ExecutionLogDaysKept');
```

* `EnableExecutionLogging` должно быть `True`. Иначе включите в SSMS: подключение к Reporting Services → свойства сервера → «Ведение журнала» → «Включить ведение журнала выполнения отчётов».
* `ExecutionLogDaysKept` задаёт, сколько дней PBIRS хранит журнал (по умолчанию 60). Хаб копирует журнал каждые несколько минут и хранит его столько, сколько указано в «Настройки → Общее → Хранить историю, дней». Поэтому значение в PBIRS можно не увеличивать.

При первом подключении хаб забирает всю историю, которая есть в `ExecutionLog3`.

## 4. Сеть и порт

* Порт экземпляра по умолчанию 1433. Для **именованного экземпляра** (`SQLSRV\PBIRS`) порт динамический, и клиенты узнают его через SQL Browser по UDP 1434. Между сетями UDP 1434 обычно закрыт, поэтому в строке подключения указывайте порт явно: `SERVER=sqlsrv.corp.local,50123`.

  Порт можно узнать на SQL Server:

  ```sql
  SELECT DISTINCT local_tcp_port FROM sys.dm_exec_connections WHERE local_tcp_port IS NOT NULL;
  ```

  Ещё его видно в SQL Server Configuration Manager → «Протоколы» → TCP/IP → IPAll.
* Разрешите на межсетевом экране TCP с сервера хаба на этот порт.
* Проверьте с сервера хаба, что порт открыт:

  ```bash
  docker compose exec api python -c "import socket; socket.create_connection(('sqlsrv.corp.local', 1433), 5); print('ok')"
  ```

## 5. Строка подключения

«Настройки → PBIRS → Строка подключения к ReportServer». Строка хранится зашифрованной.

```
DRIVER={ODBC Driver 18 for SQL Server};SERVER=sqlsrv.corp.local,1433;DATABASE=ReportServer;UID=pbirs_hub_ro;PWD=<пароль>;Encrypt=yes;TrustServerCertificate=no
```

* `ODBC Driver 18` по умолчанию шифрует соединение и проверяет сертификат SQL Server. Если сертификат выпущен корпоративным УЦ, добавьте корневой сертификат УЦ в «Настройки → Сертификаты УЦ».
* `TrustServerCertificate=yes` отключает проверку сертификата. Используйте его только временно, чтобы убедиться, что дело именно в сертификате.
* Имя в `SERVER=` должно совпадать с именем в сертификате SQL Server (CN или SAN). Если подключаться по IP-адресу, проверка сертификата не пройдёт.

После сохранения нажмите **«Проверить SQL»**. Хаб по шагам проверит DNS, TCP, вход, права на каждую таблицу и журнал выполнений, а на каждую ошибку подскажет, что делать.

## 6. Учётка AD вместо SQL-логина (необязательно)

Контейнер работает на Linux, поэтому вход Windows-учёткой идёт через Kerberos:

1. Подготовьте keytab сервисной учётки и `deploy/krb5.conf`, как для доступа к PBIRS (см. `deploy/README.md`).
2. У SQL Server должен быть зарегистрирован SPN `MSSQLSvc/sqlsrv.corp.local:1433`, это проверяет администратор домена: `setspn -L <учётка службы SQL>`.
3. Строка подключения без UID и PWD: `...;Trusted_Connection=yes;Encrypt=yes`.

Если с Kerberos есть сложности, используйте SQL-логин. Он только на чтение и ничем не хуже.

## 7. Типовые ошибки

| Ошибка | Причина и что делать |
|---|---|
| `HYT00 Login timeout expired` | SQL Server не ответил за 10 с. Неверное имя или порт, порт закрыт межсетевым экраном, именованный экземпляр без явного порта (UDP 1434 закрыт). См. раздел 4. |
| `08001 ... TCP Provider: Error code 0x2749` / `Connection refused` | Порт закрыт или служба SQL Server не слушает TCP. Включите протокол TCP/IP в Configuration Manager. |
| `28000 Login failed for user` | Неверный пароль; SQL-логины выключены (режим «только Windows», включите смешанный режим); логин заблокирован политикой паролей. |
| `certificate verify failed` / `SSL Provider` | Хаб не доверяет сертификату SQL Server. Добавьте корневой УЦ в «Сертификаты УЦ» или подключайтесь по имени из сертификата. |
| `42000 ... SELECT permission was denied on the object 'X'` | Не выдан `GRANT SELECT` на объект X. Выполните скрипт из раздела 2. |
| `Cannot open database "ReportServer"` | База называется иначе или у логина нет пользователя в этой базе. |
| Подключение есть, а `ExecutionLog3` пустой | Журнал выполнений в PBIRS выключен (раздел 3) или отчёты ещё не открывали. |
