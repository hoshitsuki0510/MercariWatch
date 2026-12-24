using System.Diagnostics;
using System.Windows;
using System.Windows.Media;
using System.Windows.Media.Animation;
using System.Windows.Media.Imaging;
using System.Xml.Linq;
using System.Text.RegularExpressions;
using Microsoft.Toolkit.Uwp.Notifications;
using Windows.UI.Notifications;
using Forms = System.Windows.Forms;
using Button = System.Windows.Controls.Button;

internal static class Program
{
    [STAThread]
    static void Main(string[] args)
    {
        var startup = new StartupRegistration(Environment.ProcessPath ?? Path.Combine(AppContext.BaseDirectory, "MercariWatch.exe"));
        if (args is ["--remove-startup"])
        {
            startup.Set(false);
            return;
        }
        bool background = args is [StartupRegistration.TrayArgument];
        using var single = new Mutex(true, @"Local\MercariWatch.Desktop", out var first);
        if (!first)
        {
            if (!background && EventWaitHandle.TryOpenExisting(@"Local\MercariWatch.Show", out var signal))
                using (signal) signal.Set();
            return;
        }
        using var wake = new EventWaitHandle(false, EventResetMode.AutoReset, @"Local\MercariWatch.Show");
        Forms.Application.SetHighDpiMode(Forms.HighDpiMode.PerMonitorV2);
        var app = new Application();
        var folder = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "MercariWatch");
        Directory.CreateDirectory(folder);
        var window = new WatchWindow(folder, AppContext.BaseDirectory, startup);
        var registration = ThreadPool.RegisterWaitForSingleObject(wake,
            (_, _) => app.Dispatcher.InvokeAsync(window.Restore), null, Timeout.Infinite, false);
        app.Startup += (_, _) => window.Start(background);
        app.Run();
        registration.Unregister(null);
    }

    public static void Open(string address)
    {
        try { Process.Start(new ProcessStartInfo(address) { UseShellExecute = true }); }
        catch (System.ComponentModel.Win32Exception) { MessageBox.Show("无法打开，请检查 Windows 默认应用设置。", "煤炉好价"); }
    }

    public static void Enter(FrameworkElement element, double offset = 0)
    {
        if (!SystemParameters.ClientAreaAnimation) return;
        var ease = new CubicEase { EasingMode = EasingMode.EaseOut };
        var duration = TimeSpan.FromMilliseconds(230);
        element.BeginAnimation(UIElement.OpacityProperty, new DoubleAnimation(0, 1, duration) { EasingFunction = ease });
        if (offset == 0) return;
        var move = new TranslateTransform();
        element.RenderTransform = move;
        move.BeginAnimation(TranslateTransform.YProperty, new DoubleAnimation(offset, 0, duration) { EasingFunction = ease });
    }
}

internal partial class AlertCard : System.Windows.Controls.Grid
{
    public AlertCard(Alert item, string url, Action<AlertCard> dismiss)
    {
        InitializeComponent();
        Kind.Text = item.Kind;
        Product.Text = item.Title;
        Stamp.Text = DateTime.Now.ToString("HH:mm");
        Price.Text = $"¥{item.Total}";
        OpenProduct.ToolTip = item.Title + "\n打开商品详情";
        System.Windows.Automation.AutomationProperties.SetName(OpenProduct, $"{item.Kind} {item.Title} {Price.Text}");
        OpenProduct.Click += (_, _) => Program.Open(url);
        Dismiss.Click += (_, _) => dismiss(this);
        MouseEnter += (_, _) => HighlightCard(1);
        MouseLeave += (_, _) => HighlightCard(0);
    }

    void HighlightCard(double opacity)
    {
        var duration = SystemParameters.ClientAreaAnimation ? TimeSpan.FromMilliseconds(120) : TimeSpan.Zero;
        Highlight.BeginAnimation(OpacityProperty, new DoubleAnimation(opacity, duration));
    }

    public void Photo(string path)
    {
        using var stream = File.OpenRead(path);
        var image = new BitmapImage();
        image.BeginInit();
        image.CacheOption = BitmapCacheOption.OnLoad;
        image.DecodePixelWidth = 240;
        image.StreamSource = stream;
        image.EndInit();
        image.Freeze();
        Picture.Source = image;
        Fallback.Visibility = Visibility.Collapsed;
        Program.Enter(Picture);
    }
}

internal partial class WatchWindow : Window
{
    readonly CancellationTokenSource lifetime = new();
    readonly ThumbnailCache cache;
    readonly DigestJournal journal;
    readonly Subscription service;
    readonly StartupRegistration startup;
    readonly string themePath;
    readonly Forms.NotifyIcon tray;
    readonly System.Windows.Threading.DispatcherTimer cleanup = new() { Interval = TimeSpan.FromHours(6) };
    string mode = "Auto";
    string? saved;
    bool closing, saving, available, cloudMail, loadingStartup;
    TaskCompletionSource<Alert>? pending;

