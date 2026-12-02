using System.Text.RegularExpressions;
using Tom = Microsoft.AnalysisServices.Tabular;

namespace PbixToolkit;

public sealed record Finding(string Severity, string Rule, string Object, string Detail, string Suggestion);

/// <summary>Набор проверок модели в духе Best Practice Analyzer. Эвристики: результат — повод посмотреть, а не приговор.</summary>
public static partial class BestPractices
{
    [GeneratedRegex(@"\b(IFERROR|ISERROR)\s*\(", RegexOptions.IgnoreCase)]
    private static partial Regex IfErrorRe();

    [GeneratedRegex(@"\bFILTER\s*\(\s*(ALL\s*\(\s*)?'?[\w\s]+'?\s*,", RegexOptions.IgnoreCase)]
    private static partial Regex FilterTableRe();

    [GeneratedRegex(@"(\]|\))\s*/\s*(\[|\(|[A-Za-z'])")]
    private static partial Regex DivisionRe();

    [GeneratedRegex(@"\b(SUMX|AVERAGEX|COUNTX|MAXX|MINX)\s*\(\s*FILTER\s*\(", RegexOptions.IgnoreCase)]
    private static partial Regex IteratorFilterRe();

    public static List<Finding> Run(ModelSession s)
    {
        var m = s.Model;
        var f = new List<Finding>();
        var rels = m.Relationships.OfType<Tom.SingleColumnRelationship>().ToList();

        foreach (var r in rels)
        {
            var name = $"'{r.FromTable.Name}'[{r.FromColumn.Name}] → '{r.ToTable.Name}'[{r.ToColumn.Name}]";
            if (r.CrossFilteringBehavior == Tom.CrossFilteringBehavior.BothDirections)
                f.Add(new("warning", "Двунаправленная связь", name, "Фильтр идёт в обе стороны.",
                    "Оставьте одно направление; где нужно — CROSSFILTER() внутри конкретной меры."));
            if (r.FromCardinality == Tom.RelationshipEndCardinality.Many && r.ToCardinality == Tom.RelationshipEndCardinality.Many)
                f.Add(new("warning", "Связь многие-ко-многим", name, "Неочевидные итоги и медленные запросы.",
                    "Проверьте ключи; обычно нужна таблица-мост или измерение с уникальным ключом."));
        }

        var autoDate = m.Tables.Where(t => t.Name.StartsWith("LocalDateTable_") || t.Name.StartsWith("DateTableTemplate_")).ToList();
        if (autoDate.Count > 0)
            f.Add(new("warning", "Автоматическая дата/время", $"{autoDate.Count} скрытых таблиц дат",
                "Для каждого столбца даты Desktop создаёт свою таблицу — это раздувает модель.",
                "Отключите «Автоматическая дата/время» в параметрах файла и используйте одну таблицу дат, помеченную как таблица дат."));

        var userTables = m.Tables.Where(t => !autoDate.Contains(t)).ToList();
        if (!userTables.Any(t => t.DataCategory == "Time"))
            f.Add(new("info", "Нет таблицы дат", "модель", "Ни одна таблица не помечена как таблица дат.",
                "Создайте таблицу дат и отметьте её (Mark as date table) для корректной работы time intelligence."));

        foreach (var t in userTables)
        {
            var related = rels.Any(r => r.FromTable == t || r.ToTable == t);
            var onlyMeasures = t.Columns.All(c => c.Type == Tom.ColumnType.RowNumber || c.IsHidden) && t.Measures.Count > 0;
            if (!related && !onlyMeasures && t.CalculationGroup is null && t.Columns.Count > 2)
                f.Add(new("info", "Таблица без связей", t.Name, "Таблица не связана с остальной моделью.",
                    "Если она нужна для фильтрации — добавьте связь; если нет — удалите из модели."));

            foreach (var c in t.Columns)
            {
                if (c.Type == Tom.ColumnType.RowNumber) continue;
                var obj = $"'{t.Name}'[{c.Name}]";
                if (c is Tom.CalculatedColumn cc)
                    f.Add(new("info", "Вычисляемый столбец", obj, Short(cc.Expression),
                        "Если столбец нужен только для агрегации — замените мерой; если для фильтров — посчитайте в Power Query или источнике."));
                if (c.DataType == Tom.DataType.Double)
                    f.Add(new("info", "Тип с плавающей точкой", obj, "Decimal Number (Double).",
                        "Для денег и количеств используйте Fixed Decimal (Currency) или Whole Number: меньше размер и нет ошибок округления."));
                var keyLike = c.Name.EndsWith("ID", StringComparison.OrdinalIgnoreCase) || c.Name.EndsWith("Key", StringComparison.OrdinalIgnoreCase)
                              || c.Name.EndsWith("Код", StringComparison.OrdinalIgnoreCase);
                if (keyLike && c.SummarizeBy != Tom.AggregateFunction.None && c.DataType is Tom.DataType.Int64 or Tom.DataType.Double or Tom.DataType.Decimal)
                    f.Add(new("info", "Ключ суммируется", obj, $"SummarizeBy = {c.SummarizeBy}.",
                        "Установите «Не суммировать» и скройте ключевые столбцы, используемые только в связях."));
                if (keyLike && !c.IsHidden && rels.Any(r => r.FromColumn == c))
                    f.Add(new("info", "Видимый внешний ключ", obj, "Столбец участвует в связи со стороны «многие».",
                        "Скройте его: пользователи должны фильтровать по столбцам измерения."));
            }

            foreach (var ms in t.Measures)
            {
                var obj = $"[{ms.Name}]";
                var e = ms.Expression ?? "";
                if (!string.IsNullOrEmpty(ms.ErrorMessage))
                    f.Add(new("error", "Мера с ошибкой", obj, ms.ErrorMessage, "Исправьте выражение."));
                if (string.IsNullOrEmpty(ms.FormatString) && !e.TrimStart().StartsWith('"'))
                    f.Add(new("info", "Нет формата", obj, "Формат не задан.", "Задайте формат (#,0 / 0.0% / дата), чтобы визуалы были единообразны."));
                if (IfErrorRe().IsMatch(e))
                    f.Add(new("warning", "IFERROR/ISERROR", obj, Short(e),
                        "Эти функции заставляют движок вычислять дважды. Используйте DIVIDE() и явные проверки."));
                if (DivisionRe().IsMatch(e) && !e.Contains("DIVIDE", StringComparison.OrdinalIgnoreCase))
                    f.Add(new("info", "Деление через /", obj, Short(e), "Используйте DIVIDE(числитель, знаменатель): безопасно при нуле."));
                if (FilterTableRe().IsMatch(e))
                    f.Add(new("warning", "FILTER по таблице", obj, Short(e),
                        "FILTER по всей таблице внутри CALCULATE медленный. Фильтруйте по столбцу: CALCULATE([M], 'T'[Col] = x) или KEEPFILTERS."));
                if (IteratorFilterRe().IsMatch(e))
                    f.Add(new("info", "Итератор по FILTER", obj, Short(e),
                        "Часто быстрее CALCULATE(SUM(...), фильтры по столбцам)."));
            }
        }

        if (m.Roles.Count == 0)
            f.Add(new("info", "Нет ролей RLS", "модель", "Ограничения строк не настроены.",
                "Если отчёт публикуется для разных подразделений — настройте роли и назначьте их в PBIRS."));
        return f.OrderBy(x => x.Severity switch { "error" => 0, "warning" => 1, _ => 2 }).ToList();
    }

    private static string Short(string? s) => s is null ? "" : (s.Length > 200 ? s[..200] + "…" : s).ReplaceLineEndings(" ");
}
