using System.Globalization;
using System.Text;
using System.Text.Json;
using System.Text.RegularExpressions;
using Microsoft.Extensions.Options;

namespace PbirsHub.Agent;

/// <summary>
/// Читает журналы PBIRS (ReportServerService_*, RSPowerBI_*, RSPortal_*, RSHostingService_*, RSOffice_* …):
/// собирает многострочные записи (исключения со стеком), отбирает ошибки и предупреждения и отправляет в хаб.
/// Позиции в файлах хранит в state.json; при первом запуске подхватывает хвост файлов за последние сутки.
/// </summary>
public sealed partial class LogTailer
{
    private readonly AgentOptions _opt;
    private readonly ILogger<LogTailer> _log;
    private readonly string _statePath;
    private Dictionary<string, long> _offsets = [];
    private const int MaxPerCycle = 500;
    private const int MaxMessage = 7900;
    private const long FirstReadTail = 2 * 1024 * 1024; // новый файл: последние 2 МБ

    // processing!ReportServer_0-1!1a2c!12/02/2026-09:15:33:: e ERROR: Throwing ...
    [GeneratedRegex(@"^(?<comp>[^!\s]+)!(?<thread>[^!]*)!(?<tid>[^!]*)!(?<ts>\d{2}/\d{2}/\d{4}-\d{2}:\d{2}:\d{2})::\s*(?<lvl>[a-z])\s+(?<kind>[A-Za-z]+):\s?(?<msg>.*)$")]
    private static partial Regex RsLineRe();

    // 2026-12-02 09:15:33.123 | ERROR | ... или 2026-12-02T09:15:33 ...
    [GeneratedRegex(@"^(?<ts>\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2})(?:[.,]\d+)?\S*\s*(?:\|\s*)?(?<lvl>[A-Za-z]+)?")]
    private static partial Regex IsoLineRe();

