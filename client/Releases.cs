using System.Diagnostics;
using System.Net;
using System.Security.Cryptography;
using System.Text.Json;
using System.Text.RegularExpressions;
using System.Windows;

record Release(Version Version, Uri Source, long Size, string Sha256);
record ReleaseCheck(Version? Published, Release? Download = null)
{
    public bool Waiting => Published > Releases.Current && Download == null;
}

sealed class Releases
{
    const string Repo = "hoshitsuki0510/MercariWatch";
    const long OwnerId = 244262344;
    const int MaxBytes = 256 * 1024 * 1024;
    const string Api = "https://api.github.com/repos/" + Repo;
    public static readonly Version Current = Version.Parse(typeof(Releases).Assembly.GetName().Version!.ToString(3));
    readonly HttpClient client;
    readonly string folder;

    internal Releases(HttpMessageHandler? handler = null, string? downloadFolder = null)
    {
        client = new HttpClient(handler ?? new HttpClientHandler { AllowAutoRedirect = false, UseCookies = false })
        {
            Timeout = Timeout.InfiniteTimeSpan,
            MaxResponseContentBufferSize = 1024 * 1024
        };
        client.DefaultRequestHeaders.UserAgent.ParseAdd("MercariWatch/" + Current);
        folder = downloadFolder ?? Path.Combine(Environment.GetFolderPath(
            Environment.SpecialFolder.LocalApplicationData), "MercariWatch", "updates");
    }

    public static string Notes(Version version) => $"https://github.com/{Repo}/releases/tag/v{version}";

    public async Task<ReleaseCheck> Latest(CancellationToken ct)
    {
        using var deadline = CancellationTokenSource.CreateLinkedTokenSource(ct);
        deadline.CancelAfter(TimeSpan.FromSeconds(20));
        using var response = await client.GetAsync(Api + "/releases/latest", deadline.Token);
        if (response.StatusCode == HttpStatusCode.NotFound) return new(null);
        response.EnsureSuccessStatusCode();
        using var json = JsonDocument.Parse(await response.Content.ReadAsByteArrayAsync(deadline.Token));
        var release = json.RootElement;
        if (release.GetProperty("draft").GetBoolean() || release.GetProperty("prerelease").GetBoolean()) return new(null);
        var tag = release.GetProperty("tag_name").GetString() ?? "";
        if (!Regex.IsMatch(tag, @"\Av\d{1,3}\.\d{1,3}\.\d{1,5}\z") ||
            !Version.TryParse(tag[1..], out var version) || version.Major > 255 || version.Minor > 255 ||
            version.Build > 65535 || tag != "v" + version) throw new InvalidDataException();
        if (version <= Current) return new(version);
        // Verify the account independently of the repository name in case of a rename.
        using var repo = await client.GetAsync(Api, deadline.Token);
        repo.EnsureSuccessStatusCode();
        using var info = JsonDocument.Parse(await repo.Content.ReadAsByteArrayAsync(deadline.Token));
        if (info.RootElement.GetProperty("owner").GetProperty("id").GetInt64() != OwnerId ||
            info.RootElement.GetProperty("full_name").GetString() != Repo) throw new InvalidDataException();
        var name = $"MercariWatch-{version}-x64.msi";
        var asset = release.GetProperty("assets").EnumerateArray().SingleOrDefault(a => a.GetProperty("name").GetString() == name);
        if (asset.ValueKind == JsonValueKind.Undefined || asset.GetProperty("state").GetString() != "uploaded")
            return new(version);
        var size = asset.GetProperty("size").GetInt64();
        var digest = asset.GetProperty("digest").GetString() ?? "";
        var url = $"https://github.com/{Repo}/releases/download/{tag}/{name}";
        if (asset.GetProperty("browser_download_url").GetString() != url || size is <= 0 or > MaxBytes ||
            !Regex.IsMatch(digest, @"\Asha256:[a-fA-F0-9]{64}\z")) throw new InvalidDataException();
        return new(version, new Release(version, new Uri(url), size, digest[7..]));
    }

