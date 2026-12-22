using System.Drawing;
using System.Drawing.Imaging;
using System.Security.Cryptography;
using System.Text;
using System.Text.RegularExpressions;

internal sealed class ThumbnailCache(string folder)
{
    const int MaxBytes = 2_000_000;
    const int MaxFiles = 100;
    const long MaxTotal = 16 * 1024 * 1024;
    static readonly TimeSpan Lifetime = TimeSpan.FromDays(7);
    static readonly HttpClient Http = new(new HttpClientHandler { AllowAutoRedirect = false })
    {
        Timeout = TimeSpan.FromSeconds(4),
        MaxResponseContentBufferSize = MaxBytes
    };

    // A single client shares its cache between the toast and the in-app feed.
    readonly string root = Path.GetFullPath(folder);
    readonly SemaphoreSlim downloads = new(4);
    readonly object fileLock = new();
    readonly Dictionary<string, Task<string?>> pending = new();

    public async Task<string?> GetAsync(string id, string? source, CancellationToken ct)
    {
        if (ct.IsCancellationRequested || string.IsNullOrEmpty(id) ||
            !Regex.IsMatch(id, @"\Am[0-9]{8,14}\z") ||
            !Uri.TryCreate(source, UriKind.Absolute, out var uri) ||
            uri.Scheme != Uri.UriSchemeHttps || uri.Host != "static.mercdn.net" ||
            !uri.IsDefaultPort || uri.UserInfo.Length != 0) return null;

        var hash = SHA256.HashData(Encoding.UTF8.GetBytes(uri.AbsoluteUri));
        var path = Path.Combine(root, $"{id}-{Convert.ToHexString(hash.AsSpan(0, 8))}.jpg");
        Task<string?> task;
        lock (pending)
        {
            if (!pending.TryGetValue(path, out task!))
            {
                // Run file reads and GDI+ decoding off the UI thread. A canceled
                // card must not cancel the same image requested by a toast.
                task = Task.Run(async () =>
                {
                    try { return await LoadAsync(path, uri); }
                    finally { lock (pending) pending.Remove(path); }
                });
                pending.Add(path, task);
            }
        }
        try { return await task.WaitAsync(ct).ConfigureAwait(false); }
        catch (OperationCanceledException) { return null; }
    }

    async Task<string?> LoadAsync(string path, Uri uri)
    {
        await downloads.WaitAsync();
        try
        {
            lock (fileLock)
            {
                var info = new FileInfo(path);
                if (info.Exists && info.Length is > 0 and <= MaxBytes && ValidJpeg(File.ReadAllBytes(path)))
                {
                    info.LastWriteTimeUtc = DateTime.UtcNow;
                    return path;
                }
            }

            // GetByteArrayAsync buffers the response under the HttpClient hard
            // limit, including responses that omit Content-Length.
            var data = await Http.GetByteArrayAsync(uri);
            if (data.Length > MaxBytes || !ValidJpeg(data)) return null;
            lock (fileLock)
            {
                Directory.CreateDirectory(root);
                var temp = $"{path}.{Guid.NewGuid():N}.tmp";
                try
                {
                    File.WriteAllBytes(temp, data);
                    File.Move(temp, path, overwrite: true);
                }
                finally { File.Delete(temp); }
                TrimCore(path);
            }
            return path;
        }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException or
                                    HttpRequestException or OperationCanceledException)
        {
            return null;
        }
        finally { downloads.Release(); }
    }

    static bool ValidJpeg(byte[] data)
    {
        if (data.Length < 4 || data[0] != 0xff || data[1] != 0xd8 ||
            data[^2] != 0xff || data[^1] != 0xd9) return false;
        try
        {
            using var stream = new MemoryStream(data, writable: false);
            using var image = Image.FromStream(stream, useEmbeddedColorManagement: false, validateImageData: true);
            return image.RawFormat.Guid == ImageFormat.Jpeg.Guid &&
                   image.Width <= 2048 && image.Height <= 2048;
        }
        catch (Exception ex) when (ex is ArgumentException or OutOfMemoryException or
                                    System.Runtime.InteropServices.ExternalException)
        {
            return false;
        }
    }

    // Both v1.1.0 plain item IDs and v1.1.1 hashed names are ours.
    static readonly Regex CacheName = new(
        @"\Am[0-9]{8,14}(?:-[a-f0-9]{16})?\.jpg(?:\.[a-f0-9]{32}\.tmp|\.tmp)?\z",
        RegexOptions.IgnoreCase | RegexOptions.CultureInvariant);

    public void Trim()
    {
        lock (fileLock) TrimCore(null);
    }

    void TrimCore(string? keep)
    {
        try
        {
            var directory = new DirectoryInfo(root);
            if (!directory.Exists) return;
            var now = DateTime.UtcNow;
            var count = 0;
            long bytes = 0;
            foreach (var file in directory.EnumerateFiles()
                .Where(f => CacheName.IsMatch(f.Name))
                .OrderByDescending(f => f.FullName == keep)
                .ThenByDescending(f => f.LastWriteTimeUtc))
            {
                try
                {
                    var age = now - file.LastWriteTimeUtc;
                    if (file.Extension.Equals(".tmp", StringComparison.OrdinalIgnoreCase))
                    {
                        if (age >= TimeSpan.FromMinutes(10)) file.Delete();
                        continue;
                    }
                    if (age >= Lifetime || file.Length is <= 0 or > MaxBytes ||
                        count >= MaxFiles || bytes + file.Length > MaxTotal)
                    {
                        file.Delete();
                        continue;
                    }
                    count++;
                    bytes += file.Length;
                }
                catch (Exception ex) when (ex is IOException or UnauthorizedAccessException)
                {
                    // A retained notification can still be reading this file.
                }
            }
        }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException) { }
    }
}
