using Microsoft.Win32;

sealed class StartupRegistration(string executable, string keyPath = @"Software\Microsoft\Windows\CurrentVersion\Run")
{
    const string Name = "MercariWatch";
    public const string TrayArgument = "--tray";
    readonly string command = $"\"{executable}\" {TrayArgument}";

    bool OwnsEntry(RegistryKey? key) =>
        command.Equals(key?.GetValue(Name) as string, StringComparison.OrdinalIgnoreCase);

    public bool? Enabled
    {
        get
        {
            try
            {
                using var key = Registry.CurrentUser.OpenSubKey(keyPath);
                return OwnsEntry(key);
            }
            catch (Exception e) when (e is IOException or UnauthorizedAccessException or System.Security.SecurityException)
            {
                return null;
            }
        }
    }

    public bool Set(bool enabled)
    {
        try
        {
            if (enabled)
            {
                if (command.Length > 260) return false;
                using var key = Registry.CurrentUser.CreateSubKey(keyPath);
                key.SetValue(Name, command, RegistryValueKind.String);
            }
            else
            {
                using var key = Registry.CurrentUser.OpenSubKey(keyPath, writable: true);
                if (key != null && OwnsEntry(key)) key.DeleteValue(Name, throwOnMissingValue: false);
            }
            return true;
        }
        catch (Exception e) when (e is IOException or UnauthorizedAccessException or System.Security.SecurityException)
        {
            return false;
        }
    }
}
