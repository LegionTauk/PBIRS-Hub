using System.IO.Compression;
using System.Text;
using System.Text.Json.Nodes;

namespace PbixToolkit;

/// <summary>Чтение страниц и визуалов из .pbix (классический Report/Layout или формат PBIR).</summary>
public static class PbixLayout
{
    public static object Read(string path)
    {
        // Desktop может держать файл открытым: читаем копию
        var tmp = Path.Combine(Path.GetTempPath(), $"pbix-toolkit-{Guid.NewGuid():N}.pbix");
        using (var src = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.ReadWrite | FileShare.Delete))
        using (var dst = File.Create(tmp))
            src.CopyTo(dst);
        try
        {
            using var zip = ZipFile.OpenRead(tmp);
            var legacy = zip.GetEntry("Report/Layout");
            if (legacy is not null) return ReadLegacy(legacy);
            var pbir = zip.Entries.Where(e => e.FullName.StartsWith("Report/definition/pages/", StringComparison.OrdinalIgnoreCase)).ToList();
            if (pbir.Count > 0) return ReadPbir(pbir);
            throw new InvalidOperationException("В файле не найден макет отчёта (Report/Layout или Report/definition).");
        }
        finally
        {
            File.Delete(tmp);
        }
    }

    private static object ReadLegacy(ZipArchiveEntry entry)
    {
        using var s = entry.Open();
        using var reader = new StreamReader(s, Encoding.Unicode);
        var root = JsonNode.Parse(reader.ReadToEnd())!;
        var pages = new List<object>();
        foreach (var section in root["sections"]?.AsArray() ?? [])
        {
            var visuals = new List<object>();
            foreach (var vc in section?["visualContainers"]?.AsArray() ?? [])
            {
                var config = JsonNode.Parse(vc?["config"]?.ToString() ?? "{}");
                var sv = config?["singleVisual"];
                if (sv is null) continue;
                visuals.Add(new
                {
                    type = sv["visualType"]?.ToString(),
                    title = Title(sv["vcObjects"]?["title"]),
                    fields = Fields(sv["projections"]),
                });
            }
            pages.Add(new { name = section?["displayName"]?.ToString(), visuals });
        }
        return new { format = "Layout", pages };
    }

    private static object ReadPbir(List<ZipArchiveEntry> entries)
    {
        var pages = new Dictionary<string, (string? Name, List<object> Visuals)>();
        foreach (var e in entries)
        {
            var parts = e.FullName.Split('/');
            if (parts.Length < 5) continue;
            var pageId = parts[3];
            if (!pages.ContainsKey(pageId)) pages[pageId] = (pageId, []);
            using var reader = new StreamReader(e.Open(), Encoding.UTF8);
            var json = JsonNode.Parse(reader.ReadToEnd());
            if (e.Name.Equals("page.json", StringComparison.OrdinalIgnoreCase))
                pages[pageId] = (json?["displayName"]?.ToString() ?? pageId, pages[pageId].Visuals);
            else if (e.Name.Equals("visual.json", StringComparison.OrdinalIgnoreCase))
            {
                var v = json?["visual"];
                var fields = new List<string>();
                foreach (var (_, role) in v?["query"]?["queryState"]?.AsObject() ?? [])
                foreach (var p in role?["projections"]?.AsArray() ?? [])
                    if (p?["queryRef"]?.ToString() is { } q) fields.Add(q);
                pages[pageId].Visuals.Add(new { type = v?["visualType"]?.ToString(), title = Title(v?["visualContainerObjects"]?["title"]), fields });
            }
        }
        return new { format = "PBIR", pages = pages.Values.Select(p => new { name = p.Name, visuals = p.Visuals }) };
    }

    private static List<string> Fields(JsonNode? projections)
    {
        var result = new List<string>();
        foreach (var (_, role) in projections?.AsObject() ?? [])
        foreach (var p in role?.AsArray() ?? [])
            if (p?["queryRef"]?.ToString() is { } q) result.Add(q);
        return result;
    }

    private static string? Title(JsonNode? title)
    {
        var text = title?[0]?["properties"]?["text"]?["expr"]?["Literal"]?["Value"]?.ToString();
        return text?.Trim('\'');
    }
}
