# Exercise real Windows Installer transactions with a disposable product and harmless executable.
$ErrorActionPreference = 'Stop'
$id = [guid]::NewGuid()
$name = "MercariWatch-Test-$id"
$root = Split-Path -Parent $PSScriptRoot
$work = "$root\.tools\$name"
$install = "$env:LOCALAPPDATA\Programs\$name"
$desktop = Join-Path ([Environment]::GetFolderPath('DesktopDirectory')) "$name.lnk"
$start = Join-Path ([Environment]::GetFolderPath('Programs')) "$name.lnk"
$reg = "HKCU:\Software\$name\Installer"
$marker = "$work\launch.txt"
$null = New-Item -ItemType Directory -Path $work

function New-SampleMsi([string] $Version) {
    $dir = "$work\$Version"
    $null = New-Item -ItemType Directory -Path $dir
    @"
using System.IO;
[assembly:System.Reflection.AssemblyFileVersion("$Version.0")]
class Sample {
    static void Main() { File.WriteAllText(@"$marker", "$Version"); }
}
"@ | Set-Content -LiteralPath "$dir\Sample.cs" -Encoding UTF8
    & "$env:WINDIR\Microsoft.NET\Framework64\v4.0.30319\csc.exe" /nologo /target:winexe "/out:$dir\MercariWatch.exe" "$dir\Sample.cs" | Out-Host
    if ($LASTEXITCODE) { throw 'Could not compile the test client.' }
    @{ version = $Version } | ConvertTo-Json | Set-Content "$dir\channel.json" -Encoding UTF8
    & "$PSScriptRoot\Build-Msi.ps1" -SourceDir $dir -Version $Version -TestId $id
}

function Invoke-SampleMsi($Package, $Step, $Action = '/i', $UI = '/qn', $Expected = 0) {
    $log = "$work\$Step.log"
    $run = Start-Process -FilePath 'msiexec.exe' -WindowStyle Hidden -Wait -PassThru -ArgumentList @(
        $Action, ('"{0}"' -f $Package), $UI, '/norestart', '/l*v', ('"{0}"' -f $log))
    if ($run.ExitCode -ne $Expected) { throw "$Step failed with $($run.ExitCode). See $log" }
    Write-Host "$Step returned $($run.ExitCode)"
}

function Assert-Sample([string] $Version) {
    foreach ($file in 'MercariWatch.exe', 'channel.json') {
        if ((Get-FileHash "$install\$file").Hash -ne (Get-FileHash "$work\$Version\$file").Hash) {
            throw "$file does not match $Version"
        }
    }
    $shell = New-Object -ComObject WScript.Shell
    foreach ($path in $desktop, $start) {
        if (!(Test-Path -LiteralPath $path) -or $shell.CreateShortcut($path).TargetPath -ne "$install\MercariWatch.exe") {
            throw "Invalid shortcut at $path"
        }
    }
    if ((Get-ItemProperty -LiteralPath $reg).Version -ne $Version) { throw 'Registry version mismatch.' }
}

$previous = New-SampleMsi '1.3.0'
$current = New-SampleMsi '1.3.1'
$installed = $null
try {
    Invoke-SampleMsi $previous 'install' '/i' '/passive'
    $installed = $previous
    Assert-Sample '1.3.0'
    for ($i = 0; $i -lt 50 -and !(Test-Path $marker); $i++) { Start-Sleep -Milliseconds 100 }
    if ((Get-Content $marker -Raw) -ne '1.3.0') { throw 'The client did not launch after installation.' }
    Invoke-SampleMsi $current 'upgrade' '/i' '/passive'
    $installed = $current
    Assert-Sample '1.3.1'
    for ($i = 0; $i -lt 50 -and (Get-Content $marker -Raw) -ne '1.3.1'; $i++) { Start-Sleep -Milliseconds 100 }
    if ((Get-Content $marker -Raw) -ne '1.3.1') { throw 'The new client did not launch after upgrade.' }
    Invoke-SampleMsi $previous 'downgrade' '/i' '/qn' 1603
    Assert-Sample '1.3.1'
} finally {
    if ($installed) { Invoke-SampleMsi $installed 'uninstall' '/x' }
}
foreach ($path in $desktop, $start, $install, $reg) {
    if (Test-Path -LiteralPath $path) { throw "Unexpected leftover at $path" }
}
Write-Host "Passed installation, startup, shortcut, upgrade, downgrade and uninstall checks. Logs in $work"
