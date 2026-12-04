using System.Diagnostics.Eventing.Reader;
using System.Runtime.Versioning;
using System.Text.Json;
using Microsoft.Extensions.Options;

namespace PbirsHub.Agent;

/// <summary>
/// Reads the Windows event log (Application, System by default): every entry of PBIRS / Analysis Services
/// providers, and errors and warnings of other providers (Service Control Manager, .NET Runtime, Application Error…)
/// that name a PBIRS service or process. The last record id per channel is kept in eventlog-state.json;
/// on the first run the agent picks up the last EventLogFirstHours hours.
/// </summary>
public sealed class EventLogTailer
{
    private readonly AgentOptions _opt;
    private readonly ILogger<EventLogTailer> _log;
    private readonly string _statePath;
    private Dictionary<string, long> _last = [];
    private const int MaxPerChannel = 250;

    public EventLogTailer(IOptions<AgentOptions> opt, ILogger<EventLogTailer> log)
    {
        _opt = opt.Value;
        _log = log;
        var dir = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.CommonApplicationData), "PbirsHubAgent");
        Directory.CreateDirectory(dir);
        _statePath = Path.Combine(dir, "eventlog-state.json");
        try
        {
            if (File.Exists(_statePath))
                _last = JsonSerializer.Deserialize<Dictionary<string, long>>(File.ReadAllText(_statePath)) ?? [];
        }
        catch (Exception e) { _log.LogWarning("eventlog-state.json is corrupted: {Error}", e.Message); }
    }

    public List<LogItem> Collect()
    {
        var result = new List<LogItem>();
        if (!_opt.ReadEventLog || !OperatingSystem.IsWindows()) return result;
        foreach (var channel in _opt.EventLogChannels.Where(c => !string.IsNullOrWhiteSpace(c)))
        {
            try { ReadChannel(channel, result); }
            catch (Exception e) { _log.LogWarning("Event log {Channel}: {Error}", channel, e.Message); }
        }
        return result;
    }

    [SupportedOSPlatform("windows")]
    private void ReadChannel(string channel, List<LogItem> result)
    {
        var known = _last.TryGetValue(channel, out var last);
        var firstMs = (long)TimeSpan.FromHours(Math.Max(1, _opt.EventLogFirstHours)).TotalMilliseconds;
        var xpath = known
            ? $"*[System[EventRecordID > {last}]]"
            : $"*[System[TimeCreated[timediff(@SystemTime) <= {firstMs}]]]";
        using var reader = new EventLogReader(new EventLogQuery(channel, PathType.LogName, xpath));
        var maxId = last;
        var taken = 0;
        for (var rec = reader.ReadEvent(); rec != null; rec = reader.ReadEvent())
        {
            using (rec)
            {
                if (rec.RecordId is long id && id > maxId) maxId = id;
                var item = ToItem(channel, rec);
                if (item == null) continue;
                result.Add(item);
                if (++taken >= MaxPerChannel) break; // the rest in the next cycle
            }
        }
        _last[channel] = maxId;
    }

    [SupportedOSPlatform("windows")]
    private LogItem? ToItem(string channel, EventRecord rec)
    {
        var provider = rec.ProviderName ?? "";
        var level = rec.Level ?? 4;
        var pbirs = _opt.EventLogProviders.Any(p => provider.Contains(p, StringComparison.OrdinalIgnoreCase));
        if (!pbirs && level is not (1 or 2 or 3)) return null;
        string text;
        try { text = rec.FormatDescription() ?? ""; }
        catch (EventLogException) { text = ""; }
        if (string.IsNullOrWhiteSpace(text))
            text = string.Join(" | ", rec.Properties.Select(p => p.Value?.ToString()).Where(v => !string.IsNullOrWhiteSpace(v)));
        if (!pbirs)
        {
            // other providers: only entries that name a PBIRS service or process
            var names = _opt.Services.Concat(_opt.Processes).Concat(["Report Server", "PBIRS"]);
            if (!names.Any(n => !string.IsNullOrWhiteSpace(n) && text.Contains(n, StringComparison.OrdinalIgnoreCase)))
                return null;
        }
        var lvl = level switch { 1 or 2 => "ERROR", 3 => "WARN", _ => "INFO" };
        var msg = $"[{provider} {rec.Id}] {text}".Trim();
        if (msg.Length > LogTailer.MaxMessage) msg = msg[..LogTailer.MaxMessage];
        var src = $"EventLog:{channel}:{provider}";
        return new LogItem((rec.TimeCreated ?? DateTime.Now).ToUniversalTime(), lvl, src.Length > 250 ? src[..250] : src, msg);
    }

    public void SaveState()
    {
        try { File.WriteAllText(_statePath, JsonSerializer.Serialize(_last)); }
        catch (Exception e) { _log.LogWarning("Could not save eventlog-state.json: {Error}", e.Message); }
    }
}
