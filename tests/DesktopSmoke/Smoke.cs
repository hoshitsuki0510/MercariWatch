using System.IO;
using System.Security.Cryptography;
using System.Net.Http;
using System.Text.Json;
using System.Net;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Automation.Peers;
using System.Windows.Automation.Provider;
using Microsoft.Win32;
using System.Windows.Media;
using System.Windows.Media.Imaging;
using System.Xml.Linq;

static class Smoke
{
    static void Require(bool test, string label)
    {
        if (!test) throw new InvalidOperationException(label);
    }

    static void Press(Button button) => button.RaiseEvent(new RoutedEventArgs(Button.ClickEvent));

    static async Task Until(Func<bool> ready, string label)
    {
        for (int i = 0; i < 200 && !ready(); ++i) await Task.Delay(100);
        Require(ready(), label);
    }

    [STAThread]
    static int Main(string[] args)
    {
        var app = new Application();
        var root = args[0];
        var images = args[1];
        var toasts = new List<XElement>();
        bool friend = args[2] == "friend";
        string profile = Path.Combine(root, "connection.dat");
        if (!friend)
            File.WriteAllBytes(profile, ProtectedData.Protect(File.ReadAllBytes(Path.Combine(root, "test-profile")), null,
                DataProtectionScope.CurrentUser));
        if (Environment.GetEnvironmentVariable("MW_SMOKE_LIVE_IMAGE") != "1")
        {
            // Exercise decoding, the card and the toast even when the listing expires.
            var url = "https://static.mercdn.net/thumb/item/jpeg/m56978893075_1.jpg?1795072763";
            var digest = SHA256.HashData(System.Text.Encoding.UTF8.GetBytes(url));
            var cached = Path.Combine(root, $"m56978893075-{Convert.ToHexString(digest.AsSpan(0, 8))}.jpg");
            var logo = new IconBitmapDecoder(new Uri("pack://application:,,,/MercariWatch;component/Watch.ico"),
                BitmapCreateOptions.PreservePixelFormat, BitmapCacheOption.OnLoad);
            var jpeg = new JpegBitmapEncoder();
            jpeg.Frames.Add(logo.Frames.MaxBy(frame => frame.PixelWidth)!);
            using var image = File.Create(cached);
            jpeg.Save(image);
        }
        var github = new GitHub();
        var updater = new Releases(github, Path.Combine(root, "downloads"));
        string? launched = null;
        // This isolated registry path is never processed by Windows at sign-in.
        var testKey = $@"Software\MercariWatch-Smoke-{Guid.NewGuid():N}";
        var executable = Path.Combine(root, "煤炉 好价", "MercariWatch.exe");
        var startup = new StartupRegistration(executable, testKey);
        var w = new WatchWindow(root, root, startup, toasts.Add, updater, path => launched = path);
        app.ShutdownMode = ShutdownMode.OnExplicitShutdown;
        async Task Snapshot(string file)
        {
            await Task.Delay(420);
            var dpi = VisualTreeHelper.GetDpi(w);
            var bitmap = new RenderTargetBitmap((int)(w.Layout.ActualWidth * dpi.DpiScaleX),
                (int)(w.Layout.ActualHeight * dpi.DpiScaleY), dpi.PixelsPerInchX, dpi.PixelsPerInchY,
                PixelFormats.Pbgra32);
            bitmap.Render(w.Layout);
            var encoder = new PngBitmapEncoder();
            encoder.Frames.Add(BitmapFrame.Create(bitmap));
            using var stream = File.Create(Path.Combine(images, file + ".png"));
            encoder.Save(stream);
        }
        app.Startup += async (_, _) =>
        {
            try
            {
                w.Start(background: !friend);
                if (!friend)
                {
                    await Until(() => w.Email.IsEnabled, "owner connected in tray");
                    Require(!w.IsVisible, "sign-in launch remains hidden");
                    w.Restore();
                }
                await Until(() => w.IsVisible && w.IsLoaded, "window visible");
                Console.WriteLine("DPI " + VisualTreeHelper.GetDpi(w).PixelsPerInchX);
                await Until(() => w.CheckButton.IsEnabled && w.UpdateBanner.IsVisible, "new release");
                if (friend)
                {
                    await Until(() => w.Problem.IsVisible && w.Problem.Text.Contains("中断"), "disconnect hint");
                    Press(w.Gear);
                    Press(w.Preview);
                    await Until(() => w.Cards.Children.OfType<AlertCard>().Any(c => c.Kind.Text == "本地预览"),
                        "distinguish offline preview");
                    Require(((AlertCard)w.Cards.Children[0]).Price.Text == "¥53.96", "offline preview total");
                    Press(w.Gear);
                    Press(((AlertCard)w.Cards.Children[0]).Dismiss);
                    Require(w.Empty.IsVisible, "empty after dismissing local preview");
                    toasts.RemoveAll(t => t.Value.Contains("本地预览"));
                    await Until(() => toasts.Count >= 2, "anonymous push");
                    await Until(() => w.Preview.IsEnabled, "offline preview completed");
                    Require(toasts.All(t => !t.Value.Contains("本地预览")), "no delayed toast for dismissed sample");
                    Require(!w.Problem.IsVisible, "automatic reconnect");
                    Press(w.Gear);
                    Require(!w.MailPanel.IsVisible && !File.Exists(profile) && !File.Exists(Path.Combine(root,"device.dat")), "no account");
                    await Until(() => w.AutoStart.IsVisible, "startup toggle visible to friends");
                    Require(w.AutoStart.IsEnabled && w.AutoStart.IsChecked == false, "startup off by default");
                    await Snapshot("friend-update");
                    Require(Releases.Notes(new Version(254,0,1)) == "https://github.com/hoshitsuki0510/MercariWatch/releases/tag/v254.0.1", "release page");
                    Press(w.Later);
                    var skip = Path.Combine(root, "dismissed-version.txt");
                    Require(!w.UpdateBanner.IsVisible && File.ReadAllText(skip) == "254.0.1", "dismiss release");
                    async Task Check(string mode)
                    {
                        github.Mode = mode;
                        Press(w.CheckButton);
                        await Until(() => w.CheckButton.IsEnabled, mode);
                    }
                    foreach (var mode in new[] { "uploading", "missing" })
                    {
                        await Check(mode);
                        Require(!w.UpdateBanner.IsVisible && w.UpdateHint.Text.Contains("尚未就绪"), "asset pending");
                    }
                    foreach (var mode in new[] { "bad-url", "bad-owner", "no-digest", "offline" })
                    {
                        await Check(mode);
                        Require(!w.UpdateBanner.IsVisible && w.UpdateHint.Text.Contains("重试"), "bad metadata");
                    }
                    await Check("preview");
                    Require(!w.UpdateBanner.IsVisible && File.Exists(skip), "prerelease");
                    await Check("ok");
                    Require(w.UpdateBanner.IsVisible && !File.Exists(skip), "manual check after dismiss");
                    w.Width = w.MinWidth;
                    await Snapshot("narrow-update");
                    Press(w.Preview);
                    await Until(() => toasts.Count == 3, "public preview");
                    foreach (var failure in new[]{ "corrupt", "redirect", "truncated" })
                    {
                        github.Mode = failure;
                        Press(w.UpdateNow);
                        await Until(() => w.UpdateNow.IsEnabled, "retry");
                        Require(launched == null && !Directory.EnumerateFiles(root,"*.msi",SearchOption.AllDirectories).Any() &&
                            !Directory.EnumerateFiles(root,"*.part",SearchOption.AllDirectories).Any(), "unsafe download");
                    }
                    github.Mode = "ok";
                    Press(w.UpdateNow);
                    await Until(() => launched != null, "installer");
                    Require(File.ReadAllBytes(launched!).SequenceEqual(GitHub.Data), "download bytes");
                    Console.WriteLine("Anonymous feed, preview, GitHub download, retry and integrity passed.");
                    app.Shutdown(0);
                    return;
                }
                await Until(() => w.Email.IsEnabled, "owner");
                github.Mode = "current";
                Press(w.CheckButton);
                await Until(() => !w.UpdateBanner.IsVisible, "same version");
                await Snapshot("empty");
                Press(w.Gear);
                Press(w.Light);
                Require(w.AutoStart.IsEnabled && w.AutoStart.IsChecked == false, "default startup setting");
                var toggle = (IToggleProvider)new ToggleButtonAutomationPeer(w.AutoStart);
                toggle.Toggle();
                using (var entry = Registry.CurrentUser.OpenSubKey(testKey))
                {
                    Require((string?)entry?.GetValue("MercariWatch") == $"\"{executable}\" --tray", "quoted startup command");
                    Require(new StartupRegistration(executable, testKey).Enabled == true, "persist startup");
                }
                Press(w.Gear);
                Press(w.Gear);
                Require(w.AutoStart.IsChecked == true, "reload startup");
                async Task SetAddress(string address, string? status = null)
                {
                    w.Email.Text = address;
                    Require(w.Save.IsEnabled, "edit");
                    Press(w.Save);
                    await Until(() => w.Email.IsEnabled && !w.Save.IsEnabled, "save");
                    Require(w.Email.Text == address, "saved email");
                    Require(status == null ? w.MailHint.Visibility == Visibility.Collapsed :
                        w.MailHint.IsVisible && w.MailHint.Text.Contains(status), "cloud mail status");
                }
                Require(w.MailHint.Text.Contains("已关闭"), "empty recipient");
                await SetAddress("reader@example.org");
                await SetAddress("changed@example.org", "尚未启用");
                await SetAddress("", "已关闭");
                await SetAddress("reader@example.org");
                await Snapshot("settings");
                toggle.Toggle();
                using (var entry = Registry.CurrentUser.OpenSubKey(testKey))
                    Require(w.AutoStart.IsChecked == false && entry?.GetValue("MercariWatch") == null, "remove startup");
                Press(w.Gear);
                await Until(() => toasts.Count >= 2, "feed");
                Require(toasts.Count == 2 && toasts.All(x => !x.ToString().Contains("测试") &&
                    !x.ToString().Contains("样例") && !x.ToString().Contains("预览")), "real labels");
                Require(toasts.Any(x=>x.Descendants("image").Any()) && toasts.Any(x=>!x.Descendants("image").Any()), "image fallback");
                Require(w.Cards.Children.Count == 2 && w.Cards.Children.OfType<AlertCard>().Any(c => c.Picture.Source != null), "photo");
                var single = w.Cards.Children.OfType<AlertCard>().Single(c => c.Kind.Text == "降价");
                var pack = w.Cards.Children.OfType<AlertCard>().Single(c => c.Kind.Text == "上新");
                Require(single.Price.Text == "¥53.92" && pack.Price.Text == "¥149.40", "totals for new and legacy payloads");
                var headings = toasts.Select(x => x.Descendants("text").First().Value).ToList();
                Require(headings.Contains("降价 · ¥53.92") && headings.Contains("上新 · ¥149.40"), "toast totals");
                await Snapshot("feed");
                if (Environment.GetEnvironmentVariable("MW_SMOKE_INTERACTIVE") == "1")
                {
                    w.Title = "煤炉好价 · 卡片测试";
                    await Until(() => pack.IsMouseOver && pack.Highlight.Opacity > 0.99, "hover");
                    await Snapshot("hover");
                }
                w.Width = w.MinWidth;
                Press(w.Gear);
                Press(w.Dark);
                await Snapshot("narrow-settings");
                var first = (AlertCard)w.Cards.Children[0];
                Require(first.Product.Foreground == w.Resources["Ink"], "dark title");
                Press(w.Preview);
                await Until(() => toasts.Count == 3, "preview");
                Require(toasts.Last().ToString().Contains("预览") && !toasts.Last().ToString().Contains("历史样例"), "sample label");
                Press(w.Gear);
                await Snapshot("narrow-dark");
                Press(pack.Dismiss);
                Require(!w.Cards.Children.Contains(pack) && w.Cards.Children.Contains(single) &&
                    w.Cards.Children.Count == 2 && !w.Empty.IsVisible, "dismiss only the selected card");
                Press(single.Dismiss);
                Press(((AlertCard)w.Cards.Children[0]).Dismiss);
                Require(w.Cards.Children.Count == 0 && w.Empty.IsVisible, "empty after last dismissal");
                var entries = Directory.GetFiles(Path.Combine(root, "events")).SelectMany(File.ReadAllLines).ToList();
                Require(entries.Count(s => !s.EndsWith(" -")) == 2 && entries.Any(s => s.EndsWith(" -")), "journal");
                Console.WriteLine("Tray startup, opt-in, owner, cloud mail changes, card images, totals, toast XML and journal passed.");
                app.Shutdown(0);
            }
            catch (Exception ex) { Console.WriteLine(ex); app.Shutdown(1); }
        };
        try { return app.Run(); }
        finally { Registry.CurrentUser.DeleteSubKey(testKey, throwOnMissingSubKey: false); }
    }
}

    sealed class GitHub : HttpMessageHandler
    {
        public string Mode = "ok";
        public static readonly byte[] Data = [1,2,3,4];
        protected override Task<HttpResponseMessage> SendAsync(HttpRequestMessage request, CancellationToken ct)
        {
            var uri = request.RequestUri!;
            const string repo = "hoshitsuki0510/MercariWatch";
            string version = Mode == "current" ? Releases.Current.ToString() : "254.0.1";
            string name = $"MercariWatch-{version}-x64.msi";
            string url = $"https://github.com/{repo}/releases/download/v{version}/{name}";
            var reply = new HttpResponseMessage(HttpStatusCode.OK);
            if (Mode == "offline") throw new HttpRequestException();
            if (uri.AbsoluteUri == $"https://api.github.com/repos/{repo}/releases/latest")
                reply.Content = new StringContent(JsonSerializer.Serialize(new {
                    tag_name = "v" + version, draft = false, prerelease = Mode == "preview",
                    assets = new[] { new { name = Mode == "missing" ? "source.zip" : name, size = Data.Length, state = Mode == "uploading" ? "starter" : "uploaded",
                        browser_download_url = Mode == "bad-url" ? "https://example.org/a.msi" : url,
                        digest = Mode == "no-digest" ? null : "sha256:" + Convert.ToHexString(SHA256.HashData(Data)) } }
                }));
            else if (uri.AbsoluteUri == $"https://api.github.com/repos/{repo}")
                reply.Content = new StringContent(JsonSerializer.Serialize(new { full_name = repo, owner = new { id = Mode == "bad-owner" ? 1 : 244262344 } }));
            else if (uri.AbsoluteUri == url)
            {
                reply.StatusCode = HttpStatusCode.Redirect;
                reply.Headers.Location = new Uri(Mode == "redirect" ? "https://example.org/bad" : "https://release-assets.githubusercontent.com/file");
            }
            else
                reply.Content = new ByteArrayContent(Mode == "corrupt" ? [1,2,3,9] : Mode == "truncated" ? [1,2] : Data);
            return Task.FromResult(reply);
        }
    }
