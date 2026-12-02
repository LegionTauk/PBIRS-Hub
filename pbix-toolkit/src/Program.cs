using System.Text;
using Microsoft.Extensions.DependencyInjection;
using Microsoft.Extensions.Hosting;
using Microsoft.Extensions.Logging;
using ModelContextProtocol.Server;
using PbixToolkit;

Console.OutputEncoding = Encoding.UTF8;
Console.InputEncoding = Encoding.UTF8;
var command = args.FirstOrDefault() ?? "help";
var cfg = ToolkitConfig.Load(args);

switch (command)
{
    case "list":
    {
        var found = InstanceLocator.Find();
        if (found.Count == 0) Console.WriteLine("Открытых файлов Power BI Desktop не найдено.");
        foreach (var i in found)
            Console.WriteLine($"{i.Title,-40} порт {i.Port,-6} {i.Flavor,-14} {i.PbixPath}");
        return 0;
    }
    case "mcp":
    {
        // MCP по stdio: stdout занят протоколом, журналы — только в stderr
        var builder = Host.CreateApplicationBuilder();
        builder.Logging.ClearProviders();
        builder.Logging.AddConsole(o => o.LogToStandardErrorThreshold = LogLevel.Trace);
        var tools = new PbixTools(cfg.Safety);
        builder.Services.AddSingleton(tools);
        builder.Services
            .AddMcpServer(o => o.ServerInfo = new() { Name = "pbix-toolkit", Version = "0.1.0" })
            .WithStdioServerTransport()
            .WithTools(ToolCatalog.Build(tools, cfg.Safety).Select(f => McpServerTool.Create(f)));
        await builder.Build().RunAsync();
        return 0;
    }
    case "chat":
    {
        using var tools = new PbixTools(cfg.Safety);
        await new Chat(cfg.Llm, cfg.Safety, ToolCatalog.Build(tools, cfg.Safety)).RunAsync();
        return 0;
    }
    case "tools":
    {
        using var tools = new PbixTools(cfg.Safety);
        foreach (var f in ToolCatalog.Build(tools, cfg.Safety))
            Console.WriteLine($"{f.Name}: {f.JsonSchema.GetRawText()}");
        return 0;
    }
    case "check":
    {
        using var tools = new PbixTools(cfg.Safety);
        Console.WriteLine(tools.BestPracticeCheck());
        return 0;
    }
    default:
        Console.WriteLine("""
            pbix-toolkit — LLM и инструменты для модели, открытой в Power BI Desktop

              pbix-toolkit list                  открытые файлы и порты
              pbix-toolkit chat [флаги]          чат с LLM (OpenAI-совместимый API из pbix-toolkit.json)
              pbix-toolkit mcp  [флаги]          MCP-сервер (stdio) для Claude Desktop, VS Code, Cursor и др.
              pbix-toolkit check                 проверка модели по лучшим практикам (JSON)
              pbix-toolkit tools [флаги]         какие инструменты получит LLM при этих флагах

            Флаги:
              --allow-write     разрешить изменять меры (по умолчанию только чтение)
              --metadata-only   не отдавать LLM строки данных
              --max-rows N      максимум строк в ответе run_dax (по умолчанию 50)
            """);
        return command == "help" ? 0 : 1;
}