    readonly Action<XElement>? captureToast;

    public WatchWindow(string folder, string package, StartupRegistration startup, Action<XElement>? captureToast = null,
                       Releases? releases = null, Action<string>? install = null)
    {
        this.startup = startup;
        this.captureToast = captureToast;
        InitializeComponent();
        dismissFile = Path.Combine(folder, "dismissed-version.txt");
        updates = releases ?? new Releases();
        launchInstaller = install ?? Releases.Install;
        VersionText.Text = "当前版本 " + Releases.Current;
        Height = Math.Min(Height, SystemParameters.WorkArea.Height - 24);
        themePath = Path.Combine(folder, "appearance.txt");
        try { if (File.Exists(themePath)) mode = File.ReadAllText(themePath); }
        catch (Exception e) when (e is IOException or UnauthorizedAccessException) { }
        ApplyTheme();
        Microsoft.Win32.SystemEvents.UserPreferenceChanged += SystemChanged;
        cache = new(folder);
        journal = new(folder);
        service = new(folder, package);
        service.Configured += Configure;
        service.Received += Receive;
        service.Problem += message =>
        {
            Problem.Text = message;
            Problem.Visibility = message.Length > 0 ? Visibility.Visible : Visibility.Collapsed;
            available = message.Length == 0;
            RefreshSave();
        };

        using var resource = Application.GetResourceStream(new Uri("/MercariWatch;component/Watch.ico", UriKind.Relative)).Stream;
        var icons = new IconBitmapDecoder(resource, BitmapCreateOptions.PreservePixelFormat, BitmapCacheOption.OnLoad);
        Mark.Source = icons.Frames.MaxBy(frame => frame.PixelWidth);
        resource.Position = 0;
        tray = new Forms.NotifyIcon
        {
            Icon = new System.Drawing.Icon(resource, Forms.SystemInformation.SmallIconSize),
            Text = "煤炉好价", ContextMenuStrip = new Forms.ContextMenuStrip(), Visible = true
        };
        tray.ContextMenuStrip.Items.Add("打开煤炉好价", null, (_, _) => Restore());
        tray.ContextMenuStrip.Items.Add("设置", null, (_, _) => { Restore(); Page(true); });
        tray.ContextMenuStrip.Items.Add(new Forms.ToolStripSeparator());
        tray.ContextMenuStrip.Items.Add("退出", null, (_, _) => { closing = true; Close(); });
        tray.MouseClick += (_, e) => { if (e.Button == Forms.MouseButtons.Left) Restore(); };
        cleanup.Tick += (_, _) => _ = Task.Run(cache.Trim);
        cleanup.Start();
        PreviewKeyDown += (_, e) =>
        {
            if (e.Key == System.Windows.Input.Key.Escape && Settings.IsVisible) Page(false);
        };
        StateChanged += (_, _) => Layout.Margin = WindowState == WindowState.Maximized ? new Thickness(8) : default;
        Closing += (_, e) => { if (!closing) { e.Cancel = true; Hide(); } };
        Closed += (_, _) =>
        {
            Microsoft.Win32.SystemEvents.UserPreferenceChanged -= SystemChanged;
            cleanup.Stop();
            releaseTimer.Stop();
            lifetime.Cancel();
            tray.Visible = false;
            tray.ContextMenuStrip.Dispose();
            tray.Icon.Dispose();
            tray.Dispose();
        };
    }

    // Start on the WPF dispatcher even when Windows signs in directly to the tray.
    public void Start(bool background)
    {
        _ = Task.Run(cache.Trim);
        _ = service.Run(lifetime.Token);
        StartReleaseChecks();
        if (!background)
        {
            Show();
            Program.Enter(Empty, 8);
        }
    }

    public void Restore()
    {
        if (closing) return;
        Show();
        if (WindowState == WindowState.Minimized) WindowState = WindowState.Normal;
        Activate();
    }

    void Minimize(object sender, RoutedEventArgs e) => WindowState = WindowState.Minimized;
    void Tuck(object sender, RoutedEventArgs e) => Hide();
    void SystemSettings(object sender, RoutedEventArgs e) => Program.Open("ms-settings:notifications");
    void SwitchPage(object sender, RoutedEventArgs e) => Page(Settings.Visibility != Visibility.Visible);

    void Page(bool settings)
    {
        if (settings) RefreshStartup();
        Settings.Visibility = settings ? Visibility.Visible : Visibility.Collapsed;
        Feed.Visibility = settings ? Visibility.Collapsed : Visibility.Visible;
        Gear.Content = settings ? "\uE72B" : "\uE713";
        Gear.ToolTip = settings ? "返回提醒" : "设置";
        Program.Enter(settings ? Settings : Feed, 9);
    }

