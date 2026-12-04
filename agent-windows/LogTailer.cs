using System.Globalization;
using System.Text;
using System.Text.Json;
using System.Text.RegularExpressions;
using Microsoft.Extensions.Options;

namespace PbirsHub.Agent;

/// <summary>
/// Читает журналы PBIRS (ReportServerService_*, RSPowerBI_*, RSPortal_*, RSHostingService_*, RSOffice_*, msmdsrv …):
/// собирает многострочные записи (исключения со стеком), отбирает ошибки, предупреждения и информационные строки
/// об обновлении данных и отправляет в хаб. Папки журналов под папкой PBIRS (ASEngine и др.) находит сам.
/// Позиции в файлах хранит в state.json; при первом запуске подхватывает хвост файлов.
/// </summary>
public sealed partial class LogTailer
{
    private readonly AgentOptions _opt;
    private readonly ILogger<LogTailer> _log;
    private readonly string _statePath;
    private Dictionary<string, long> _offsets = [];
    private const int MaxPerCycle = 1500;
    public const int MaxMessage = 30000;
    private long FirstReadTail => Math.Max(1, _opt.FirstReadMegabytes) * 1024L * 1024; // новый файл: хвост
    private List<string> _discovered = [];
    private DateTime _discoveredAt = DateTime.MinValue;

    // processing!ReportServer_0-1!1a2c!12/02/2026-09:15:33:: e ERROR: Throwing ...
    [GeneratedRegex(@"^(?<comp>[^!\s]+)!(?<thread>[^!]*)!(?<tid>[^!]*)!(?<ts>\d{2}/\d{2}/\d{4}-\d{2}:\d{2}:\d{2})::\s*(?<lvl>[a-z])\s+(?<kind>[A-Za-z]+):\s?(?<msg>.*)$")]
    private static partial Regex RsLineRe();

    // 2026-12-02 09:15:33.123 | ERROR | ... или 2026-12-02T09:15:33 ...
    [GeneratedRegex(@"^(?<ts>\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2})(?:[.,]\d+)?\S*\s*(?:\|\s*)?(?<lvl>[A-Za-z]+)?")]
    private static partial Regex IsoLineRe();

    // msmdsrv.log (Analysis Services): (12/4/2026 12:01:14 PM) Message: ... (Source: ..., Type: 3, Category: 289, Event ID: 0xC1210003)
    [GeneratedRegex(@"^\((?<ts>[^()]{6,40})\)\s*Message:\s?(?<msg>.*)$")]
    private static partial Regex AsLineRe();