    static bool Trusted(Uri uri) => uri.IsAbsoluteUri && uri.Scheme == "https" &&
        uri.IsDefaultPort && uri.UserInfo.Length == 0 && uri.IdnHost is
        "github.com" or "release-assets.githubusercontent.com" or "objects.githubusercontent.com" or "github-releases.githubusercontent.com";

    async Task<HttpResponseMessage> Asset(Uri url, CancellationToken ct)
    {
        for (int i = 0; i < 5 && Trusted(url); ++i)
        {
            var reply = await client.GetAsync(url, HttpCompletionOption.ResponseHeadersRead, ct);
            if (reply.StatusCode == HttpStatusCode.OK) return reply;
            using (reply)
            {
                if ((int)reply.StatusCode is not (301 or 302 or 303 or 307 or 308) ||
                    reply.Headers.Location is not { } next) throw new HttpRequestException();
                url = new Uri(url, next);
            }
        }
        throw new InvalidDataException();
    }

    public async Task<string> Download(Release update, IProgress<int> progress, CancellationToken ct)
    {
        using var deadline = CancellationTokenSource.CreateLinkedTokenSource(ct);
        deadline.CancelAfter(TimeSpan.FromMinutes(15));
        var token = deadline.Token;
        using var response = await Asset(update.Source, token).ConfigureAwait(false);
        if (response.Content.Headers.ContentLength is long length && length != update.Size)
            throw new InvalidDataException();
        Directory.CreateDirectory(folder);
        var path = Path.Combine(folder, $"MercariWatch-{update.Version}-x64.msi");
        var temp = path + "." + Guid.NewGuid().ToString("N") + ".part";
        try
        {
            using var hash = IncrementalHash.CreateHash(HashAlgorithmName.SHA256);
            await using var input = await response.Content.ReadAsStreamAsync(token).ConfigureAwait(false);
            await using (var output = new FileStream(temp, FileMode.CreateNew, FileAccess.Write, FileShare.None, 81920, true))
            {
                var buffer = new byte[81920];
                long count = 0;
                int previous = -1;
                while (true)
                {
                    var read = await input.ReadAsync(buffer, token).ConfigureAwait(false);
                    if (read == 0) break;
                    count += read;
                    if (count > update.Size) throw new InvalidDataException();
                    hash.AppendData(buffer, 0, read);
                    await output.WriteAsync(buffer.AsMemory(0, read), token).ConfigureAwait(false);
                    var percent = (int)(count * 100 / update.Size);
                    if (percent != previous) progress.Report(previous = percent);
                }
                if (count != update.Size || !Convert.ToHexString(hash.GetHashAndReset()).Equals(
                    update.Sha256, StringComparison.OrdinalIgnoreCase)) throw new InvalidDataException();
            }
            token.ThrowIfCancellationRequested();
            File.Move(temp, path, true);
            return path;
        }
        finally { File.Delete(temp); }
    }

    public static void Install(string file)
    {
        using var proc = Process.Start(new ProcessStartInfo(Path.Combine(Environment.SystemDirectory, "msiexec.exe"))
        {
            UseShellExecute = false,
            ArgumentList = { "/i", file, "/passive", "/norestart" }
        }) ?? throw new IOException();
    }
}

internal partial class WatchWindow
{
    readonly Releases updates;
    readonly Action<string> launchInstaller;
    readonly System.Windows.Threading.DispatcherTimer releaseTimer = new() { Interval = TimeSpan.FromMinutes(1) };
    readonly string dismissFile;
    Version? dismissed;
    Release? latest;
    bool updating, checking;
    DateTimeOffset nextCheck;

