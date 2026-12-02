using System.ComponentModel;
using System.Data;
using System.Text.Json;
using System.Text.Json.Nodes;
using Tom = Microsoft.AnalysisServices.Tabular;

namespace PbixToolkit;

/// <summary>
/// Инструменты для LLM. Один и тот же набор отдаётся в MCP-сервер и во встроенный чат.
/// Все методы возвращают JSON-строку: так ответ одинаково понятен любой модели.
/// </summary>
public sealed class PbixTools(SafetyConfig safety) : IDisposable
{
    private ModelSession? _session;
    private static readonly JsonSerializerOptions Json = new() { WriteIndented = false };

    private ModelSession Session
    {
        get
        {
            if (_session is not null) return _session;
            var all = InstanceLocator.Find();
            if (all.Count == 0)
                throw new InvalidOperationException("Не найден открытый файл в Power BI Desktop. Откройте .pbix и повторите.");
            if (all.Count > 1)
                throw new InvalidOperationException("Открыто несколько файлов. Вызовите connect с нужным портом: " +
                    string.Join(", ", all.Select(i => $"{i.Title} (порт {i.Port})")));
            _session = new ModelSession(all[0]);
            return _session;
        }
    }

    private static string Ok(object value) => JsonSerializer.Serialize(value, Json);

    // ------------------------------------------------------------------ подключение
    [Tool("list_instances")]
    [Description("Список файлов, открытых в Power BI Desktop на этом компьютере: название, порт локального движка, версия Desktop.")]
    public string ListInstances() =>
        Ok(InstanceLocator.Find().Select(i => new { i.Title, i.Port, i.Flavor, i.PbixPath, connected = _session?.Instance.Port == i.Port }));

    [Tool("connect")]
    [Description("Подключиться к открытому файлу по порту из list_instances. Нужно, только если открыто несколько файлов.")]
    public string Connect([Description("Порт из list_instances")] int port)
    {
        var inst = InstanceLocator.Find().FirstOrDefault(i => i.Port == port)
                   ?? throw new InvalidOperationException($"Порт {port} не найден среди открытых файлов");
        _session?.Dispose();
        _session = new ModelSession(inst);
        return Ok(new { connected = inst.Title, inst.Port });
    }

    // ------------------------------------------------------------------ метаданные
    [Tool("get_model_overview")]
    [Description("Обзор модели: таблицы (столбцы, вычисляемые столбцы, источник Power Query), меры с DAX, связи, роли RLS. Начинайте с этого.")]
    public string GetModelOverview(
        [Description("Включить DAX-выражения мер (по умолчанию да)")] bool includeDax = true,
        [Description("Включить M-выражения источников (Power Query)")] bool includeSources = false)
    {
        var m = Session.Model;
        var tables = m.Tables.Select(t => new
        {
            t.Name,
            t.IsHidden,
            columns = t.Columns.Where(c => c.Type != Tom.ColumnType.RowNumber).Select(c => new
            {
                c.Name,
                dataType = c.DataType.ToString(),
                kind = c.Type.ToString(),
                c.IsHidden,
                summarizeBy = c.SummarizeBy.ToString(),
                expression = (c as Tom.CalculatedColumn)?.Expression,
                c.FormatString,
            }),
            measures = t.Measures.Select(x => new
            {
                x.Name, expression = includeDax ? x.Expression : null, x.FormatString, x.DisplayFolder, x.IsHidden,
                error = string.IsNullOrEmpty(x.ErrorMessage) ? null : x.ErrorMessage,
            }),
            sources = includeSources
                ? t.Partitions.Select(p => p.Source switch
                {
                    Tom.MPartitionSource ms => "M: " + ms.Expression,
                    Tom.CalculatedPartitionSource cs => "DAX: " + cs.Expression,
                    _ => p.SourceType.ToString(),
                })
                : null,
            calculationGroup = t.CalculationGroup?.CalculationItems.Select(ci => new { ci.Name, ci.Expression }),
        });
        var rels = m.Relationships.OfType<Tom.SingleColumnRelationship>().Select(r => new
        {
            from = $"'{r.FromTable.Name}'[{r.FromColumn.Name}]",
            to = $"'{r.ToTable.Name}'[{r.ToColumn.Name}]",
            cardinality = $"{r.FromCardinality}:{r.ToCardinality}",
            crossFilter = r.CrossFilteringBehavior.ToString(),
            r.IsActive,
        });
        return Ok(new
        {
            file = Session.Instance.Title,
            compatibilityLevel = Session.Database.CompatibilityLevel,
            tables,
            relationships = rels,
            roles = m.Roles.Select(r => new { r.Name, filters = r.TablePermissions.Select(tp => new { table = tp.Table.Name, tp.FilterExpression }) }),
        });
    }

