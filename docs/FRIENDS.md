# 安装和更新煤炉好价

从 [GitHub 正式版](https://github.com/hoshitsuki0510/MercariWatch/releases/latest) 下载名称以 `-x64.msi` 结尾的安装包，双击安装即可。朋友之间可以直接转发同一份 MSI。使用旧便携版时，先在托盘菜单中退出，再安装新版。

## 使用

- 当前用户的安装目录为 `%LOCALAPPDATA%\Programs\MercariWatch`。开始菜单和桌面都可启动。通过 Windows 的「已安装的应用」卸载，个人设置保留在 `%LOCALAPPDATA%\MercariWatch`。
- 新电脑无需邀请码、邮箱或设备绑定。在线时接收新商品和降价，断线后自动重连。设置中的「预览通知」仅发给当前设备。日报设置仅在已经配置机主连接的电脑上显示。
- 应用启动时和之后每 6 小时自动检查正式发布，也可以点击「设置 → 检查更新」。点击顶部「去更新」后会显示进度，下载成功后自动校验、退出旧版并启动 Windows Installer。失败时原版继续运行。
- 公共推送通道 `/public/live` 只提供实时商品、心跳和预览。任何知道公开地址的人都可使用，连接总数上限为 64。每条连接最多缓存 32 条，每 5 秒最多请求一次预览。机主设置、日报、旧版私有推送仍要求授权。

## 构建和发布

需要 Windows x64、.NET 10 SDK 和 PowerShell。测试环境另需 Python 3.13 及 requirements.txt。首次打包自动下载并核验 WiX。自建服务时替换示例域名，并在 `client/Releases.cs` 中将更新仓库与账号数字 ID 改为自己的公开仓库及所有者 ID。

```powershell
. .\dev.ps1
.\installer\Package.ps1 -PublicOrigin https://watch.example.org
.\installer\Test-Msi.ps1
```

1. 增加 `client/MercariWatch.csproj` 中的三段版本号，运行测试并打包。公共配置仅含 HTTPS 来源。机主资料始终放在安装目录和 Git 之外。
2. 将通过测试的源码提交到公开仓库。创建指向该提交的 GitHub Release，标签使用 `vX.Y.Z`，上传 `dist\vX.Y.Z\MercariWatch-X.Y.Z-x64.msi`。确认校验值与本机构建一致后设为最新正式版。
3. 客户端只接受版本更高、名称及地址匹配且 GitHub 提供 SHA-256 摘要的 MSI。先下载到临时文件，核对大小和摘要后才交给 Windows Installer。核对 GitHub 账号 ID 和下载来源可避免跟随仓库改名跳转。文件摘要用于检测传输损坏，发布者仍需妥善保护 GitHub 账号。
