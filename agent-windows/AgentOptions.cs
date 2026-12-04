namespace PbirsHub.Agent;

public sealed class AgentOptions
{
    public string HubUrl { get; set; } = "";
    public string Token { get; set; } = "";
    public int IntervalSeconds { get; set; } = 30;
    public List<string> Services { get; set; } = ["PowerBIReportServer"];
    public List<string> Processes { get; set; } = [];
    public string LogDirectory { get; set; } = "";
    /// <summary>Дополнительные папки журналов (например, журналы служб Analysis Services).</summary>
    public List<string> ExtraLogDirectories { get; set; } = [];
    /// <summary>Префиксы имён файлов журналов; пусто — все *.log.</summary>
    public List<string> LogFileMasks { get; set; } = [];
    /// <summary>Отправлять ли предупреждения (w) — кроме ошибок (e).</summary>
    public bool SendWarnings { get; set; } = true;
    /// <summary>Время в журналах PBIRS в UTC (по умолчанию — местное время сервера).</summary>
    public bool LogTimesUtc { get; set; } = false;
    public List<string> LogPatterns { get; set; } = ["Exception", "FATAL"];
    /// <summary>Send informational lines about data refresh (start, stages, end, SessionID), not only errors.</summary>
    public bool SendRefreshInfo { get; set; } = true;
    /// <summary>An informational line is sent if it contains one of these words.</summary>
    public List<string> InfoPatterns { get; set; } =
        ["refresh", "SessionId", "Session ID", "DataRefresh", "Mashup", "data source", "datasource", "Processing of",
         "обновлен"];
    /// <summary>Also find log folders under the PBIRS folder (ASEngine and others) by LogFileMasks.</summary>
    public bool AutoDiscoverLogs { get; set; } = true;
    /// <summary>Read files changed within this many days.</summary>
    public int LogMaxAgeDays { get; set; } = 3;
    /// <summary>A new file: how many megabytes from its end to read on the first run.</summary>
    public int FirstReadMegabytes { get; set; } = 8;
    /// <summary>Read the Windows event log.</summary>
    public bool ReadEventLog { get; set; } = true;
    public List<string> EventLogChannels { get; set; } = ["Application", "System"];
    /// <summary>Providers whose every entry is sent; others only send errors and warnings that name a PBIRS
    /// service or process.</summary>
    public List<string> EventLogProviders { get; set; } =
        ["Report Server", "PowerBIReportServer", "Reporting Services", "MSOLAP", "MSSQLServerOLAPService", "PBIRS"];
    public int EventLogFirstHours { get; set; } = 24;

    public IEnumerable<string> LogDirectories()
    {
        if (!string.IsNullOrWhiteSpace(LogDirectory)) yield return LogDirectory;
        foreach (var d in ExtraLogDirectories.Where(d => !string.IsNullOrWhiteSpace(d))) yield return d;
    }
    public List<string> DiskDrives { get; set; } = ["C:\\"];
    public List<CounterSpec> ExtraCounters { get; set; } = [];
}

public sealed class CounterSpec
{
    public string Category { get; set; } = "";
    public string Counter { get; set; } = "";
    public string Instance { get; set; } = "";
    public string Name { get; set; } = "";
}
