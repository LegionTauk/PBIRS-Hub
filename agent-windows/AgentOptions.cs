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
