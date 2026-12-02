using System.Data;
using System.Diagnostics;
using Microsoft.AnalysisServices.AdomdClient;
using Tom = Microsoft.AnalysisServices.Tabular;

namespace PbixToolkit;

/// <summary>Подключение к одной открытой модели: TOM для метаданных и изменений, ADOMD.NET для DAX и DMV.</summary>
public sealed class ModelSession : IDisposable
{
    public PbiInstance Instance { get; }
    public Tom.Server Server { get; } = new();
    public Tom.Database Database { get; }
    public Tom.Model Model => Database.Model;
    private readonly AdomdConnection _adomd;

    public ModelSession(PbiInstance instance)
    {
        Instance = instance;
        Server.Connect($"Data Source=localhost:{instance.Port}");
        Database = Server.Databases[0];
        _adomd = new AdomdConnection($"Data Source=localhost:{instance.Port};Catalog={Database.Name}");
        _adomd.Open();
    }

    public (List<string> Columns, List<object?[]> Rows, bool Truncated, long ElapsedMs) Query(string dax, int maxRows)
    {
        var sw = Stopwatch.StartNew();
        using var cmd = new AdomdCommand(dax, _adomd) { CommandTimeout = 600 };
        using var reader = cmd.ExecuteReader();
        var cols = Enumerable.Range(0, reader.FieldCount).Select(reader.GetName).ToList();
        var rows = new List<object?[]>();
        var truncated = false;
        while (reader.Read())
        {
            if (rows.Count >= maxRows) { truncated = true; continue; } // дочитываем, чтобы время было честным
            var vals = new object?[reader.FieldCount];
            reader.GetValues(vals!);
            rows.Add(vals.Select(v => v is DBNull ? null : v).ToArray());
        }
        return (cols, rows, truncated, sw.ElapsedMilliseconds);
    }

    public DataTable Dmv(string query)
    {
        using var cmd = new AdomdCommand(query, _adomd);
        var dt = new DataTable();
        using var reader = cmd.ExecuteReader();
        dt.Load(reader);
        return dt;
    }

    public void ClearCache()
    {
        var xmla = $"""
            <ClearCache xmlns="http://schemas.microsoft.com/analysisservices/2003/engine">
              <Object><DatabaseID>{Database.ID}</DatabaseID></Object>
            </ClearCache>
            """;
        var results = Server.Execute(xmla);
        foreach (Microsoft.AnalysisServices.XmlaResult r in results)
        foreach (Microsoft.AnalysisServices.XmlaMessage msg in r.Messages)
            if (msg is Microsoft.AnalysisServices.XmlaError err) throw new InvalidOperationException(err.Description);
    }

    /// <summary>Резервная копия определения модели (TMSL) перед изменением.</summary>
    public string Backup()
    {
        var dir = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "pbix-toolkit", "backups");
        Directory.CreateDirectory(dir);
        var safe = string.Concat(Instance.Title.Split(Path.GetInvalidFileNameChars()));
        var path = Path.Combine(dir, $"{DateTime.Now:yyyyMMdd-HHmmss}-{safe}.bim");
        File.WriteAllText(path, Tom.JsonSerializer.SerializeDatabase(Database));
        return path;
    }

    public void Dispose()
    {
        _adomd.Dispose();
        if (Server.Connected) Server.Disconnect();
        Server.Dispose();
    }
}