    public LogTailer(IOptions<AgentOptions> opt, ILogger<LogTailer> log)
    {
        _opt = opt.Value;
        _log = log;
        var dir = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.CommonApplicationData), "PbirsHubAgent");
        Directory.CreateDirectory(dir);
        _statePath = Path.Combine(dir, "state.json");
        try
        {
            if (File.Exists(_statePath))
                _offsets = JsonSerializer.Deserialize<Dictionary<string, long>>(File.ReadAllText(_statePath)) ?? [];
        }
        catch (Exception e) { _log.LogWarning("state.json is corrupted: {Error}", e.Message); }
    }

    private sealed class Entry
    {
        public DateTime Ts;
        public string Level = "ERROR";
        public string Component = "";
        public readonly StringBuilder Text = new();
    }

    public List<LogItem> Collect()
    {
        var result = new List<LogItem>();
        foreach (var dir in _opt.LogDirectories())
        {
            if (!Directory.Exists(dir)) continue;
            var files = new DirectoryInfo(dir).GetFiles("*.log")
                .Where(f => f.LastWriteTimeUtc > DateTime.UtcNow.AddDays(-1))
                .Where(f => _opt.LogFileMasks.Count == 0 || _opt.LogFileMasks.Any(m => f.Name.StartsWith(m, StringComparison.OrdinalIgnoreCase)))
                .OrderBy(f => f.LastWriteTimeUtc);
            foreach (var f in files)
            {
                if (result.Count >= MaxPerCycle) break;
                ReadFile(f, result);
            }
        }
        foreach (var gone in _offsets.Keys.Where(k => !File.Exists(k)).ToList()) _offsets.Remove(gone);
        return result;
    }

    private const int MaxReadBytes = 8 * 1024 * 1024;

    private void ReadFile(FileInfo f, List<LogItem> result)
    {
        if (!_offsets.TryGetValue(f.FullName, out var off)) off = Math.Max(0, f.Length - FirstReadTail);
        if (f.Length < off) off = 0; // файл пересоздан
        if (f.Length == off) { _offsets[f.FullName] = off; return; }
        byte[] buf;
        try
        {
            using var fs = new FileStream(f.FullName, FileMode.Open, FileAccess.Read, FileShare.ReadWrite | FileShare.Delete);
            fs.Seek(off, SeekOrigin.Begin);
            buf = new byte[(int)Math.Min(fs.Length - off, MaxReadBytes)];
            var read = 0;
            while (read < buf.Length)
            {
                var n = fs.Read(buf, read, buf.Length - read);
                if (n == 0) break;
                read += n;
            }
            if (read < buf.Length) Array.Resize(ref buf, read);
        }
        catch (IOException e) { _log.LogDebug("{File}: {Error}", f.Name, e.Message); return; }

        var source = Regex.Replace(f.Name, @"[_\d.]+log$", "", RegexOptions.IgnoreCase).TrimEnd('_');
        Entry? cur = null;
        long entryStart = off;
        var pos = 0;
        // хвост с первого чтения может начаться с середины строки — пропускаем её
        if (off > 0 && !_offsets.ContainsKey(f.FullName))
        {
            var nl = Array.IndexOf(buf, (byte)'\n');
            pos = nl < 0 ? buf.Length : nl + 1;
        }
        var complete = off + pos; // всё до этого байта разобрано полностью
        while (pos < buf.Length)
        {
            var nl = Array.IndexOf(buf, (byte)'\n', pos);
            if (nl < 0) break; // строка ещё дописывается
            var line = Encoding.UTF8.GetString(buf, pos, nl - pos).TrimEnd('\r').TrimStart('\uFEFF');
            var lineStart = off + pos;
            pos = nl + 1;
            var header = Parse(line);
            if (header != null)
            {
                if (cur != null && Emit(cur, source, result) && result.Count >= MaxPerCycle)
                {
                    _offsets[f.FullName] = lineStart; // остальное — в следующем цикле
                    return;
                }
                cur = header;
                entryStart = lineStart;
            }
            else if (cur != null && cur.Text.Length < MaxMessage)
            {
                cur.Text.Append('\n').Append(line);
            }
            complete = off + pos;
        }
        // последняя запись могла дописываться (стек исключения): если файл не менялся 20 с — отправляем,
        // иначе перечитаем её со следующим циклом
        if (cur != null && DateTime.UtcNow - f.LastWriteTimeUtc > TimeSpan.FromSeconds(20))
        {
            Emit(cur, source, result);
            _offsets[f.FullName] = complete;
        }
        else
        {
            _offsets[f.FullName] = cur != null ? entryStart : complete;
        }
    }

    private Entry? Parse(string line)
    {
        var m = RsLineRe().Match(line);
        if (m.Success)
        {
            var e = new Entry { Component = m.Groups["comp"].Value };
            e.Level = m.Groups["lvl"].Value switch { "e" => "ERROR", "w" => "WARN", "i" => "INFO", _ => "VERBOSE" };
            if (DateTime.TryParseExact(m.Groups["ts"].Value, "MM/dd/yyyy-HH:mm:ss", CultureInfo.InvariantCulture,
                    _opt.LogTimesUtc ? DateTimeStyles.AssumeUniversal : DateTimeStyles.AssumeLocal, out var ts))
                e.Ts = ts.ToUniversalTime();
            else e.Ts = DateTime.UtcNow;
            e.Text.Append(m.Groups["kind"].Value).Append(": ").Append(m.Groups["msg"].Value);
            return e;
        }
        var iso = IsoLineRe().Match(line);
        if (iso.Success)
        {
            var e = new Entry { Component = "" };
            var lvl = iso.Groups["lvl"].Value.ToUpperInvariant();
            e.Level = lvl.StartsWith("ERR") || lvl.StartsWith("FATAL") || lvl == "CRITICAL" ? "ERROR"
                : lvl.StartsWith("WARN") ? "WARN" : "INFO";
            e.Ts = DateTime.TryParse(iso.Groups["ts"].Value, CultureInfo.InvariantCulture,
                _opt.LogTimesUtc ? DateTimeStyles.AssumeUniversal : DateTimeStyles.AssumeLocal, out var ts)
                ? ts.ToUniversalTime() : DateTime.UtcNow;
            e.Text.Append(line);
            return e;
        }
        return null;
    }

    private bool Emit(Entry e, string source, List<LogItem> result)
    {
        var text = e.Text.ToString();
        var wanted = e.Level == "ERROR"
            || (_opt.SendWarnings && e.Level == "WARN")
            || _opt.LogPatterns.Any(p => text.Contains(p, StringComparison.OrdinalIgnoreCase));
        if (!wanted) return false;
        if (text.Length > MaxMessage) text = text[..MaxMessage];
        var src = string.IsNullOrEmpty(e.Component) ? source : $"{source}:{e.Component}";
        result.Add(new LogItem(e.Ts, e.Level, src.Length > 250 ? src[..250] : src, text));
        return true;
    }

    public void SaveState()
    {
        try { File.WriteAllText(_statePath, JsonSerializer.Serialize(_offsets)); }
        catch (Exception e) { _log.LogWarning("Could not save state.json: {Error}", e.Message); }
    }
}
