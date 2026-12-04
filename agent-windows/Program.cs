using PbirsHub.Agent;

var builder = Host.CreateApplicationBuilder(args);
builder.Services.AddWindowsService(o => o.ServiceName = "PbirsHubAgent");
builder.Services.Configure<AgentOptions>(builder.Configuration.GetSection("Agent"));
builder.Services.AddHttpClient("hub", c => c.Timeout = TimeSpan.FromSeconds(30));
builder.Services.AddSingleton<MetricsCollector>();
builder.Services.AddSingleton<LogTailer>();
builder.Services.AddSingleton<EventLogTailer>();
builder.Services.AddHostedService<Worker>();
builder.Build().Run();
