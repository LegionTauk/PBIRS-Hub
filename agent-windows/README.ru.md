# PBIRS Hub Agent (Windows)

[English](README.md) · **Русский**

Служба на сервере Power BI Report Server. Каждые 30 секунд отправляет в хаб:

* CPU, память, свободное место на дисках;
* CPU и память процессов PBIRS (`RSHostingService`, `ReportingServicesService`, портал, `RSPowerBI`, `msmdsrv`);
* состояние службы `PowerBIReportServer`;
* журналы PBIRS из `…\PBIRS\LogFiles`: `ReportServerService_*`, `RSPowerBI_*`, `RSPortal_*`, `RSHostingService_*`,
  `RSOffice_*`, `RSManagement_*`, `msmdsrv`. Папки журналов под папкой PBIRS (например, `ASEngine`) агент находит сам
  по тем же префиксам. Ошибки и предупреждения отправляются целиком, вместе со стеком исключения (до 30 000 символов),
  а также информационные строки об обновлении данных (старт, этапы, завершение, SessionID). Поддержан формат
  журнала Analysis Services `msmdsrv.log`, в том числе в UTF‑16. При первом запуске подхватываются последние 8 МБ
  каждого журнала, изменённого за 3 дня;
* журнал событий Windows (Application, System): все записи источников PBIRS и Analysis Services, а также ошибки и
  предупреждения других источников (Service Control Manager, .NET Runtime, Application Error…), где упомянута служба
  или процесс PBIRS. При первом запуске — за последние 24 часа.

Хаб сам находит в записи путь отчёта, определяет причину и показывает анализ на странице отчёта (вкладка «Журналы
PBIRS») и журнал каждого упавшего обновления данных.

Настройки журналов в `appsettings.json`: `LogDirectory`, `ExtraLogDirectories`, `LogFileMasks` (префиксы файлов),
`AutoDiscoverLogs`, `LogMaxAgeDays`, `FirstReadMegabytes`, `SendWarnings`, `SendRefreshInfo`, `InfoPatterns`,
`LogPatterns`, `LogTimesUtc` (по умолчанию время в журналах считается местным временем сервера). Журнал событий:
`ReadEventLog`, `EventLogChannels`, `EventLogProviders`, `EventLogFirstHours`.

Только исходящий HTTPS до хаба. Входящих портов не нужно.

## Сборка

```powershell
dotnet publish -c Release -o publish
```

Получится самодостаточный `PbirsHub.Agent.exe` (.NET ставить на сервер не нужно).

## Установка

1. В хабе: «Администрирование» → «Агенты» → имя сервера (как `$env:COMPUTERNAME`) → «Выпустить токен».
2. На сервере PBIRS от администратора:
   ```powershell
   .\install.ps1 -HubUrl https://pbirs-hub.corp.local -Token huba_...
   ```
3. Через минуту данные появятся на странице «Сервер».

Служба работает от LocalSystem (нужно для чтения журналов в Program Files и счётчиков). Токен в
`appsettings.json` доступен только администраторам и SYSTEM. Дополнительные счётчики — `Agent:ExtraCounters`.
