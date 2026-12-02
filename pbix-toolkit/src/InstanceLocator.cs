using System.Diagnostics;
using System.Management;
using System.Text;
using System.Text.RegularExpressions;

namespace PbixToolkit;

public sealed record PbiInstance(int Port, string Workspace, string Title, string? PbixPath, string Flavor, int Pid);

/// <summary>Находит экземпляры Analysis Services, запущенные Power BI Desktop (в т.ч. версии для Report Server).</summary>
public static partial class InstanceLocator
{
    [GeneratedRegex("-s\\s+\"(?<dir>[^\"]+)\"", RegexOptions.IgnoreCase)]
    private static partial Regex DataDirRe();

    [GeneratedRegex("\"(?<p>[^\"]+\\.pbi[xt])\"", RegexOptions.IgnoreCase)]
    private static partial Regex PbixArgRe();

    public static List<PbiInstance> Find()
    {
        var result = new List<PbiInstance>();
        try
        {
            using var searcher = new ManagementObjectSearcher(
                "SELECT ProcessId, ParentProcessId, CommandLine FROM Win32_Process WHERE Name = 'msmdsrv.exe'");
            foreach (ManagementObject mo in searcher.Get())
            {
                var cmd = mo["CommandLine"] as string ?? "";
                var m = DataDirRe().Match(cmd);
                if (!m.Success) continue;
                var port = ReadPort(m.Groups["dir"].Value);
                if (port is null) continue;
                var parentId = Convert.ToInt32(mo["ParentProcessId"]);
                var (title, pbix) = DescribeParent(parentId);
                result.Add(new PbiInstance(port.Value, m.Groups["dir"].Value, title, pbix, Flavor(m.Groups["dir"].Value),
                    Convert.ToInt32(mo["ProcessId"])));
            }
        }
        catch (Exception)
        {
            // WMI недоступен — ищем по рабочим папкам
        }
        if (result.Count == 0) result.AddRange(ScanWorkspaces());
        return result;
    }

    private static int? ReadPort(string dataDir)
    {
        var file = Path.Combine(dataDir, "msmdsrv.port.txt");
        if (!File.Exists(file)) return null;
        var text = File.ReadAllText(file, Encoding.Unicode).Trim('\0', ' ', '\r', '\n', '﻿');
        return int.TryParse(text, out var p) ? p : null;
    }

    private static (string Title, string? Pbix) DescribeParent(int pid)
    {
        string title = "", cmd = "";
        try
        {
            using var p = Process.GetProcessById(pid);
            title = p.MainWindowTitle;
            using var s = new ManagementObjectSearcher($"SELECT CommandLine FROM Win32_Process WHERE ProcessId = {pid}");
            foreach (ManagementObject mo in s.Get()) cmd = mo["CommandLine"] as string ?? "";
        }
        catch (Exception) { }
        var pbix = PbixArgRe().Match(cmd) is { Success: true } m ? m.Groups["p"].Value : null;
        var name = title.Replace(" - Power BI Desktop", "", StringComparison.OrdinalIgnoreCase).Trim();
        return (string.IsNullOrEmpty(name) ? (pbix is null ? "(без названия)" : Path.GetFileNameWithoutExtension(pbix)) : name, pbix);
    }

    private static string Flavor(string dir) =>
        dir.Contains("SSRS", StringComparison.OrdinalIgnoreCase) ? "Report Server"
        : dir.Contains("Store App", StringComparison.OrdinalIgnoreCase) ? "Store" : "Desktop";

    private static IEnumerable<PbiInstance> ScanWorkspaces()
    {
        var local = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
        var profile = Environment.GetFolderPath(Environment.SpecialFolder.UserProfile);
        var roots = new[]
        {
            Path.Combine(local, "Microsoft", "Power BI Desktop SSRS", "AnalysisServicesWorkspaces"),
            Path.Combine(local, "Microsoft", "Power BI Desktop", "AnalysisServicesWorkspaces"),
            Path.Combine(profile, "Microsoft", "Power BI Desktop Store App", "AnalysisServicesWorkspaces"),
        };
        foreach (var root in roots.Where(Directory.Exists))
        foreach (var ws in Directory.GetDirectories(root))
        {
            var data = Path.Combine(ws, "Data");
            if (ReadPort(data) is { } port)
                yield return new PbiInstance(port, data, Path.GetFileName(ws), null, Flavor(root), 0);
        }
    }
}
