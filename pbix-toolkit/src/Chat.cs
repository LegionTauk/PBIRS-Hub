using System.Net.Http.Headers;
using System.Text;
using System.Text.Json;
using System.Text.Json.Nodes;
using Microsoft.Extensions.AI;

namespace PbixToolkit;

/// <summary>Встроенный чат: OpenAI-совместимый /chat/completions с вызовом инструментов.</summary>
public sealed class Chat(LlmConfig llm, SafetyConfig safety, List<AIFunction> functions)
{
    private const int MaxToolRounds = 20;
    private const int MaxToolResultChars = 60_000;

    private string SystemPrompt => $"""
        Ты эксперт по Power BI, DAX, моделированию данных и визуализации. Ты работаешь с моделью, открытой
        в Power BI Desktop (версия для Report Server) на компьютере аналитика, через инструменты.
        Правила:
        - Начинай с get_model_overview, если ещё не знаешь модель. Опирайся на факты из инструментов, не выдумывай имена таблиц и столбцов.
        - Для вопросов о скорости: time_dax (холодный и тёплый запуск), vertipaq_stats, best_practice_check.
        - Предлагая меру, сначала проверь её validate_dax. {(safety.AllowWrite
            ? "Изменяй модель (upsert_measure, delete_measure) только после явного согласия пользователя в чате и напоминай сохранить файл."
            : "Изменять модель нельзя (режим только чтения): показывай готовый DAX, пользователь вставит его сам.")}
        - Визуалы инструменты не меняют. Для визуалов давай конкретные инструкции: тип визуала, поля, меры, форматирование, и строй нужные меры.
        - {(safety.MetadataOnly ? "Режим только метаданных: данные модели недоступны." : $"Не выводи больше {safety.MaxRows} строк данных.")}
        - Отвечай на русском, кратко и по делу, код DAX — в блоках ```dax.
        """;

    public async Task RunAsync()
    {
        if (string.IsNullOrWhiteSpace(llm.BaseUrl) || string.IsNullOrWhiteSpace(llm.Model))
        {
            Console.Error.WriteLine("Не настроен LLM: заполните Llm.BaseUrl и Llm.Model в pbix-toolkit.json");
            return;
        }
        using var http = new HttpClient { Timeout = TimeSpan.FromSeconds(llm.TimeoutSeconds) };
        if (!string.IsNullOrEmpty(llm.ApiKey))
            http.DefaultRequestHeaders.Authorization = new AuthenticationHeaderValue("Bearer", llm.ApiKey);
        var url = llm.BaseUrl.TrimEnd('/') + "/chat/completions";
        var tools = new JsonArray(functions.Select(f => (JsonNode)new JsonObject
        {
            ["type"] = "function",
            ["function"] = new JsonObject
            {
                ["name"] = f.Name,
                ["description"] = f.Description,
                ["parameters"] = JsonNode.Parse(f.JsonSchema.GetRawText()),
            },
        }).ToArray());
        var messages = new JsonArray { new JsonObject { ["role"] = "system", ["content"] = SystemPrompt } };

        Console.WriteLine($"pbix-toolkit chat · модель {llm.Model} · {(safety.AllowWrite ? "изменения разрешены" : "только чтение")}");
        Console.WriteLine("Команды: /reset — начать заново, /exit — выход.\n");
        while (true)
        {
            Console.Write("> ");
            var input = Console.ReadLine();
            if (input is null || input.Trim() == "/exit") break;
            if (input.Trim() == "/reset") { while (messages.Count > 1) messages.RemoveAt(1); continue; }
            if (string.IsNullOrWhiteSpace(input)) continue;
            messages.Add(new JsonObject { ["role"] = "user", ["content"] = input });

            for (var round = 0; round < MaxToolRounds; round++)
            {
                var body = new JsonObject
                {
                    ["model"] = llm.Model,
                    ["messages"] = JsonNode.Parse(messages.ToJsonString()),
                    ["tools"] = JsonNode.Parse(tools.ToJsonString()),
                    ["temperature"] = llm.Temperature,
                };
                using var resp = await http.PostAsync(url, new StringContent(body.ToJsonString(), Encoding.UTF8, "application/json"));
                var text = await resp.Content.ReadAsStringAsync();
                if (!resp.IsSuccessStatusCode)
                {
                    Console.Error.WriteLine($"LLM ответил {(int)resp.StatusCode}: {text[..Math.Min(text.Length, 500)]}");
                    messages.RemoveAt(messages.Count - 1);
                    break;
                }
                var msg = JsonNode.Parse(text)?["choices"]?[0]?["message"]?.AsObject();
                if (msg is null) { Console.Error.WriteLine("Пустой ответ LLM"); break; }
                messages.Add(JsonNode.Parse(msg.ToJsonString()));
                var calls = msg["tool_calls"]?.AsArray();
                if (calls is null || calls.Count == 0)
                {
                    Console.WriteLine("\n" + msg["content"]?.ToString() + "\n");
                    break;
                }
                foreach (var call in calls)
                {
                    var name = call?["function"]?["name"]?.ToString() ?? "";
                    var argsText = call?["function"]?["arguments"]?.ToString() ?? "{}";
                    Console.WriteLine($"  · {name}");
                    var result = await Invoke(name, argsText);
                    messages.Add(new JsonObject
                    {
                        ["role"] = "tool",
                        ["tool_call_id"] = call?["id"]?.ToString(),
                        ["content"] = result.Length > MaxToolResultChars ? result[..MaxToolResultChars] + "…(обрезано)" : result,
                    });
                }
            }
        }
    }

    private async Task<string> Invoke(string name, string argsJson)
    {
        var fn = functions.FirstOrDefault(f => f.Name == name);
        if (fn is null) return JsonSerializer.Serialize(new { error = $"Инструмент {name} недоступен" });
        try
        {
            var args = new AIFunctionArguments();
            if (!string.IsNullOrWhiteSpace(argsJson))
                foreach (var (k, v) in JsonNode.Parse(argsJson)!.AsObject())
                    args[k] = v is null ? null : JsonSerializer.Deserialize<JsonElement>(v.ToJsonString());
            var result = await fn.InvokeAsync(args);
            return result switch
            {
                null => "null",
                string s => s,
                JsonElement e when e.ValueKind == JsonValueKind.String => e.GetString()!,
                _ => JsonSerializer.Serialize(result),
            };
        }
        catch (Exception e)
        {
            var inner = e.InnerException ?? e;
            return JsonSerializer.Serialize(new { error = inner.Message });
        }
    }
}