    // ------------------------------------------------------------------ DAX
    [Tool("run_dax", ReturnsData = true)]
    [Description("Выполнить DAX-запрос (EVALUATE ...) и вернуть первые строки. Для проверки гипотез и результатов мер.")]
    public string RunDax([Description("DAX-запрос, начинается с EVALUATE или DEFINE")] string query,
                         [Description("Сколько строк вернуть (ограничено настройкой MaxRows)")] int maxRows = 20)
    {
        var (cols, rows, truncated, ms) = Session.Query(query, Math.Clamp(maxRows, 1, safety.MaxRows));
        return Ok(new { columns = cols, rows, truncated, elapsedMs = ms });
    }

    [Tool("time_dax")]
    [Description("Замерить время DAX-запроса: холодный запуск (с очисткой кэша) и тёплые повторы. Данные не возвращает.")]
    public string TimeDax([Description("DAX-запрос")] string query, [Description("Число тёплых повторов (1-5)")] int runs = 3)
    {
        Session.ClearCache();
        var cold = Session.Query(query, 1);
        var warm = Enumerable.Range(0, Math.Clamp(runs, 1, 5)).Select(_ => Session.Query(query, 1).ElapsedMs).ToList();
        return Ok(new { coldMs = cold.ElapsedMs, warmMs = warm, columns = cold.Columns.Count,
            hint = "Большая разница холодного и тёплого времени — дорогой Storage Engine (сканы); маленькая — Formula Engine (итерации, контекст)." });
    }