    void StartReleaseChecks()
    {
        try { Version.TryParse(File.ReadAllText(dismissFile), out dismissed); }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException) { }
        Activated += (_, _) => _ = CheckRelease();
        releaseTimer.Tick += (_, _) => _ = CheckRelease();
        releaseTimer.Start();
        _ = CheckRelease();
    }

    void ShowNotes(object sender, RoutedEventArgs e)
    {
        if (latest != null) Program.Open(Releases.Notes(latest.Version));
    }

    void DismissUpdate(object sender, RoutedEventArgs e)
    {
        if (latest == null || updating || checking) return;
        dismissed = latest.Version;
        UpdateBanner.Visibility = Visibility.Collapsed;
        UpdateHint.Text = $"可更新至 {dismissed}，点击「检查更新」可再次显示。";
        try { File.WriteAllText(dismissFile, dismissed.ToString()); }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException) { }
    }

    async void ManualCheck(object sender, RoutedEventArgs e) => await CheckRelease(true);

    async Task CheckRelease(bool manual = false)
    {
        if (updating || checking || closing) return;
        if (!manual && (!IsVisible || WindowState == WindowState.Minimized || DateTimeOffset.UtcNow < nextCheck))
            return;
        checking = true;
        CheckButton.IsEnabled = UpdateNow.IsEnabled = Later.IsEnabled = false;
        if (manual) UpdateHint.Text = "正在检查更新…";
        try
        {
            var result = await updates.Latest(lifetime.Token);
            nextCheck = DateTimeOffset.UtcNow.AddHours(6);
            latest = result.Download;
            if (manual && latest != null && dismissed == latest.Version)
            {
                dismissed = null;
                try { File.Delete(dismissFile); }
                catch (Exception ex) when (ex is IOException or UnauthorizedAccessException) { }
            }
            UpdateBanner.Visibility = latest != null && latest.Version != dismissed ? Visibility.Visible : Visibility.Collapsed;
            if (latest != null)
            {
                UpdateText.Text = $"发现新版本 {latest.Version}";
                UpdateDetail.Text = $"当前版本 {Releases.Current}  ·  Windows x64";
                UpdateNow.Content = "去更新";
                UpdateHint.Text = latest.Version == dismissed
                    ? $"可更新至 {latest.Version}，点击「检查更新」可再次显示。"
                    : "点击「去更新」从 GitHub 下载。校验通过后将退出应用，安装完成后自动打开。";
            }
            else if (result.Waiting)
            {
                UpdateHint.Text = $"已发布 {result.Published}，Windows x64 安装包尚未就绪。";
                nextCheck = DateTimeOffset.UtcNow.AddMinutes(15);
            }
            else UpdateHint.Text = result.Published == null ? "暂无正式版可供下载。" : "已是最新版本。";
        }
        catch (Exception)
        {
            nextCheck = DateTimeOffset.UtcNow.AddMinutes(15);
            UpdateHint.Text = "暂时无法检查更新。15 分钟后自动重试，也可手动检查。";
        }
        finally { checking = false; CheckButton.IsEnabled = UpdateNow.IsEnabled = Later.IsEnabled = true; }
    }

    async void DoUpdate(object sender, RoutedEventArgs e)
    {
        if (latest is not { } update || updating || checking || closing) return;
        updating = true;
        CheckButton.IsEnabled = UpdateNow.IsEnabled = Later.IsEnabled = false;
        UpdateNow.Content = "下载中";
        UpdateText.Text = "正在从 GitHub 下载…";
        try
        {
            var progress = new Progress<int>(percent =>
            {
                if (updating) UpdateText.Text = $"正在下载 {update.Version}  ·  {percent}%";
            });
            var path = await updates.Download(update, progress, lifetime.Token);
            lifetime.Token.ThrowIfCancellationRequested();
            launchInstaller(path);
            closing = true;
            Close();
        }
        catch (Exception ex)
        {
            UpdateText.Text = ex is InvalidDataException ? "安装包校验失败，已拦截" : "更新失败，请检查网络或稍后再试";
            UpdateNow.Content = "重试";
        }
        finally { updating = false; UpdateNow.IsEnabled = CheckButton.IsEnabled = Later.IsEnabled = true; }
    }
}
