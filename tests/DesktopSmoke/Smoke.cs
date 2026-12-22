using System.IO;
using System.Security.Cryptography;
using System.Net.Http;
using System.Text.Json;
using System.Net;
using System.Windows;
using System.Windows.Controls;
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
        var github = new GitHub();
        var updater = new Releases(github, Path.Combine(root, "downloads"));
        string? launched = null;
        var w = new WatchWindow(root, root, toasts.Add, updater, path => launched = path);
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
        w.ContentRendered += async (_, _) =>
        {
            try
            {
                Console.WriteLine("DPI " + VisualTreeHelper.GetDpi(w).PixelsPerInchX);
                await Until(() => w.CheckButton.IsEnabled && w.UpdateBanner.IsVisible, "new release");
                if (friend)
                {
                    await Until(() => toasts.Count >= 2, "anonymous push");
                    Press(w.Gear);
                    Require(!w.MailPanel.IsVisible && !File.Exists(profile) && !File.Exists(Path.Combine(root,"device.dat")), "no account");
                    await Snapshot("friend-update");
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
                async Task SetAddress(string address, string status)
                {
                    w.Email.Text = address;
                    Require(w.Save.IsEnabled, "edit");
                    Press(w.Save);
                    await Until(() => w.Email.IsEnabled && !w.Save.IsEnabled, "save");
                    Require(w.Email.Text == address && w.MailHint.Text.Contains(status), "cloud mail status");
                }
                Require(w.MailHint.Text.Contains("已关闭"), "empty recipient");
                await SetAddress("reader@example.org", "云端日报已启用");
                Require(w.MailHint.Text.Contains("电脑关机"), "independent delivery");
                await SetAddress("changed@example.org", "尚未启用");
                await SetAddress("", "已关闭");
                await SetAddress("reader@example.org", "云端日报已启用");
                await Snapshot("settings");
                Press(w.Gear);
                await Until(() => toasts.Count >= 2, "feed");
                Require(toasts.Count == 2 && toasts.All(x => !x.ToString().Contains("测试") &&
                    !x.ToString().Contains("样例") && !x.ToString().Contains("预览")), "real labels");
                Require(toasts.Any(x=>x.Descendants("image").Any()) && toasts.Any(x=>!x.Descendants("image").Any()), "image fallback");
                Require(w.Cards.Children.Count == 2 && w.Cards.Children.OfType<AlertCard>().Any(c => c.Picture.Source != null), "photo");
                await Snapshot("feed");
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
                var entries = Directory.GetFiles(Path.Combine(root, "events")).SelectMany(File.ReadAllLines).ToList();
                Require(entries.Count(s => !s.EndsWith(" -")) == 2 && entries.Any(s => s.EndsWith(" -")), "journal");
                Console.WriteLine("Owner, cloud mail changes, card images, toast XML, labels and journal passed.");
                app.Shutdown(0);
            }
            catch (Exception ex) { Console.WriteLine(ex); app.Shutdown(1); }
        };
        return app.Run(w);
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
            if (uri.AbsoluteUri == $"https://api.github.com/repos/{repo}/releases/latest")
                reply.Content = new StringContent(JsonSerializer.Serialize(new {
                    tag_name = "v" + version, draft = false, prerelease = false,
                    assets = new[] { new { name, size = Data.Length, browser_download_url = url,
                        digest = "sha256:" + Convert.ToHexString(SHA256.HashData(Data)) } }
                }));
            else if (uri.AbsoluteUri == $"https://api.github.com/repos/{repo}")
                reply.Content = new StringContent(JsonSerializer.Serialize(new { full_name = repo, owner = new { id = 244262344 } }));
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