    [Tool("validate_dax")]
    [Description("Проверить DAX-выражение меры без сохранения: синтаксис и ссылки на объекты.")]
    public string ValidateDax([Description("Таблица, в которой будет мера")] string table,
                              [Description("Выражение меры")] string expression)
    {
        var q = $"DEFINE MEASURE '{table.Replace("'", "''")}'[__pbix_toolkit_check] = {expression}\nEVALUATE ROW(\"v\", [__pbix_toolkit_check])";
        try
        {
            var r = Session.Query(q, 1);
            return Ok(new { valid = true, sampleValue = safety.MetadataOnly ? null : r.Rows.FirstOrDefault()?[0], r.ElapsedMs });
        }
        catch (Exception e)
        {
            return Ok(new { valid = false, error = e.Message });
        }
    }

    // ------------------------------------------------------------------ размер модели
    [Tool("vertipaq_stats")]
    [Description("Размер модели по столбцам и таблицам (словарь + данные) и кардинальность. Показывает, что раздувает модель.")]
    public string VertipaqStats([Description("Сколько самых больших столбцов вернуть")] int top = 25)
    {
        var dict = new Dictionary<(string T, string C), (long Dict, long Data, string Attr)>();
        foreach (DataRow r in Session.Dmv("SELECT DIMENSION_NAME, COLUMN_ID, ATTRIBUTE_NAME, DICTIONARY_SIZE, COLUMN_TYPE FROM $SYSTEM.DISCOVER_STORAGE_TABLE_COLUMNS").Rows)
        {
            if (!string.Equals(r["COLUMN_TYPE"]?.ToString(), "BASIC_DATA", StringComparison.OrdinalIgnoreCase)) continue;
            var key = (r["DIMENSION_NAME"].ToString()!, r["COLUMN_ID"].ToString()!);
            dict[key] = (Convert.ToInt64(r["DICTIONARY_SIZE"]), 0, r["ATTRIBUTE_NAME"].ToString()!);
        }
        var tableTotals = new Dictionary<string, long>();
        foreach (DataRow r in Session.Dmv("SELECT DIMENSION_NAME, COLUMN_ID, USED_SIZE FROM $SYSTEM.DISCOVER_STORAGE_TABLE_COLUMN_SEGMENTS").Rows)
        {
            var t = r["DIMENSION_NAME"].ToString()!;
            var size = Convert.ToInt64(r["USED_SIZE"]);
            tableTotals[t] = tableTotals.GetValueOrDefault(t) + size;
            var key = (t, r["COLUMN_ID"].ToString()!);
            if (dict.TryGetValue(key, out var v)) dict[key] = v with { Data = v.Data + size };
        }
        foreach (var (k, v) in dict) tableTotals[k.T] = tableTotals.GetValueOrDefault(k.T) + v.Dict;

        var cardinality = new Dictionary<(string, string), long>();
        try
        {
            var stats = Session.Query("EVALUATE COLUMNSTATISTICS()", 100000);
            int ti = stats.Columns.IndexOf("Table Name"), ci = stats.Columns.IndexOf("Column Name"), ki = stats.Columns.IndexOf("Cardinality");
            foreach (var row in stats.Rows)
                cardinality[(row[ti]?.ToString() ?? "", row[ci]?.ToString() ?? "")] = Convert.ToInt64(row[ki] ?? 0);
        }
        catch (Exception) { /* старый движок без COLUMNSTATISTICS */ }

        var total = tableTotals.Values.Sum();
        var columns = dict.Select(kv => new
        {
            table = kv.Key.T,
            column = kv.Value.Attr,
            totalKb = (kv.Value.Dict + kv.Value.Data) / 1024,
            dictionaryKb = kv.Value.Dict / 1024,
            dataKb = kv.Value.Data / 1024,
            cardinality = cardinality.TryGetValue((kv.Key.T, kv.Value.Attr), out var c) ? c : (long?)null,
            percentOfModel = total > 0 ? Math.Round(100.0 * (kv.Value.Dict + kv.Value.Data) / total, 1) : 0,
        }).OrderByDescending(x => x.totalKb).Take(Math.Clamp(top, 1, 200));
        return Ok(new
        {
            modelKb = total / 1024,
            tables = tableTotals.OrderByDescending(x => x.Value).Select(x => new { table = x.Key, kb = x.Value / 1024 }),
            columns,
            note = "Размеры таблиц включают служебные структуры (связи, иерархии).",
        });
    }

    [Tool("best_practice_check")]
    [Description("Проверить модель по лучшим практикам (связи, типы данных, вычисляемые столбцы, DAX-антипаттерны, форматы). Возвращает список замечаний с рекомендациями.")]
    public string BestPracticeCheck() => Ok(BestPractices.Run(Session));

    // ------------------------------------------------------------------ отчёт
    [Tool("report_layout")]
    [Description("Страницы и визуалы отчёта из файла .pbix: тип визуала, заголовок, какие поля и меры использует. Читает копию файла, Desktop не трогает.")]
    public string ReportLayout([Description("Путь к .pbix. Если пусто — путь открытого файла, если Desktop его передал")] string? pbixPath = null)
    {
        var path = string.IsNullOrWhiteSpace(pbixPath) ? Session.Instance.PbixPath : pbixPath;
        if (string.IsNullOrWhiteSpace(path))
            throw new InvalidOperationException("Путь к .pbix неизвестен (файл открыт через меню Desktop). Передайте pbixPath.");
        return Ok(PbixLayout.Read(path));
    }

    // ------------------------------------------------------------------ изменения
    [Tool("upsert_measure", Writes = true)]
    [Description("Создать или изменить меру в открытой модели. Перед изменением проверяет DAX и делает резервную копию модели. Файл пользователь сохраняет сам (Ctrl+S).")]
    public string UpsertMeasure([Description("Таблица, где хранится мера")] string table,
                                [Description("Имя меры")] string name,
                                [Description("DAX-выражение")] string expression,
                                [Description("Строка формата, например \"#,0\" или \"0.0%\"")] string? formatString = null,
                                [Description("Описание меры")] string? description = null,
                                [Description("Папка отображения")] string? displayFolder = null)
    {
        var t = Session.Model.Tables.Find(table) ?? throw new InvalidOperationException($"Таблица '{table}' не найдена");
        var check = JsonNode.Parse(ValidateDax(table, expression))!;
        if (check["valid"]?.GetValue<bool>() != true)
            return Ok(new { saved = false, error = check["error"]?.ToString() });
        var backup = Session.Backup();
        var existing = Session.Model.Tables.SelectMany(x => x.Measures).FirstOrDefault(x => x.Name.Equals(name, StringComparison.OrdinalIgnoreCase));
        if (existing is not null && existing.Table != t)
            throw new InvalidOperationException($"Мера '{name}' уже есть в таблице '{existing.Table.Name}'");
        var measure = existing ?? new Tom.Measure { Name = name };
        var before = existing?.Expression;
        measure.Expression = expression;
        if (formatString is not null) measure.FormatString = formatString;
        if (description is not null) measure.Description = description;
        if (displayFolder is not null) measure.DisplayFolder = displayFolder;
        if (existing is null) t.Measures.Add(measure);
        Session.Model.SaveChanges();
        return Ok(new { saved = true, created = existing is null, before, backup,
            error = string.IsNullOrEmpty(measure.ErrorMessage) ? null : measure.ErrorMessage,
            reminder = "Изменение уже в Desktop. Сохраните файл (Ctrl+S), чтобы оно осталось." });
    }

    [Tool("delete_measure", Writes = true)]
    [Description("Удалить меру из открытой модели (с резервной копией модели).")]
    public string DeleteMeasure([Description("Имя меры")] string name)
    {
        var measure = Session.Model.Tables.SelectMany(x => x.Measures).FirstOrDefault(x => x.Name.Equals(name, StringComparison.OrdinalIgnoreCase))
                      ?? throw new InvalidOperationException($"Мера '{name}' не найдена");
        var backup = Session.Backup();
        var expr = measure.Expression;
        measure.Table.Measures.Remove(measure);
        Session.Model.SaveChanges();
        return Ok(new { deleted = name, expression = expr, backup });
    }

    public void Dispose() => _session?.Dispose();
}
