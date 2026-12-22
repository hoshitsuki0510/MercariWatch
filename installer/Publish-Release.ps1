#requires -Version 5.1
<#
.SYNOPSIS
Check a reviewed public main commit and the matching local MSI. Add -Publish to release.
.EXAMPLE
.\installer\Publish-Release.ps1 -PublicSha $reviewedMain
.EXAMPLE
.\installer\Publish-Release.ps1 -PublicSha $reviewedMain -Publish
.DESCRIPTION
Requires an authenticated GitHub CLI with write access. Build and test the reviewed
source first. No local Git history is pushed. Matching draft uploads can be resumed.
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory)][ValidatePattern('\A[0-9a-fA-F]{40}\z')][string]$PublicSha,
    [switch]$Publish
)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$repo = 'hoshitsuki0510/MercariWatch'
$gh = "$root\.tools\gh\bin\gh.exe"
if (!(Test-Path -LiteralPath $gh -PathType Leaf)) {
    $gh = (Get-Command gh.exe -CommandType Application -ErrorAction Stop | Select-Object -First 1).Source
}
$PublicSha = $PublicSha.ToLowerInvariant()
[xml]$project = Get-Content -LiteralPath "$root\client\MercariWatch.csproj" -Raw -Encoding UTF8
$version = $project.Project.PropertyGroup.Version
if ($version -notmatch '\A\d{1,3}\.\d{1,3}\.\d{1,5}\z' -or ([version]$version).ToString() -cne $version -or
    ([version]$version).Major -gt 255 -or ([version]$version).Minor -gt 255 -or ([version]$version).Build -gt 65535) {
    throw 'Invalid MSI version in client project.'
}
$tag = "v$version"
$folder = "$root\dist\$tag"
$name = "MercariWatch-$version-x64.msi"
$msi = Get-Item -LiteralPath "$folder\$name"
if ($msi.Length -le 0 -or $msi.Length -gt 256MB) { throw 'MSI size outside client limits.' }

function Assert-ProductionMsi {
    $installer = New-Object -ComObject WindowsInstaller.Installer
    $database = $installer.OpenDatabase($msi.FullName, 0)
    $expected = @{ ProductVersion = $version; UpgradeCode = '{6FCC01CD-3708-449D-BC0D-BDC409EF6D94}' }
    foreach ($key in $expected.Keys) {
        $view = $database.OpenView("SELECT Value FROM Property WHERE Property = '$key'")
        $view.Execute()
        $row = $view.Fetch()
        if (!$row -or $row.StringData(1) -ne $expected[$key]) { throw "MSI $key mismatch." }
        $view.Close()
    }
}

function Invoke-ReleaseApi([string]$Path, [string]$Method = 'GET', [hashtable]$Payload) {
    $cliArgs = @('api', '--hostname', 'github.com', '--method', $Method, "repos/$repo$Path")
    if ($Method -eq 'GET') {
        $json = & $gh @cliArgs
    } else {
        if (!$Publish) { throw 'Writes are disabled in preview.' }
        $OutputEncoding = [Text.UTF8Encoding]::new($false)
        $json = $Payload | ConvertTo-Json -Compress | & $gh @cliArgs --input -
    }
    if ($LASTEXITCODE -or !$json) { throw "GitHub request failed ($Method $Path)." }
    ConvertFrom-Json -InputObject ($json -join [Environment]::NewLine)
}

function Assert-ReleaseTarget {
    if ((Invoke-ReleaseApi '/git/ref/heads/main').object.sha -cne $PublicSha) {
        throw 'Reviewed SHA does not match public main.'
    }
    # GitHub ignores target_commitish when the tag already exists.
    $refs = @(Invoke-ReleaseApi "/git/matching-refs/tags/$tag" | Where-Object { $_.ref -ceq "refs/tags/$tag" })
    if (!$refs.Count) { return }
    $target = $refs[0].object
    if ($target.type -eq 'tag') { $target = (Invoke-ReleaseApi "/git/tags/$($target.sha)").object }
    if ($target.type -ne 'commit' -or $target.sha -cne $PublicSha) { throw "Conflicting tag $tag." }
}

function Find-ReleaseDraft {
    $draft = $null
    for ($page = 1; ; $page++) {
        $items = @(Invoke-ReleaseApi "/releases?per_page=100&page=$page")
        foreach ($item in $items) {
            if ($item.tag_name -ceq $tag) {
                if ($item.draft -ne $true) { throw "Already published $tag." }
                if ($draft -or $item.prerelease) { throw "Review duplicate or prerelease draft for $tag." }
                $draft = $item
            } elseif (!$item.draft -and !$item.prerelease -and $item.tag_name -cmatch '^v(\d{1,3}\.\d{1,3}\.\d{1,5})$' -and
                      [version]$Matches[1] -ge [version]$version) {
                throw "A newer or equal stable release already exists."
            }
        }
        if ($items.Count -lt 100) { return $draft }
    }
}

