using PbirsHub.Agent;

// Command line (used by the MSI installer, also handy for admins):
//   PbirsHub.Agent.exe configure --hub-url https://hub --token huba_...   write the machine config
//   PbirsHub.Agent.exe cleanup                                          remove the config and state (uninstall)
// Without a command the agent runs as the Windows service (or in the console for debugging).
if (args.Length > 0 && args[0] is "configure" or "cleanup" or "--version")
    return MachineConfig.Run(args);

var builder = Host.CreateApplicationBuilder(args);
// Machine settings live outside Program Files, so upgrades keep them: %ProgramData%\PbirsHubAgent\agent.json.
builder.Configuration.AddJsonFile(MachineConfig.ConfigPath, optional: true, reloadOnChange: false);
builder.Services.AddWindowsService(o => o.ServiceName = "PbirsHubAgent");
builder.Services.Configure<AgentOptions>(builder.Configuration.GetSection("Agent"));
builder.Services.AddHttpClient("hub", c => c.Timeout = TimeSpan.FromSeconds(30));
builder.Services.AddSingleton<MetricsCollector>();
builder.Services.AddSingleton<LogTailer>();
builder.Services.AddSingleton<EventLogTailer>();
builder.Services.AddHostedService<Worker>();
builder.Build().Run();
return 0;
