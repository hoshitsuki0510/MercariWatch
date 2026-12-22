using System.Net;
using System.Net.Http.Headers;
using System.Net.Http.Json;
using System.Net.WebSockets;
using System.Security.Cryptography;
using System.Text.Json;
using System.Text.RegularExpressions;

record Connection(string Address, string Key);
record Preferences(string Email, bool Mail, bool DigestEvents = false);
record Alert(string? Id, string Title, string Unit, string Total, int Count,
             string Kind, string Image, long LastUpdate = 0, bool Retrying = false);

sealed class Subscription(string folder, string package)
{
    record Channel(string Address);
    static readonly JsonSerializerOptions Json = new(JsonSerializerDefaults.Web);
    readonly string profile = Path.Combine(folder, "connection.dat");
    readonly string channel = Path.Combine(package, "channel.json");
    HttpClient? api;
    ClientWebSocket? socket;
    public event Action<Preferences>? Configured;
    public event Action<Alert>? Received;
    public event Action<string>? Problem;

    static bool Valid(string? token) =>
        token is not null && Regex.IsMatch(token, @"\A[a-zA-Z0-9_-]{32,256}\z");

    static Uri Origin(string value)
    {
        if (!Uri.TryCreate(value, UriKind.Absolute, out var root) || root.UserInfo.Length != 0 ||
            (root.Scheme != "https" && !(root.Scheme == "http" && root.IsLoopback)))
            throw new InvalidDataException();
        return root;
    }

    static HttpClient Client(Uri root) => new(new HttpClientHandler { AllowAutoRedirect = false })
        { BaseAddress = root, Timeout = TimeSpan.FromSeconds(12), MaxResponseContentBufferSize = 65536 };

    static T Read<T>(string path) => JsonSerializer.Deserialize<T>(
        ProtectedData.Unprotect(File.ReadAllBytes(path), null, DataProtectionScope.CurrentUser), Json)
        ?? throw new InvalidDataException();

    Connection? Owner()
    {
        if (!File.Exists(profile)) return null;
        try
        {
            var info = Read<Connection>(profile);
            if (Valid(info.Key)) return info;
        }
        catch (Exception e) when (e is CryptographicException or InvalidDataException or JsonException) { }
        return null;
    }

    Uri PublicOrigin()
    {
        var info = JsonSerializer.Deserialize<Channel>(File.ReadAllBytes(channel), Json);
        return Origin(info?.Address ?? throw new InvalidDataException());
    }

    public async Task<Preferences?> SaveEmail(string email, CancellationToken ct)
    {
        if (api is null) return null;
        using var response = await api.PutAsJsonAsync("/settings", new { email }, ct);
        if (!response.IsSuccessStatusCode) return null;
        var prefs = await response.Content.ReadFromJsonAsync<Preferences>(ct);
        return prefs?.Email == email ? prefs : null;
    }

    public async Task<bool> Preview(CancellationToken ct)
    {
        if (socket?.State != WebSocketState.Open) return false;
        await socket.SendAsync("test"u8.ToArray().AsMemory(), WebSocketMessageType.Text, true, ct);
        return true;
    }

    static string FailureReason(Exception error, bool connected) => error switch
    {
        OperationCanceledException or TimeoutException when connected => "长时间未收到推送服务响应",
        OperationCanceledException or TimeoutException => "连接推送服务超时",
        HttpRequestException { StatusCode: { } status } => $"读取设置失败（HTTP {(int)status}）",
        HttpRequestException { HttpRequestError: HttpRequestError.NameResolutionError } => "无法解析推送服务地址",
        HttpRequestException { HttpRequestError: HttpRequestError.SecureConnectionError } => "无法建立安全连接",
        JsonException when connected => "收到的推送数据格式异常",
        JsonException => "无法读取推送设置",
        WebSocketException or IOException when connected => "实时推送连接已中断",
        WebSocketException or HttpRequestException => "暂时无法连接推送服务",
        _ => "暂时无法接收提醒"
    };

    public async Task Run(CancellationToken ct)
    {
        int wait = 2;
        while (!ct.IsCancellationRequested)
        {
            try
            {
                var account = Owner();
                using var client = account == null ? null : Client(Origin(account.Address));
                Preferences? owner = null;
                if (client != null && account != null)
                {
                    client.DefaultRequestHeaders.Authorization = new AuthenticationHeaderValue("Bearer", account.Key);
                    using var response = await client.GetAsync("/settings", ct);
                    if (response.StatusCode != HttpStatusCode.Unauthorized)
                    {
                        response.EnsureSuccessStatusCode();
                        var prefs = await response.Content.ReadFromJsonAsync<Preferences>(ct);
                        if (prefs?.DigestEvents == true) owner = prefs;
                    }
                }
                var root = owner == null ? PublicOrigin() : client!.BaseAddress!;
                using var ws = new ClientWebSocket();
                if (owner != null) ws.Options.SetRequestHeader("Authorization", "Bearer " + account!.Key);
                var path = owner == null ? "/public/live" : "/live";
                var uri = new UriBuilder(new Uri(root, path)) { Scheme = root.Scheme == "https" ? "wss" : "ws" };
                using (var timeout = CancellationTokenSource.CreateLinkedTokenSource(ct))
                {
                    timeout.CancelAfter(TimeSpan.FromSeconds(15));
                    await ws.ConnectAsync(uri.Uri, timeout.Token);
                }
                ct.ThrowIfCancellationRequested();
                api = owner == null ? null : client;
                socket = ws;
                Configured?.Invoke(owner ?? new Preferences("", false));
                Problem?.Invoke("");
                wait = 2;
                var buffer = new byte[65536];
                while (true)
                {
                    using var deadline = CancellationTokenSource.CreateLinkedTokenSource(ct);
                    deadline.CancelAfter(TimeSpan.FromSeconds(70));
                    int length = 0;
                    ValueWebSocketReceiveResult part;
                    do
                    {
                        if (length == buffer.Length) throw new IOException();
                        try { part = await ws.ReceiveAsync(buffer.AsMemory(length), deadline.Token); }
                        catch (Exception) when (deadline.IsCancellationRequested && !ct.IsCancellationRequested)
                        {
                            throw new TimeoutException();
                        }
                        if (part.MessageType != WebSocketMessageType.Text) throw new IOException();
                        length += part.Count;
                    } while (!part.EndOfMessage);
                    ct.ThrowIfCancellationRequested();
                    var alert = JsonSerializer.Deserialize<Alert>(buffer.AsSpan(0, length), Json);
                    if (alert != null) Received?.Invoke(alert);
                }
            }
            catch (Exception) when (ct.IsCancellationRequested) { return; }
            catch (FileNotFoundException)
            {
                Problem?.Invoke("缺少推送配置，请用安装包修复应用。");
                return;
            }
            catch (Exception e) when (e is InvalidDataException or CryptographicException or UnauthorizedAccessException)
            {
                Problem?.Invoke("无法读取推送配置，请尝试修复安装。");
                return;
            }
            catch (Exception error)
            {
                Problem?.Invoke($"{FailureReason(error, socket != null)}，{wait} 秒后自动重试。");
            }
            finally { socket = null; api = null; }
            try { await Task.Delay(wait * 1000, ct); }
            catch (OperationCanceledException) { return; }
            wait = Math.Min(wait * 2, 60);
        }
    }
}
