using System.Globalization;

// Only the owner opts in via the local digest tool. No titles, images or addresses.
sealed class DigestJournal(string folder)
{
    readonly string directory = Path.Combine(folder, "events");
    long last;
    string? current;

    public void Record(string id = "-")
    {
        if (!File.Exists(Path.Combine(folder, "digest.enabled"))) return;
        var now = DateTimeOffset.UtcNow;
        var seconds = now.ToUnixTimeSeconds();
        if (id == "-" && seconds - last < 50) return;
        var day = now.ToOffset(TimeSpan.FromHours(8)).ToString("yyyy-MM-dd", CultureInfo.InvariantCulture);
        try
        {
            if (current != day)
            {
                Directory.CreateDirectory(directory);
                foreach (var path in Directory.EnumerateFiles(directory, "????-??-??.log"))
                {
                    if (DateTime.TryParseExact(Path.GetFileNameWithoutExtension(path), "yyyy-MM-dd",
                        CultureInfo.InvariantCulture, DateTimeStyles.None, out var date)
                        && date < now.ToOffset(TimeSpan.FromHours(8)).Date.AddDays(-3))
                        File.Delete(path);
                }
                current = day;
            }
            File.AppendAllText(Path.Combine(directory, day + ".log"), $"{seconds} {id}\n");
            if (id == "-") last = seconds;
        }
        catch (Exception e) when (e is IOException or UnauthorizedAccessException) { }
    }
}
