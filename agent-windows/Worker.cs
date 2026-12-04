using System.Net.Http.Headers;
using System.Net.Http.Json;
using System.Text.Json;
using Microsoft.Extensions.Options;

namespace PbirsHub.Agent;

public sealed record ServiceItem(string name, string status);
public sealed record LogItem(DateTime ts, string level, string source, string message);
public sealed record Payload(string host, DateTime ts, Dictionary<string, double> metrics,
    List<ServiceItem> services, List<LogItem> logs, string agent_version);

/// <summary>Цикл: собрать → отправить в хаб. Пока хаб недоступен, копит до 20 пакетов.</summary>
public sealed class Worker(IOptions<AgentOptions> opt, MetricsCollector metrics, LogTailer logs, EventLogTailer events,
    IHttpClientFactory http, ILogger<Worker> log) : BackgroundService
{
    private readonly Queue<Payload> _backlog = new();
    private const int MaxBacklog = 20;
    private static readonly string Version = typeof(Worker).Assembly.GetName().Version?.ToString(3) ?? "0";

    protected override async Task ExecuteAsync(CancellationToken stop)
    {
        var o = opt.Value;
        if (string.IsNullOrWhiteSpace(o.Token) || string.IsNullOrWhiteSpace(o.HubUrl))
        {
            log.LogError("Agent:HubUrl or Agent:Token is not set in appsettings.json");
            return;
        }
        var client = http.CreateClient("hub");
        client.DefaultRequestHeaders.Authorization = new AuthenticationHeaderValue("Bearer", o.Token);
        var url = o.HubUrl.TrimEnd('/') + "/api/agent/ingest";
        log.LogInformation("Agent started: {Host} → {Url}", Environment.MachineName, url);

        using var timer = new PeriodicTimer(TimeSpan.FromSeconds(Math.Max(10, o.IntervalSeconds)));
        do
        {
            try
            {
                var collected = logs.Collect();
                collected.AddRange(events.Collect());
                var p = new Payload(Environment.MachineName, DateTime.UtcNow, metrics.Metrics(), metrics.Services(),
                    collected, Version);
                _backlog.Enqueue(p);
                while (_backlog.Count > MaxBacklog) _backlog.Dequeue();
                while (_backlog.Count > 0)
                {
                    var resp = await client.PostAsJsonAsync(url, _backlog.Peek(), JsonSerializerOptions.Web, stop);
                    if ((int)resp.StatusCode is 401 or 403)
                    {
                        log.LogError("The hub rejected the agent token ({Status}). Issue a new token in the admin panel.", resp.StatusCode);
                        _backlog.Clear();
                        break;
                    }
                    resp.EnsureSuccessStatusCode();
                    _backlog.Dequeue();
                }
                logs.SaveState();
                events.SaveState();
            }
            catch (OperationCanceledException) when (stop.IsCancellationRequested) { break; }
            catch (Exception e)
            {
                log.LogWarning("Could not send data ({Count} queued): {Error}", _backlog.Count, e.Message);
            }
        } while (await timer.WaitForNextTickAsync(stop));
    }
}
