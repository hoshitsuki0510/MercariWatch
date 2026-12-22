# 煤炉好价监控

服务端集中查询 Mercari，按预算和价格变化筛选。Windows 客户端在线时接收新提醒，重新连接后只接收后续消息。

## Windows 桌面版 1.3.0

从 [GitHub Releases](https://github.com/hoshitsuki0510/MercariWatch/releases/latest) 下载 `MercariWatch-1.3.0-x64.msi` 并双击安装。面向 Windows 10 1809 及以上与 Windows 11 x64。应用安装在当前用户目录，自带运行环境，安装完成后会自动打开。首次使用免登录，直接接收此后上新和降价。

- 发现新版后可查看「更新说明」，或点「稍后」跳过该版本。点「去更新」从 GitHub 下载 MSI，校验成功后自动安装并重新打开。可在设置页手动检查更新。详见[安装与发布](docs/FRIENDS.md)。

- 点击商品卡片或系统通知打开商品。卡片显示单张人民币价格、套装数量和总价。列表只保留本次运行的最近 100 条提醒。预览约两分钟后清除，不计入日报。
- 点击右上角齿轮进入设置，管理系统通知和浅深色外观。按 Esc 返回。原机主自动沿用本机加密配置，可额外设置日报邮箱。原有邮箱只在主动修改保存时更新。清空并保存可关闭日报。
- 点击关闭按钮收起到托盘。单击价签图标或重新运行 EXE 可恢复，右键菜单可完全退出。开启请勿打扰时可用 Win + N（Windows 11）或 Win + A（Windows 10）查看通知中心。
- 客户端在当前用户目录缓存最近使用的缩略图，上限 100 张且不超过 16 MiB，7 天未使用即过期。启动、写入和每 6 小时清理一次，暂被占用的文件稍后重试。图片失败仍显示商品文字。
- [机主云端日报](docs/CLOUD-DIGEST.md)启用后，每天北京时间 09:00 由云主机从 Gmail、QQ 或 163 邮箱发出，显示名为「好价bot」。电脑关机或退出 Codex 期间，云端照常记录商品。请在设置页核实是否显示「云端日报已启用」。保存新邮箱后需另行绑定。公开客户端仅接收实时推送。

## 本机开发

加载当前终端的本地工具，运行单元测试和桌面联调。桌面测试会打开临时窗口，在回环服务中验证匿名推送、更新下载与校验、机主邮件设置、上新、降价、预览和缺图回退。默认使用本地样例图片。设置环境变量 `MW_SMOKE_LIVE_IMAGE=1` 可另测真实商品缩略图下载。测试使用临时配置和通知记录。截图输出至 `dist/v1.3.0/evidence`。开发版发布到 `dist/dev`，保留原始 `dist/MercariWatch.exe` 用于回退。

```powershell
. .\dev.ps1
git status --short --branch
python -m pip check
python -m unittest -v
dotnet build .\tests\DesktopSmoke -c Release -warnaserror
python tests/desktop_smoke.py
dotnet publish .\client\MercariWatch.csproj -c Release -o .\dist\dev -warnaserror
```

服务端依赖见 `requirements.txt`，筛选条件见 `watch.toml`。运维资料放在仓库外的同级 `PRIVATE` 目录。配置后再部署。请勿提交密钥、数据库、Azure 身份资料或个人邮箱。项目源码采用 [MIT 许可证](LICENSE)。
