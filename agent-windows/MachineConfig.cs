using System.Security.AccessControl;
using System.Security.Principal;
using System.Text.Json;
using System.Text.Json.Nodes;

namespace PbirsHub.Agent;

/// <summary>Machine configuration in %ProgramData%\PbirsHubAgent: written by the installer, kept across upgrades,
/// readable only by SYSTEM and Administrators because it holds the agent token.</summary>
public static class MachineConfig
{
    public static readonly string Dir =
        Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.CommonApplicationData), "PbirsHubAgent");

    public static readonly string ConfigPath = Path.Combine(Dir, "agent.json");

    public static int Run(string[] args)
    {
        try
        {
            switch (args[0])
            {
                case "--version":
                    Console.WriteLine(typeof(MachineConfig).Assembly.GetName().Version?.ToString(3));
                    return 0;
                case "cleanup":
                    if (Directory.Exists(Dir)) Directory.Delete(Dir, recursive: true);
                    return 0;
                default:
                    return Configure(Option(args, "--hub-url"), Option(args, "--token"));
            }
        }
        catch (Exception e)
        {
            Console.Error.WriteLine(e.Message);
            return 1;
        }
    }

    private static string? Option(string[] args, string name)
    {
        var i = Array.IndexOf(args, name);
        return i >= 0 && i + 1 < args.Length ? args[i + 1].Trim() : null;
    }

    /// <summary>Write HubUrl and Token. An empty or missing value keeps the current one (an upgrade without a new
    /// token keeps the old token).</summary>
    public static int Configure(string? hubUrl, string? token)
    {
        if (!string.IsNullOrEmpty(hubUrl) && (!Uri.TryCreate(hubUrl, UriKind.Absolute, out var u)
                                               || (u.Scheme != Uri.UriSchemeHttps && u.Scheme != Uri.UriSchemeHttp)))
        {
            Console.Error.WriteLine($"Hub URL is not a valid http(s) address: {hubUrl}");
            return 2;
        }
        Directory.CreateDirectory(Dir);
        Protect(new DirectoryInfo(Dir));
        var root = File.Exists(ConfigPath) ? JsonNode.Parse(File.ReadAllText(ConfigPath)) as JsonObject ?? [] : [];
        var agent = root["Agent"] as JsonObject ?? [];
        root["Agent"] = agent;
        if (!string.IsNullOrEmpty(hubUrl)) agent["HubUrl"] = hubUrl.TrimEnd('/');
        if (!string.IsNullOrEmpty(token)) agent["Token"] = token;
        File.WriteAllText(ConfigPath, root.ToJsonString(new JsonSerializerOptions { WriteIndented = true }));
        if (OperatingSystem.IsWindows()) Protect(new FileInfo(ConfigPath));
        return 0;
    }

    private static void Protect(FileSystemInfo target)
    {
        if (!OperatingSystem.IsWindows()) return;
        var system = new SecurityIdentifier(WellKnownSidType.LocalSystemSid, null);
        var admins = new SecurityIdentifier(WellKnownSidType.BuiltinAdministratorsSid, null);
        const InheritanceFlags inherit = InheritanceFlags.ContainerInherit | InheritanceFlags.ObjectInherit;
        if (target is DirectoryInfo d)
        {
            var acl = new DirectorySecurity();
            acl.SetAccessRuleProtection(isProtected: true, preserveInheritance: false);
            acl.AddAccessRule(new FileSystemAccessRule(system, FileSystemRights.FullControl, inherit, PropagationFlags.None, AccessControlType.Allow));
            acl.AddAccessRule(new FileSystemAccessRule(admins, FileSystemRights.FullControl, inherit, PropagationFlags.None, AccessControlType.Allow));
            d.SetAccessControl(acl);
        }
        else if (target is FileInfo f)
        {
            var acl = new FileSecurity();
            acl.SetAccessRuleProtection(isProtected: true, preserveInheritance: false);
            acl.AddAccessRule(new FileSystemAccessRule(system, FileSystemRights.FullControl, AccessControlType.Allow));
            acl.AddAccessRule(new FileSystemAccessRule(admins, FileSystemRights.FullControl, AccessControlType.Allow));
            f.SetAccessControl(acl);
        }
    }
}
