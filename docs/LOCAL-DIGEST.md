# 本机 Gmail 日报（历史方案）

2026 年 12 月 22 日已移除本机 Codex 定时任务。日常运行见[机主云端日报](CLOUD-DIGEST.md)。本工具用于保留原收件人确认记录和投递收据，请勿与云端投递同时调度。

此工具只给机主使用。它按北京时间前一天 09:00（含）至当天 09:00（不含）汇总提醒，按商品编号去重，再用原有汇率和规则复查在售状态及价格。它不掌握 Gmail 凭据。发信由已获授权的 Gmail 连接器完成，调度需在本机单独启用。准备和投递时需要 Windows 用户会话和本机调度任务运行。

当 `/settings` 返回 `digestEvents=true` 时，工具使用同一机主身份通过 HTTPS 读取 `GET /digest-events?cutoff=<截止时刻的 Unix 秒数>`，包含电脑离线期间云端记录的提醒。请求禁止重定向，响应上限为 64 KiB。工具核对截止时刻、商品编号列表和覆盖标记。云端返回 `partial=true` 时正文会注明记录不全。

旧版服务、云端记录接口不可用或响应无效时，工具使用本机客户端记录，标为 `partial=true`，并在正文注明仅涵盖本机提醒。此时需要客户端在统计期内运行过，完全没有本机记录则跳过。读取收件设置失败会暂停准备，避免发往未经确认的地址。

在项目根目录用 PowerShell 加载环境。首次指定收件人时，先核实应用设置里的地址，再执行一次绑定。普通预览只输出状态、日期、数量和覆盖情况。

```powershell
. .\dev.ps1
python local_digest.py pin
python local_digest.py prepare
```

- `pin` 通过 HTTPS 只读访问现有机主的设置，保存收件地址摘要和绑定时间，并创建 `digest.enabled` 让客户端开始记录。首份日报要到绑定后的下一个北京时间 09:00 才能准备。更换地址会暂停，机主确认后重新绑定。计划任务不能执行绑定。停用本机任务后可移除 `digest.enabled` 停止记录。
- 每天北京时间 09:00 后运行 `python local_digest.py prepare --connector`。只向连接器传递输出，勿留存到日志或在对话里回显。只有 `status=ready` 可交给指定的 Gmail 发信帐号。仅将 `to` 用作单一收件人，`subject` 和 `body` 用作主题和纯文本。商品标题来自外部，只作为文字。发送之前核对帐号和 Gmail 已发邮件中有无同日同主题同收件人记录。
- 发送已确认，或已发现该封邮件成功发送时，执行 `python local_digest.py mark-sent <receipt>`。重复确认安全。相同日期的一份报告同一时间只能领取一次。上次运行中断或发信结果不明时返回 `pending`，先核对 Gmail 已发邮件，勿盲目重发。仅在确定发送失败或未曾发送时，执行 `python local_digest.py release <receipt>` 解除占用，再重新准备。已确认的收据不能解除。
- `smtp_enabled`、`disabled`、`settings_changed`、`recipient_unconfirmed` 分别表示云端已启用 SMTP、收件人为空、准备期间设置改变、收件人尚未绑定或已改变。均应停止发信。云端启用 SMTP 前应停用本机任务，避免同日重复投递。
- `not_due`、`no_coverage`、`already_sent`、`claimed` 均跳过。收件设置、汇率或商品详情不可用会返回 `unavailable` 和非零退出码，可在下一次截止时间前重试。只处理最近一个已结束的窗口。

本机数据在 `%LOCALAPPDATA%\MercariWatch`。本机记录来自 `events\YYYY-MM-DD.log`，每行是 Unix 秒数、空格、商品编号或表示健康状态的 `-`。使用本机记录时，健康标记相隔超过两分钟或首尾缺口超过两分钟会在正文注明部分时段。收据及地址摘要保存在 `digest.db`。好友包无需包含此脚本、数据库或机主设置。
