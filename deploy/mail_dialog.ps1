$ErrorActionPreference = 'Stop'
if (-not $payload -or -not $modulus -or -not $exponent) { throw 'Run mail_setup.py' }
$public = [System.Security.Cryptography.RSAParameters]::new()
$public.Modulus = [Convert]::FromBase64String($modulus)
$public.Exponent = [Convert]::FromBase64String($exponent)
$rsa = [System.Security.Cryptography.RSACng]::new()
$rsa.ImportParameters($public)
$template = [Text.Encoding]::ASCII.GetString([Convert]::FromBase64String($payload))
Add-Type -AssemblyName PresentationFramework
[xml]$layout = @'
<Window xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation"
 Title="煤炉好价 · 云端日报" Width="520" Height="495" WindowStartupLocation="CenterScreen"
 ResizeMode="NoResize" Background="#F8F8FA" FontFamily="Microsoft YaHei UI">
 <StackPanel Margin="24,18">
  <TextBlock FontSize="21" FontWeight="Bold" Text="给「好价bot」授权发信"/>
  <TextBlock FontSize="14" Margin="0,14,0,5" Text="发件邮箱（Gmail、QQ 或 163）"/>
  <TextBox Name="Account" MaxLength="80" FontSize="15" Padding="8"/>
  <TextBlock Name="Help" Margin="0,12,0,8" FontSize="14" TextWrapping="Wrap"/>
  <Button Name="Provider" HorizontalAlignment="Left" Padding="12,5" Content="打开邮箱授权页面"/>
  <TextBlock Margin="0,14,0,5" FontSize="13" Text="应用专用密码或客户端授权码（请勿填写登录密码）"/>
  <PasswordBox Name="Secret" MaxLength="80" Padding="8" FontSize="15"/>
  <TextBlock Name="Hint" TextWrapping="Wrap" Foreground="#585A60" Margin="0,8,0,0" Text="凭据经加密传至你的云主机，仅用于日报。本机不保存。点启用后请等待验证，今天已发的日报会跳过。"/>
  <StackPanel Margin="0,15,0,0" Orientation="Horizontal" HorizontalAlignment="Right">
   <Button Content="取消" IsCancel="True" Width="75" Padding="6"/>
   <Button Name="Accept" Content="启用云端日报" IsDefault="True" Margin="10,0,0,0" Width="130" Padding="6" Background="#D53C26" Foreground="White"/>
  </StackPanel>
 </StackPanel>
</Window>
'@
$dialog = [Windows.Markup.XamlReader]::Load([System.Xml.XmlNodeReader]::new($layout))
$field = $dialog.FindName('Secret')
$address = $dialog.FindName('Account')
$address.Text = ($template | ConvertFrom-Json)[0]
$helpText = $dialog.FindName('Help')
$provider = $dialog.FindName('Provider')
function Update-MailProvider {
    $field.Clear()
    $provider.IsEnabled = $true
    switch -Regex ($address.Text.Trim().ToLowerInvariant()) {
        '@gmail\.com$' {
            $helpText.Text = '请先开启 Google 两步验证，再创建名为「煤炉好价」的应用专用密码。'
            $provider.Content = '打开 Google 应用专用密码页面'
        }
        '@qq\.com$' {
            $helpText.Text = '登录 QQ 邮箱，在设置中开启 SMTP 服务，生成客户端授权码。'
            $provider.Content = '打开 QQ 邮箱'
        }
        '@163\.com$' {
            $helpText.Text = '登录 163 邮箱，在设置中开启 SMTP 服务，生成客户端授权码。'
            $provider.Content = '打开 163 邮箱'
        }
        default { $helpText.Text = '支持 @gmail.com、@qq.com 和 @163.com。'; $provider.IsEnabled = $false }
    }
}
Update-MailProvider
$address.Add_TextChanged({ Update-MailProvider })
$provider.Add_Click({
    $account = $address.Text.Trim().ToLowerInvariant()
    switch -Regex ($account) {
        '@gmail\.com$' { $link = 'https://myaccount.google.com/apppasswords?authuser=' + [Uri]::EscapeDataString($account) }
        '@qq\.com$' { $link = 'https://mail.qq.com/' }
        '@163\.com$' { $link = 'https://mail.163.com/' }
        default { return }
    }
    Start-Process -FilePath $link
})
$dialog.FindName('Accept').Add_Click({
    $account = $address.Text.Trim().ToLowerInvariant()
    $pattern = if ($account.EndsWith('@gmail.com')) { '^[a-zA-Z0-9]{16}$' } else { '^[a-zA-Z0-9_-]{8,64}$' }
    if ($account -cnotmatch '^[a-z0-9_.+-]{1,64}@(gmail|qq|163)\.com$' -or ($field.Password -replace '\s','') -cnotmatch $pattern) {
        $dialog.FindName('Hint').Text = '请核对发件地址和授权码。Gmail 需要 Google 生成的 16 位应用专用密码。'
        return
    }
    $dialog.DialogResult = $true
})
$dialog.Add_ContentRendered({$dialog.Activate() | Out-Null})
if ($dialog.ShowDialog() -eq $true) {
    # Windows PowerShell 5.1 can wrap a pipeline array as {value, Count}.
    $record = $template | ConvertFrom-Json
    $values = @(
        $address.Text.Trim().ToLowerInvariant()
        ($field.Password -replace '\s','')
        [string]$record[2]
        [long]$record[3]
        [long]$record[4]
    )
    $json = ConvertTo-Json -InputObject $values -Compress
    if (!$json.StartsWith('[') -or $values.Length -ne 5) { throw 'Mail format' }
    $plain = [Text.Encoding]::ASCII.GetBytes($json)
    $sealed = $rsa.Encrypt($plain, [Security.Cryptography.RSAEncryptionPadding]::OaepSHA256)
    [Array]::Clear($plain, 0, $plain.Length)
    [Console]::Out.Write([Convert]::ToBase64String($sealed))
}
$field.Clear()
$rsa.Dispose()
