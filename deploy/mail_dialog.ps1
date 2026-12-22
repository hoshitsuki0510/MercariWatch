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
 Title="煤炉好价 · 云端日报" Width="495" Height="410" WindowStartupLocation="CenterScreen"
 ResizeMode="NoResize" Background="#F8F8FA" FontFamily="Microsoft YaHei UI">
 <StackPanel Margin="24,18">
  <TextBlock FontSize="21" FontWeight="Bold" Text="给「好价bot」授权发信"/>
  <TextBlock Name="Account" FontSize="15" Margin="0,8,0,0" FontWeight="SemiBold"/>
  <TextBlock Margin="0,12,0,6" FontSize="14" TextWrapping="Wrap" Text="在发件 Gmail 账号中创建名为「煤炉好价」的应用专用密码。需要开启两步验证。"/>
  <Button Name="Google" HorizontalAlignment="Left" Padding="12,5" Content="打开 Google 应用专用密码页面"/>
  <TextBlock Margin="0,14,0,5" FontSize="13" Text="16 位应用专用密码（不要输入 Gmail 登录密码）"/>
  <PasswordBox Name="Secret" MaxLength="32" Padding="8" FontSize="15"/>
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
$account = ($template | ConvertFrom-Json)[0]
$dialog.FindName('Account').Text = '请确认当前 Google 账号为 ' + $account
$dialog.FindName('Google').Add_Click({
    $link = 'https://myaccount.google.com/apppasswords?authuser=' + [Uri]::EscapeDataString($account)
    Start-Process -FilePath $link
})
$dialog.FindName('Accept').Add_Click({
    if (($field.Password -replace '\s','') -cnotmatch '^[a-zA-Z0-9]{16}$') {
        $dialog.FindName('Hint').Text = '请填写 Google 生成的 16 位应用专用密码，可保留空格。'
        return
    }
    $dialog.DialogResult = $true
})
$dialog.Add_ContentRendered({$dialog.Activate() | Out-Null})
if ($dialog.ShowDialog() -eq $true) {
    $plain = [Text.Encoding]::ASCII.GetBytes($template.Replace('APP_PASSWORD', ($field.Password -replace '\s','')))
    $sealed = $rsa.Encrypt($plain, [Security.Cryptography.RSAEncryptionPadding]::OaepSHA256)
    [Array]::Clear($plain, 0, $plain.Length)
    [Console]::Out.Write([Convert]::ToBase64String($sealed))
}
$field.Clear()
$rsa.Dispose()
