namespace PbixToolkit;

/// <summary>Метка метода-инструмента. Writes — меняет модель; ReturnsData — возвращает строки данных.</summary>
[AttributeUsage(AttributeTargets.Method)]
public sealed class ToolAttribute(string name) : Attribute
{
    public string Name { get; } = name;
    public bool Writes { get; init; }
    public bool ReturnsData { get; init; }
}