function Get-MissingAssets($Release) {
    $seen = @{}
    foreach ($asset in $Release.assets) {
        $key = $asset.name
        if ($key -cnotin $files.Keys -or $seen[$key] -or $asset.state -cne 'uploaded' -or
            $asset.size -ne $files[$key].Size -or $asset.digest -ne "sha256:$($files[$key].Hash)") {
            throw "Unexpected or mismatched attachment. Inspect the release before retrying."
        }
        $seen[$key] = $true
    }
    foreach ($key in $files.Keys) { if (!$seen[$key]) { $key } }
}

Assert-ProductionMsi
$msiHash = (Get-FileHash -LiteralPath $msi.FullName -Algorithm SHA256).Hash.ToLowerInvariant()
$sums = 'SHA256SUMS.txt'
$bytes = [Text.Encoding]::ASCII.GetBytes("$msiHash  $name" + [char]10)
$sha256 = [Security.Cryptography.SHA256]::Create()
try { $sumsHash = [BitConverter]::ToString($sha256.ComputeHash($bytes)).Replace('-', '').ToLowerInvariant() }
finally { $sha256.Dispose() }
$files = [ordered]@{
    $name = @{ Hash = $msiHash; Size = $msi.Length }
    $sums = @{ Hash = $sumsHash; Size = $bytes.Length }
}

$previousEncoding = [Console]::OutputEncoding
try {
    [Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
    $info = Invoke-ReleaseApi ''
    if ($info.full_name -cne $repo -or $info.owner.id -ne 244262344 -or $info.visibility -ne 'public') {
        throw 'Unexpected repository, owner or visibility.'
    }
    # Installation tokens need contents:write, not the user permissions.push field.
    if ($env:GITHUB_ACTIONS -eq 'true') {
        if ($env:GITHUB_REPOSITORY -cne $repo -or $env:GITHUB_REF -cne 'refs/heads/main' -or
            $env:GITHUB_SHA -cne $PublicSha -or !$env:GH_TOKEN) { throw 'Unexpected release workflow context.' }
    } elseif (!$info.permissions.push) { throw 'Check GitHub CLI write access.' }
    Assert-ReleaseTarget
    $projectFile = Invoke-ReleaseApi "/contents/client/MercariWatch.csproj?ref=$PublicSha"
    [xml]$remote = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($projectFile.content)).TrimStart([char]0xFEFF)
    if ($remote.Project.PropertyGroup.Version -cne $version) { throw 'Public project version mismatch.' }
    $draft = Find-ReleaseDraft
    $missing = @(Get-MissingAssets $draft)
    $action = if ($draft) { "Resume draft $($draft.id)" } else { 'Create draft' }
    Write-Output "$action for $repo $tag at $PublicSha"
    Write-Output "MSI SHA-256 $msiHash"
    Write-Output "Pending uploads [$($missing -join ', ')]"
    if (!$Publish) { Write-Output 'Preview only. Pass -Publish to publish.'; return }

    $notesFile = Join-Path $root "docs/releases/$tag.md"
    $notes = if (Test-Path -LiteralPath $notesFile) {
        (Get-Content -LiteralPath $notesFile -Raw -Encoding UTF8).Trim()
    } else { "Windows 10 / 11 x64 - $name" }
    if (!$draft) {
        $draft = Invoke-ReleaseApi '/releases' POST @{
            tag_name = $tag; target_commitish = $PublicSha; draft = $true; name = "MercariWatch $tag"
            body = $notes
        }
    }
    if (!$draft.id -or $draft.tag_name -cne $tag -or $draft.draft -ne $true) { throw 'Expected a draft.' }
    if ($missing.Count) {
        if ($missing -contains $sums) { [IO.File]::WriteAllBytes("$folder\$sums", $bytes) }
        Push-Location -LiteralPath $folder
        try {
            # Only exact filenames. Never use --clobber or a wildcard.
            & $gh release upload $tag @missing --repo "github.com/$repo"
            if ($LASTEXITCODE) { throw 'Upload failed. The draft can be resumed.' }
        } finally { Pop-Location }
    }
    $ready = Find-ReleaseDraft
    if (!$ready -or $ready.id -ne $draft.id -or @(Get-MissingAssets $ready).Count) {
        throw 'The draft or uploads changed. Review before publishing.'
    }
    Assert-ReleaseTarget
    $publishData = @{ draft = $false; make_latest = 'true'; target_commitish = $PublicSha }
    # Preserve human-authored release notes, including non-ASCII text.
    $body = [string]$ready.body
    if (!$body) { $publishData.body = $notes }
    $updated = $body -replace '(?i)(SHA-?256[^\r\nA-Za-z0-9]{0,18})[0-9a-f]{64}\b', ('${1}' + $msiHash)
    if ($updated -cne $body) { $publishData.body = $updated }
    $released = Invoke-ReleaseApi "/releases/$($ready.id)" PATCH $publishData
    if ($released.draft -ne $false -or $released.prerelease -ne $false -or $released.id -ne $ready.id -or
        $released.tag_name -cne $tag -or @(Get-MissingAssets $released).Count -or
        (Invoke-ReleaseApi "/commits/refs/tags/$tag").sha -ne $PublicSha -or
        (Invoke-ReleaseApi '/releases/latest').id -ne $ready.id) {
        throw 'Publication requested. Check the public release and tag before retrying.'
    }
    Write-Output "https://github.com/$repo/releases/download/$tag/$name"
} finally { [Console]::OutputEncoding = $previousEncoding }
