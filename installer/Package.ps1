# Build a self-contained MSI. The origin is public and contains no credentials.
[CmdletBinding()]
param([Parameter(Mandatory=$true)][uri]$PublicOrigin)
$ErrorActionPreference = 'Stop'
if (!$PublicOrigin.IsAbsoluteUri -or $PublicOrigin.Scheme -ne 'https' -or !$PublicOrigin.IsDefaultPort -or
    $PublicOrigin.UserInfo -or $PublicOrigin.Query -or $PublicOrigin.Fragment -or $PublicOrigin.AbsolutePath -ne '/') {
    throw 'Supply only the public HTTPS origin.'
}
$root = Split-Path -Parent $PSScriptRoot
[xml]$project = Get-Content -LiteralPath "$root\client\MercariWatch.csproj" -Raw -Encoding UTF8
$version = $project.Project.PropertyGroup.Version
$dir = "$root\dist\v$version"
dotnet publish "$root\client\MercariWatch.csproj" -c Release -o $dir -warnaserror
if ($LASTEXITCODE) { throw 'Client build failed.' }
$channel = @{ address = $PublicOrigin.GetLeftPart([UriPartial]::Authority) } | ConvertTo-Json -Compress
[IO.File]::WriteAllText("$dir\channel.json", $channel, [Text.UTF8Encoding]::new($false))
$msi = & "$PSScriptRoot\Build-Msi.ps1" -Version $version -SourceDir $dir
Get-FileHash -LiteralPath $msi -Algorithm SHA256
