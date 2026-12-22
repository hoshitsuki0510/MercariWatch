# Build the MSI only from the self-contained client and the public channel file.
[CmdletBinding()]
param(
    [string] $Version,
    [string] $SourceDir,
    [guid] $TestId = [guid]::Empty
)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
if (!$Version) {
    [xml] $project = Get-Content -LiteralPath "$root\client\MercariWatch.csproj" -Raw -Encoding UTF8
    $Version = $project.Project.PropertyGroup.Version
}
if ($Version -notmatch '^\d{1,3}\.\d{1,3}\.\d{1,5}$' -or
    ([version]$Version).Major -gt 255 -or ([version]$Version).Minor -gt 255 -or
    ([version]$Version).Build -gt 65535) {
    throw 'Use an MSI version in the range 0.0.0 to 255.255.65535.'
}
if (!$SourceDir) { $SourceDir = "$root\dist\v$Version" }
$SourceDir = (Resolve-Path -LiteralPath $SourceDir).Path
$exe = Get-Item -LiteralPath "$SourceDir\MercariWatch.exe"
if ($exe.VersionInfo.FileVersionRaw -ne [version]"$Version.0") {
    throw "Client file version must match $Version.0"
}
$channel = Get-Content -LiteralPath "$SourceDir\channel.json" -Raw -Encoding UTF8 | ConvertFrom-Json
if ($channel -isnot [PSCustomObject]) { throw 'channel.json must be a JSON object.' }

$tools = "$root\.tools"
$null = New-Item -ItemType Directory -Force -Path $tools
$wix = "$tools\wix3141\tools"
if (!(Test-Path -LiteralPath "$wix\light.exe")) {
    $archive = "$tools\wix3141.zip"
    if (!(Test-Path -LiteralPath $archive)) {
        Invoke-WebRequest -UseBasicParsing -Uri 'https://api.nuget.org/v3-flatcontainer/wix/3.14.1/wix.3.14.1.nupkg' -OutFile $archive
    }
    if ((Get-FileHash -LiteralPath $archive -Algorithm SHA256).Hash -ne '15D50463C73DCE31FBEA5440AC33AF47E92D54D4188166D207E9E39577B8FE0F') {
        throw 'WiX 3.14.1 package checksum mismatch.'
    }
    Expand-Archive -LiteralPath $archive -DestinationPath "$tools\wix3141" -Force
}

$parameters = @('-nologo', '-arch', 'x64', "-dInput=$SourceDir", "-dVersion=$Version", "-dIcon=$root\client\Watch.ico")
if ($TestId -ne [guid]::Empty) { $parameters += "-dTestId=$TestId" }
$object = "$tools\MercariWatch-$Version-$TestId.wixobj"
$output = "$SourceDir\MercariWatch-$Version-x64.msi"
& "$wix\candle.exe" @parameters -out $object "$PSScriptRoot\MercariWatch.wxs" | Out-Host
if ($LASTEXITCODE) { throw "WiX compiler failed ($LASTEXITCODE)." }
# Products are per-user only (ICE91). Repackaging the same three-part version replaces it (ICE61).
& "$wix\light.exe" -nologo -spdb -sice:ICE91 -sice:ICE61 -out $output $object | Out-Host
if ($LASTEXITCODE) { throw "WiX linker failed ($LASTEXITCODE)." }
Write-Output $output