    void ToggleStartup(object sender, RoutedEventArgs e)
    {
        if (loadingStartup) return;
        bool changed = startup.Set(AutoStart.IsChecked == true);
        RefreshStartup();
        if (!changed) StartupHint.Text = "无法更改开机自启，请检查 Windows 权限后重试。";
    }

    void RefreshStartup()
    {
        var enabled = startup.Enabled;
        loadingStartup = true;
        AutoStart.IsChecked = enabled == true;
        loadingStartup = false;
        AutoStart.IsEnabled = enabled.HasValue;
        StartupHint.Text = enabled.HasValue ? "登录 Windows 后在托盘中接收提醒。" : "无法读取开机自启设置。";
    }

    void SystemChanged(object sender, Microsoft.Win32.UserPreferenceChangedEventArgs e) =>
        Dispatcher.InvokeAsync(() => { if (mode == "Auto") ApplyTheme(); });

    void Theme(object sender, RoutedEventArgs e)
    {
        mode = ((Button)sender).Name;
        ApplyTheme();
        try { File.WriteAllText(themePath, mode); }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException) { PreviewHint.Text = "外观仅在本次生效"; }
    }

    void ApplyTheme()
    {
        if (mode is not ("Dark" or "Light")) mode = "Auto";
        var dark = mode == "Dark" || mode == "Auto" &&
            Microsoft.Win32.Registry.GetValue(@"HKEY_CURRENT_USER\Software\Microsoft\Windows\CurrentVersion\Themes\Personalize",
                "AppsUseLightTheme", 1) is 0;
        void ColorFor(string name, string light, string night) =>
            Resources[name] = new SolidColorBrush((Color)ColorConverter.ConvertFromString(dark ? night : light));
        ColorFor("Page", "#F7F7F9", "#17181C");
        ColorFor("Card", "#FFFFFF", "#23252B");
        ColorFor("CardOutline", "#F4927D", "#D77B6B");
        ColorFor("CardTint", "#0CFA6647", "#17FF967C");
        ColorFor("Soft", "#F0F1F5", "#31343D");
        ColorFor("Edge", "#E5E6EB", "#393B43");
        ColorFor("Sub", "#626773", "#B3B6C2");
        ColorFor("Ink", "#21232B", "#F5F5F8");
        ColorFor("Wash", "#FFE8E2", "#502F2F");
        ColorFor("Accent", "#D33A28", "#FF8D7A");
        ColorFor("Hover", "#0C242632", "#13FFFFFF");
        foreach (var b in new[] { Auto, Dark, Light })
        {
            b.SetResourceReference(BackgroundProperty, b.Name == mode ? "Wash" : "Soft");
            b.SetResourceReference(ForegroundProperty, b.Name == mode ? "Accent" : "Sub");
        }
    }

    void Configure(Preferences prefs)
    {
        MailPanel.Visibility = prefs.DigestEvents ? Visibility.Visible : Visibility.Collapsed;
        if (saving || !prefs.DigestEvents) return;
        bool editing = saved != null && Email.Text.Trim() != saved;
        ApplyAddress(prefs, editing);
    }

    void ApplyAddress(Preferences prefs, bool editing = false)
    {
        saved = prefs.Email ?? "";
        cloudMail = prefs.Mail;
        if (!editing) Email.Text = saved;
        Email.IsEnabled = true;
        RefreshAddress();
    }

    void RefreshSave() => Save.IsEnabled = available && !saving && saved != null && Email.Text.Trim() != saved;

    void EmailChanged(object sender, RoutedEventArgs e)
    {
        if (IsLoaded) RefreshAddress();
    }

    void RefreshAddress()
    {
        RefreshSave();
        var address = Email.Text.Trim();
        if (address != saved)
            MailHint.Text = address.Length == 0 ? "保存后将关闭日报。" :
                cloudMail ? "更换邮箱后，需重新确认收件地址。" : "保存后可查看日报是否启用。";
        else
            MailHint.Text = address.Length == 0 ? "日报已关闭。填写邮箱并保存可设置收件地址。" :
                cloudMail ? string.Empty : "邮箱已保存，云端日报尚未启用。";
    }

    async void SaveAddress(object sender, RoutedEventArgs e)
    {
        var value = Email.Text.Trim();
        if (value.Length != 0 && !Regex.IsMatch(value, @"\A[a-zA-Z0-9_.+-]+@[a-zA-Z0-9_-]+(?:\.[a-zA-Z0-9_-]+)+\z"))
        {
            MailHint.Text = "请检查邮箱地址。";
            return;
        }
        saving = true;
        Email.IsEnabled = false;
        MailHint.Text = "正在保存…";
        RefreshSave();
        try
        {
            if (await service.SaveEmail(value, lifetime.Token) is { } prefs)
                ApplyAddress(prefs);
            else MailHint.Text = "保存失败，请检查邮箱后重试。";
        }
        catch (Exception) { MailHint.Text = "暂时无法保存，请稍后重试。"; }
        finally { saving = false; Email.IsEnabled = true; RefreshSave(); }
    }

    async void ShowPreview(object sender, RoutedEventArgs e)
    {
        Preview.IsEnabled = false;
        PreviewHint.Text = "正在准备通知…";
        try
        {
            using var wait = CancellationTokenSource.CreateLinkedTokenSource(lifetime.Token);
            wait.CancelAfter(TimeSpan.FromSeconds(12));
            pending = new(TaskCreationOptions.RunContinuationsAsynchronously);
            var online = await service.Preview(wait.Token);
            var item = online ? await pending.Task.WaitAsync(wait.Token) :
                new Alert("m56978893075", "maimai DX GOLD PASS ソルト", "53.96",
                    "预览", "https://static.mercdn.net/thumb/item/jpeg/m56978893075_1.jpg?1795072763");
            await Display(item with { Kind = online ? "预览" : "本地预览", Title = item.Title.Replace("历史样例 · ", "") });
        }
        catch (Exception) { PreviewHint.Text = "预览未送达，请稍后再试。"; }
        finally { pending = null; Preview.IsEnabled = true; }
    }

    void Receive(Alert item)
    {
        if (item.Id == null)
        {
            if (!item.Retrying && item.LastUpdate > DateTimeOffset.UtcNow.ToUnixTimeSeconds() - 120) journal.Record();
            return;
        }
        if (item.Kind is "联机测试" or "预览") { pending?.TrySetResult(item); return; }
        if (item.Kind is "上新" or "降价") _ = Display(item);
    }

    async Task ClearPreview(AlertCard card)
    {
        try { await Task.Delay(TimeSpan.FromMinutes(2), lifetime.Token); }
        catch (OperationCanceledException) { return; }
        DismissCard(card);
    }

    void DismissCard(AlertCard card)
    {
        Cards.Children.Remove(card);
        if (Cards.Children.Count == 0) Empty.Visibility = Visibility.Visible;
    }

    async Task Display(Alert item)
    {
        if (item.Id is null || !Regex.IsMatch(item.Id, @"\Am[0-9]{8,14}\z") || string.IsNullOrWhiteSpace(item.Title)) return;
        var preview = item.Kind is "预览" or "本地预览";
        if (!preview) journal.Record(item.Id);
        var url = "https://jp.mercari.com/item/" + item.Id;
        var card = new AlertCard(item, url, DismissCard);
        Empty.Visibility = Visibility.Collapsed;
        Cards.Children.Insert(0, card);
        if (preview) _ = ClearPreview(card);
        if (Cards.Children.Count > 100) Cards.Children.RemoveAt(100);
        Scroll.ScrollToTop();
        Program.Enter(card, -12);
        var path = await cache.GetAsync(item.Id, item.Image, lifetime.Token);
        if (lifetime.IsCancellationRequested || card.Parent != Cards) return;
        if (path != null)
        {
            try { card.Photo(path); }
            catch (Exception) { path = null; }
        }
        try
        {
            var title = $"{item.Kind} · {card.Price.Text}";
            var content = new XElement("binding", new XAttribute("template", "ToastGeneric"),
                new XElement("text", title), new XElement("text", item.Title));
            if (path != null)
                content.Add(new XElement("image", new XAttribute("placement", "appLogoOverride"),
                    new XAttribute("src", new Uri(path).AbsoluteUri)));
            var toast = new XElement("toast", new XAttribute("activationType", "protocol"),
                new XAttribute("launch", url), new XElement("visual", content));
            if (captureToast != null) { captureToast(toast); return; }
            var xml = new Windows.Data.Xml.Dom.XmlDocument();
            xml.LoadXml(toast.ToString());
            var notifier = ToastNotificationManagerCompat.CreateToastNotifier();
            if (notifier.Setting != NotificationSetting.Enabled)
            {
                PreviewHint.Text = "请在 Windows 通知设置中允许「煤炉好价」。";
                return;
            }
            var duration = preview ? TimeSpan.FromMinutes(2) : TimeSpan.FromDays(7);
            notifier.Show(new ToastNotification(xml) { ExpirationTime = DateTimeOffset.Now.Add(duration) });
            if (preview)
            {
                var shortcut = OperatingSystem.IsWindowsVersionAtLeast(10, 0, 22000) ? "Win + N" : "Win + A";
                PreviewHint.Text = $"已发送{item.Kind}，按 {shortcut} 查看通知中心。";
            }
        }
        catch (Exception) { PreviewHint.Text = "系统通知不可用，仍可在应用内查看商品。"; }
    }
}