    [GeneratedRegex(@"\bType:\s*(?<type>\d+)")]
    private static partial Regex AsTypeRe();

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
        foreach (var dir in Directories())
        {
            if (!Directory.Exists(dir)) continue;
            var files = new DirectoryInfo(dir).GetFiles("*.log")
                .Where(f => f.LastWriteTimeUtc > DateTime.UtcNow.AddDays(-Math.Max(1, _opt.LogMaxAgeDays)))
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

    /// <summary>Папки из настроек и найденные под папкой PBIRS (родитель LogDirectory): там, где лежат *.log
    /// с именами из LogFileMasks — например ASEngine с msmdsrv.log. Список обновляется раз в 10 минут.</summary>
    private IEnumerable<string> Directories()
    {
        var dirs = _opt.LogDirectories().ToList();
        if (_opt.AutoDiscoverLogs && !string.IsNullOrWhiteSpace(_opt.LogDirectory))
        {
            if (DateTime.UtcNow - _discoveredAt > TimeSpan.FromMinutes(10))
            {
                _discoveredAt = DateTime.UtcNow;
                _discovered = Discover(Path.GetDirectoryName(_opt.LogDirectory.TrimEnd('\\', '/')));
            }
            dirs.AddRange(_discovered);
        }
        return dirs.Select(d => d.TrimEnd('\\', '/')).Distinct(StringComparer.OrdinalIgnoreCase);
    }

    private List<string> Discover(string? root)
    {
        if (string.IsNullOrEmpty(root) || !Directory.Exists(root)) return [];
        try
        {
            var opts = new EnumerationOptions { RecurseSubdirectories = true, MaxRecursionDepth = 5, IgnoreInaccessible = true };
            var found = Directory.EnumerateFiles(root, "*.log", opts)
                .Where(f => _opt.LogFileMasks.Count == 0 || _opt.LogFileMasks.Any(m =>
                    Path.GetFileName(f).StartsWith(m, StringComparison.OrdinalIgnoreCase)))
                .Select(f => Path.GetDirectoryName(f)!)
                .Distinct(StringComparer.OrdinalIgnoreCase)
                .Take(50)
                .ToList();
            foreach (var d in found) _log.LogDebug("Log folder: {Dir}", d);
            return found;
        }
        catch (Exception e) { _log.LogDebug("Log discovery under {Root}: {Error}", root, e.Message); return []; }
    }

    private void ReadFile(FileInfo f, List<LogItem> result)
    {
        if (!_offsets.TryGetValue(f.FullName, out var off)) off = Math.Max(0, f.Length - FirstReadTail);
        if (f.Length < off) off = 0; // файл пересоздан
        if (f.Length == off) { _offsets[f.FullName] = off; return; }
        var wide = IsUtf16(f); // msmdsrv.log бывает в UTF-16
        if (wide && off % 2 == 1) off--;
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
            var nl = NextNewline(buf, 0, wide);
            pos = nl < 0 ? buf.Length : nl + (wide ? 2 : 1);
        }
        var complete = off + pos; // всё до этого байта разобрано полностью
        while (pos < buf.Length)
        {
            var nl = NextNewline(buf, pos, wide);
            if (nl < 0) break; // строка ещё дописывается
            var line = (wide ? Encoding.Unicode : Encoding.UTF8).GetString(buf, pos, nl - pos).TrimEnd('\r').TrimStart('\uFEFF');
            var lineStart = off + pos;
            pos = nl + (wide ? 2 : 1);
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

    private readonly Dictionary<string, bool> _wide = new(StringComparer.OrdinalIgnoreCase);

    private bool IsUtf16(FileInfo f)
    {
        if (_wide.TryGetValue(f.FullName, out var w)) return w;
        try
        {
            using var fs = new FileStream(f.FullName, FileMode.Open, FileAccess.Read, FileShare.ReadWrite | FileShare.Delete);
            var b = new byte[2];
            w = fs.Read(b, 0, 2) == 2 && b[0] == 0xFF && b[1] == 0xFE;
        }
        catch (IOException) { return false; }
        return _wide[f.FullName] = w;
    }

    private static int NextNewline(byte[] buf, int pos, bool wide)
    {
        if (!wide) return Array.IndexOf(buf, (byte)'\n', pos);
        for (var i = pos; i + 1 < buf.Length; i += 2)
            if (buf[i] == (byte)'\n' && buf[i + 1] == 0) return i;
        return -1;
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
        var asm = AsLineRe().Match(line);
        if (asm.Success)
        {
            var e = new Entry { Component = "" };
            var type = AsTypeRe().Match(line);
            e.Level = (type.Success ? type.Groups["type"].Value : "") switch { "3" => "ERROR", "2" => "WARN", _ => "INFO" };
            e.Ts = ParseLocal(asm.Groups["ts"].Value);
            e.Text.Append(asm.Groups["msg"].Value);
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

    /// <summary>Время msmdsrv.log пишется в формате региональных настроек сервера.</summary>
    private DateTime ParseLocal(string s)
    {
        var style = _opt.LogTimesUtc ? DateTimeStyles.AssumeUniversal : DateTimeStyles.AssumeLocal;
        foreach (var c in new[] { CultureInfo.CurrentCulture, CultureInfo.InvariantCulture, CultureInfo.GetCultureInfo("en-US"),
                     CultureInfo.GetCultureInfo("ru-RU") })
            if (DateTime.TryParse(s.Trim(), c, style, out var ts)) return ts.ToUniversalTime();
        return DateTime.UtcNow;
    }

    private bool Emit(Entry e, string source, List<LogItem> result)
    {
        var text = e.Text.ToString();
        var wanted = e.Level == "ERROR"
            || (_opt.SendWarnings && e.Level == "WARN")
            || _opt.LogPatterns.Any(p => text.Contains(p, StringComparison.OrdinalIgnoreCase))
            || (_opt.SendRefreshInfo && e.Level == "INFO"
                && _opt.InfoPatterns.Any(p => text.Contains(p, StringComparison.OrdinalIgnoreCase)));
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
