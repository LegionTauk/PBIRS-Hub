using System.Diagnostics;
using System.ServiceProcess;
using Microsoft.Extensions.Options;

namespace PbirsHub.Agent;

/// <summary>Счётчики Windows, процессы PBIRS, диски и состояние служб.</summary>
public sealed class MetricsCollector : IDisposable
{
    private readonly AgentOptions _opt;
    private readonly ILogger<MetricsCollector> _log;
    private readonly PerformanceCounter _cpu = new("Processor", "% Processor Time", "_Total", readOnly: true);
    private readonly PerformanceCounter _memAvail = new("Memory", "Available MBytes", readOnly: true);
    private readonly List<(CounterSpec Spec, PerformanceCounter Counter)> _extra = [];
    private readonly Dictionary<int, (TimeSpan Cpu, DateTime At)> _procCpu = [];
    private readonly long _totalMemMb;

    public MetricsCollector(IOptions<AgentOptions> opt, ILogger<MetricsCollector> log)
    {
        _opt = opt.Value;
        _log = log;
        _cpu.NextValue(); // первое значение всегда 0
        _totalMemMb = GC.GetGCMemoryInfo().TotalAvailableMemoryBytes / 1024 / 1024;
        foreach (var spec in _opt.ExtraCounters)
        {
            try
            {
                var c = new PerformanceCounter(spec.Category, spec.Counter, spec.Instance, readOnly: true);
                c.NextValue();
                _extra.Add((spec, c));
            }
            catch (Exception e)
            {
                _log.LogWarning("Counter {Category}\\{Counter} unavailable: {Error}", spec.Category, spec.Counter, e.Message);
            }
        }
    }

    public Dictionary<string, double> Metrics()
    {
        var m = new Dictionary<string, double>
        {
            ["cpu_percent"] = Math.Round(_cpu.NextValue(), 2),
            ["memory_available_mb"] = _memAvail.NextValue(),
        };
        if (_totalMemMb > 0)
            m["memory_used_percent"] = Math.Round(100.0 * (1 - m["memory_available_mb"] / _totalMemMb), 2);

        foreach (var d in _opt.DiskDrives)
        {
            try
            {
                var di = new DriveInfo(d);
                var key = "disk_free_percent_" + d.TrimEnd('\\', ':').ToLowerInvariant();
                m[key] = Math.Round(100.0 * di.AvailableFreeSpace / di.TotalSize, 2);
            }
            catch (Exception e) { _log.LogDebug("Disk {Drive}: {Error}", d, e.Message); }
        }

        var now = DateTime.UtcNow;
        foreach (var name in _opt.Processes)
        {
            double cpu = 0, wsMb = 0;
            var count = 0;
            foreach (var p in Process.GetProcessesByName(name))
            {
                using (p)
                {
                    try
                    {
                        count++;
                        wsMb += p.WorkingSet64 / 1024.0 / 1024.0;
                        var total = p.TotalProcessorTime;
                        if (_procCpu.TryGetValue(p.Id, out var prev))
                        {
                            var wall = (now - prev.At).TotalMilliseconds * Environment.ProcessorCount;
                            if (wall > 0) cpu += 100.0 * (total - prev.Cpu).TotalMilliseconds / wall;
                        }
                        _procCpu[p.Id] = (total, now);
                    }
                    catch (Exception) { /* процесс завершился */ }
                }
            }
            var key = "proc_" + name.ToLowerInvariant().Replace('.', '_');
            m[key + "_count"] = count;
            if (count > 0)
            {
                m[key + "_cpu_percent"] = Math.Round(cpu, 2);
                m[key + "_ws_mb"] = Math.Round(wsMb, 1);
            }
        }

        foreach (var (spec, c) in _extra)
        {
            try { m[spec.Name] = Math.Round(c.NextValue(), 3); }
            catch (Exception e) { _log.LogDebug("{Name}: {Error}", spec.Name, e.Message); }
        }
        return m;
    }

    public List<ServiceItem> Services()
    {
        var list = new List<ServiceItem>();
        foreach (var name in _opt.Services)
        {
            try
            {
                using var sc = new ServiceController(name);
                list.Add(new ServiceItem(name, sc.Status.ToString()));
            }
            catch (InvalidOperationException)
            {
                list.Add(new ServiceItem(name, "NotFound"));
            }
        }
        return list;
    }

    public void Dispose()
    {
        _cpu.Dispose();
        _memAvail.Dispose();
        foreach (var (_, c) in _extra) c.Dispose();
    }
}
