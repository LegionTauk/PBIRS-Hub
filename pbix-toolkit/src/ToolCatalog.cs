using System.Reflection;
using Microsoft.Extensions.AI;

namespace PbixToolkit;

/// <summary>Единый список инструментов для MCP и встроенного чата с учётом настроек безопасности.</summary>
public static class ToolCatalog
{
    public static List<AIFunction> Build(PbixTools tools, SafetyConfig safety)
    {
        var list = new List<AIFunction>();
        foreach (var method in typeof(PbixTools).GetMethods(BindingFlags.Public | BindingFlags.Instance))
        {
            var attr = method.GetCustomAttribute<ToolAttribute>();
            if (attr is null) continue;
            if (attr.Writes && !safety.AllowWrite) continue;
            if (attr.ReturnsData && safety.MetadataOnly) continue;
            list.Add(AIFunctionFactory.Create(method, tools, new AIFunctionFactoryOptions { Name = attr.Name }));
        }
        return list;
    }
}
