# 安装和更新煤炉好价

> 项目暂停期间公共推送不可用。历史安装包不包含最新开发改动。自建服务请按下方说明配置自己的公开地址并重新打包。

从 [GitHub 正式版](https://github.com/hoshitsuki0510/MercariWatch/releases/latest) 下载名称以 `-x64.msi` 结尾的安装包，双击安装即可。朋友之间可以直接转发同一份 MSI。使用旧便携版时，先在托盘菜单中退出，再安装新版。

## 使用

- 当前用户的安装目录为 `%LOCALAPPDATA%\Programs\MercariWatch`。开始菜单和桌面都可启动。通过 Windows 的「已安装的应用」卸载，个人设置保留在 `%LOCALAPPDATA%\MercariWatch`。
- 新电脑无需邀请码、邮箱或设备绑定。在线时接收新商品和降价，断线后自动重连。「开机自启」默认关闭，开启后登录 Windows 时在托盘运行。设置中的「预览通知」仅发给当前设备。日报设置仅在已经配置机主连接的电脑上显示。
- 初次启动时检查 GitHub 正式版。窗口显示期间每 6 小时检查一次，从托盘恢复或回到前台时补做已到期的检查。网络失败或 Windows 安装包尚未就绪时，15 分钟后再试。检查更新不会暂停商品推送。
- 有新版时可点「更新说明」查看对应的 GitHub Release，点「稍后」可跳过同一版本的自动提示。「设置 → 检查更新」可以立即重新显示。
- 点「去更新」后可查看下载进度。校验成功后退出旧版，调用 Windows Installer 覆盖升级并重新打开。下载或校验失败时仍可使用当前版本并重试。便携版用户首次使用此功能需要先安装 MSI。
- 安装包目前没有发行者代码签名，可将 `Get-FileHash` 的 SHA-256 与版本页的 `SHA256SUMS.txt` 对照。
- 公共推送通道 `/public/live` 只提供实时商品、心跳和预览。任何知道公开地址的人都可使用，连接总数上限为 64。每条连接最多缓存 32 条，每 5 秒最多请求一次预览。机主设置、日报、旧版私有推送仍要求授权。

## 何时打包

遵循[项目要求](../AGENTS.md)。日常提交只更新[待发布改动](UNRELEASED.md)中受影响的内容，验证使用普通构建和桌面回归。机主明确要求汇总新版本后，才执行以下步骤。工作流只接受手动触发。

## 汇总和发布

需要 Windows x64、.NET 10 SDK 和 PowerShell。测试环境另需 Python 3.13 及 requirements.txt。首次打包自动下载并核验 WiX。先核对已经发布和分发过的版本。客户端只提示更高版本，已分发的试用版也应能直接升级。自建服务时替换示例域名，并在 `client/Releases.cs` 中将更新仓库与账号数字 ID 改为自己的公开仓库及所有者 ID。

将本次确认的条目整理到 `docs/releases/vX.Y.Z.md`，修改一次 `client/MercariWatch.csproj` 中的三段版本号。完成回归后，选择在 GitHub 工作流或本机打包。以下命令供本机使用。

```powershell
. .\dev.ps1
.\installer\Package.ps1 -PublicOrigin https://watch.example.org
.\installer\Test-Msi.ps1
```

在公开仓库中，打开 [Windows MSI](https://github.com/hoshitsuki0510/MercariWatch/actions/workflows/windows-msi.yml)，选择 Run workflow 和 main 分支。提供公开 HTTPS 推送地址或预先设置仓库变量 `WATCH_PUBLIC_ORIGIN`。这里会进入公开安装包，只填域名，禁止粘贴密钥。默认仅构建并测试。勾选发布后，工作流会为当前版本上传 MSI 和校验文件，核验通过后设为最新正式版。已有草稿时先核对草稿内容，发布脚本会保留原说明。

也可以在本机发布。

1. 使用本次测试通过的安装包。公共配置仅含 HTTPS 来源。机主资料始终放在安装目录和 Git 之外。
2. 将通过测试的源码同步到公开仓库 main，可先为 `vX.Y.Z` 写好正式版草稿。使用已登录的 GitHub CLI 运行 `.\installer\Publish-Release.ps1 -PublicSha $reviewedMain`，其中 `$reviewedMain` 是已审核的公开 main 提交的 40 位 SHA。添加 `-Publish` 后上传 MSI 和校验文件，核对 GitHub 附件摘要，再发布正式版。脚本不会覆盖已发布的版本。
3. 核对正式版标签、下载附件及应用内更新。确认发布成功后清理本次已发布条目，保留其余待发布改动。

客户端只接受版本更高、名称及地址匹配且 GitHub 提供 SHA-256 摘要的 MSI。先下载到临时文件，核对大小和摘要后才交给 Windows Installer。核对 GitHub 账号 ID 和下载来源可避免跟随仓库改名跳转。文件摘要用于检测传输损坏，发布者仍需妥善保护 GitHub 账号。
