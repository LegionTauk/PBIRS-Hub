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

## Скачать

В каждом [релизе на GitHub](https://github.com/LegionTauk/PBIRS-Hub/releases) есть `pbirs-hub-agent-<версия>.msi`
и `pbirs-hub-agent-<версия>.zip` (тот же MSI плюс `install.ps1`, `uninstall.ps1` и это описание).

## Установка

1. В хабе: «Администрирование» → «Агенты» → имя сервера (как `$env:COMPUTERNAME`) → «Выпустить токен».
2. На сервере PBIRS от администратора одно из двух:
   * запустите `pbirs-hub-agent-<версия>.msi` и введите в мастере адрес хаба и токен;
   * или установите без вопросов:
     ```powershell
     msiexec /i pbirs-hub-agent-<версия>.msi /qn HUBURL=https://pbirs-hub.corp.local TOKEN=huba_...
     ```
     `.\install.ps1 -HubUrl https://pbirs-hub.corp.local -Token huba_...` из архива делает то же самое и пишет журнал
     в `%TEMP%\pbirs-hub-agent-install.log`.
3. Через минуту данные появятся на странице «Сервер».

Установщик кладёт агент в `C:\Program Files\PBIRS Hub Agent`, регистрирует службу `PbirsHubAgent` (LocalSystem,
автозапуск, перезапуск при сбое) и запускает её. LocalSystem нужен для чтения журналов в Program Files и счётчиков.

Адрес хаба и токен хранятся в `%ProgramData%\PbirsHubAgent\agent.json`, их могут читать только администраторы и
SYSTEM. В журнал установщика токен не попадает. Остальные настройки в `appsettings.json` рядом с exe, дополнительные
счётчики в `Agent:ExtraCounters`. Значения из `agent.json` важнее, чем из `appsettings.json`.

Поменять адрес или токен потом (от администратора):

```powershell
& "C:\Program Files\PBIRS Hub Agent\PbirsHub.Agent.exe" configure --hub-url https://new-hub --token huba_...
Restart-Service PbirsHubAgent
```

## Обновление

Запустите новый MSI (или `.\install.ps1` без параметров). Адрес и токен сохраняются, вводить ничего не нужно.
Агенты, поставленные старым `install.ps1` (до 0.5.0, в `C:\Program Files\PbirsHubAgent`), новый `install.ps1`
переводит на MSI и переносит их адрес и токен.

## Удаление

«Параметры» → «Приложения» → **PBIRS Hub Agent** → «Удалить», или от администратора:

```powershell
.\uninstall.ps1
# или
msiexec /x pbirs-hub-agent-<версия>.msi /qn
```

Удаляются служба, папка программы и `%ProgramData%\PbirsHubAgent` (адрес, токен, позиции чтения журналов).
Токен стоит отозвать и в хабе: «Администрирование» → «Агенты» → «отозвать».

## Сборка

```powershell
dotnet publish -c Release -o publish                       # самодостаточный PbirsHub.Agent.exe
dotnet build installer -c Release -p:Version=0.5.0 -o msi   # MSI (только Windows, WiX v5 из NuGet)
```

.NET ставить на сервер не нужно. Сам агент собирается и на Linux с `-p:EnableWindowsTargeting=true`, MSI только на
Windows. CI ставит, обновляет и удаляет MSI на чистом Windows (`installer/test-msi.ps1`).
