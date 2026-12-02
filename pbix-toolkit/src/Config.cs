using System.Text.Json;

namespace PbixToolkit;

public sealed class ToolkitConfig
{
    public LlmConfig Llm { get; set; } = new();
    public SafetyConfig Safety { get; set; } = new();

    public static ToolkitConfig Load(string[] args)
    {
        var candidates = new[]
        {
            Path.Combine(AppContext.BaseDirectory, "pbix-toolkit.json"),
            Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.ApplicationData), "pbix-toolkit", "pbix-toolkit.json"),
        };
        var cfg = new ToolkitConfig();
        foreach (var path in candidates)
        {
            if (!File.Exists(path)) continue;
            cfg = JsonSerializer.Deserialize<ToolkitConfig>(File.ReadAllText(path),
                      new JsonSerializerOptions { PropertyNameCaseInsensitive = true, ReadCommentHandling = JsonCommentHandling.Skip })
                  ?? cfg;
            break;
        }
        // переменные окружения сильнее файла (удобно для MCP-клиентов)
        cfg.Llm.BaseUrl = Environment.GetEnvironmentVariable("PBIX_TOOLKIT_LLM_URL") ?? cfg.Llm.BaseUrl;
        cfg.Llm.ApiKey = Environment.GetEnvironmentVariable("PBIX_TOOLKIT_LLM_KEY") ?? cfg.Llm.ApiKey;
        cfg.Llm.Model = Environment.GetEnvironmentVariable("PBIX_TOOLKIT_LLM_MODEL") ?? cfg.Llm.Model;
        if (args.Contains("--allow-write")) cfg.Safety.AllowWrite = true;
        if (args.Contains("--metadata-only")) cfg.Safety.MetadataOnly = true;
        var maxRows = Array.IndexOf(args, "--max-rows");
        if (maxRows >= 0 && maxRows + 1 < args.Length && int.TryParse(args[maxRows + 1], out var n)) cfg.Safety.MaxRows = n;
        return cfg;
    }
}

public sealed class LlmConfig
{
    public string BaseUrl { get; set; } = "";
    public string ApiKey { get; set; } = "";
    public string Model { get; set; } = "";
    public double Temperature { get; set; } = 0.2;
    public int TimeoutSeconds { get; set; } = 300;
}

public sealed class SafetyConfig
{
    /// <summary>Разрешить изменять модель (меры). По умолчанию только чтение.</summary>
    public bool AllowWrite { get; set; }
    /// <summary>Запретить инструменты, возвращающие строки данных.</summary>
    public bool MetadataOnly { get; set; }
    public int MaxRows { get; set; } = 50;
}
