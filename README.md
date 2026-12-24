# 煤炉好价 · MercariWatch

**项目已暂停，公共推送和邮件日报已停用。** `main` 保存了最后的开发进度。历史 MSI 使用旧版规则，不能代替当前源码。

服务端轮询日本 Mercari 的在售商品，Windows 客户端通过 WebSocket 接收上新和降价。当前关注 maimai DX PASS 的 Salt、Acid、Lis。

| 从哪里开始 | 主要职责 |
| --- | --- |
| [watch.toml](watch.toml) · [rules.py](rules.py) | 配置关键词和角色，按标题、描述筛选。增加新角色时同步补充别名和测试。 |
| [source.py](source.py) · [monitor.py](monitor.py) | 查询商品、详情与汇率，调度复查和北京时间 09:00 的日报。 |
| [store.py](store.py) · [server.py](server.py) | SQLite 保存价格和事件，按商品 ID 去重，区分公共推送与机主接口。 |
| [client](client) · [tests](tests) | WPF 窗口、托盘、自启、通知和桌面回归。 |
| [deploy](deploy) · [installer](installer) | 云端部署、邮件配置、Windows 安装与升级。 |

**筛选规则**　默认每 30 秒按上架时间取各关键词的第一页，首次存量静默。文字明确包含目标卡就推送，只显示总价。上新后继续追踪 14 天，日元标价比上次降低就再次提醒。角色不明确的套装只进日报。离线不补推，日报按商品去重并复查在售状态。

**接续开发**　准备 Windows x64、Git、Python 3.13、.NET 10 SDK 和 PowerShell 7。在仓库根目录运行以下命令。桌面回归使用本地模拟服务，无需云账号或真实邮箱。

```powershell
py -3.13 -m venv .venv
. .\dev.ps1
python -m pip install -r requirements.txt
python -m unittest -q
dotnet build .\tests\DesktopSmoke -c Release -warnaserror
python tests/desktop_smoke.py
```

先看[待发布改动](docs/UNRELEASED.md)。图片识别和每位用户单独配置检索范围均未实现。下一次发版需高于试用版 1.3.1。旧版 1.3.0 依赖单价和张数，先升级客户端再切换服务端。详见[安装与发布](docs/FRIENDS.md)。

**恢复服务**

- 新建 Azure 环境可运行 `python deploy/build.py` 生成 `dist/azure.json`。模板会创建持续运行的虚拟机，限制 SSH 来源，使用自己的公钥。已有实例先备份配置和 SQLite，用对应的升级流程，避免重复套用初始化模板。
- 服务端读取 `WATCH_USERS` 和 `WATCH_DATA`，默认监听 `127.0.0.1:8787`，通过 Caddy 提供 HTTPS/WSS。普通构建需在程序旁提供含 `address` 的 `channel.json`，打包时通过 `-PublicOrigin` 指定自己的公开地址。公共通道允许匿名连接，机主接口需要独立授权。
- 源码不含运行数据和凭据。恢复旧主机时，先从 Azure 管理账户重设 SSH 访问，备份后更新代码并手动启用 `mercari-watch` 和 `caddy`。发信需要重新配置[云端日报](docs/CLOUD-DIGEST.md)。密钥、邮箱授权和数据库留在仓库外。
