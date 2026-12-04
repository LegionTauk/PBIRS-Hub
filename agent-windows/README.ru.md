# PBIRS Hub Agent (Windows)

[English](README.md) · **Русский**

Служба на сервере Power BI Report Server. Каждые 30 секунд отправляет в хаб:

* CPU, память, свободное место на дисках;
* CPU и память процессов PBIRS (`RSHostingService`, `ReportingServicesService`, портал, `RSPowerBI`, `msmdsrv`);
* состояние службы `PowerBIReportServer`;
* журналы PBIRS из `…\PBIRS\LogFiles`: `ReportServerService_*`, `RSPowerBI_*`, `RSPortal_*`, `RSHostingService_*`,
  `RSOffice_*`, `RSManagement_*`, `msmdsrv`. Ошибки (`e`) и предупреждения (`w`) отправляются целиком, вместе со стеком
  исключения; при первом запуске подхватываются последние 2 МБ каждого журнала. Хаб сам находит в записи путь отчёта,
  определяет причину и показывает анализ на странице отчёта (вкладка «Журналы PBIRS»).

Настройки журналов в `appsettings.json`: `LogDirectory`, `ExtraLogDirectories`, `LogFileMasks` (префиксы файлов),
`SendWarnings`, `LogTimesUtc` (по умолчанию время в журналах считается местным временем сервера).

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
