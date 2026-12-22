# Dot-source in PowerShell to use the project-local toolchain for this session.
$toolsRoot = Join-Path $PSScriptRoot '.tools'
$paths = @(
    (Join-Path $PSScriptRoot '.venv\Scripts')
    (Join-Path $toolsRoot 'dotnet')
)
if (-not (Get-Command git.exe -ErrorAction SilentlyContinue)) {
    $paths += Join-Path $env:USERPROFILE '.cache\codex-runtimes\codex-primary-runtime\dependencies\native\git\cmd'
}
foreach ($directory in $paths) {
    if ((Test-Path -LiteralPath $directory -PathType Container) -and
        ($env:Path -split ';') -notcontains $directory) {
        $env:Path = "$directory;$env:Path"
    }
}
if (Test-Path -LiteralPath (Join-Path $toolsRoot 'dotnet\dotnet.exe')) {
    $env:DOTNET_ROOT = Join-Path $toolsRoot 'dotnet'
    $env:DOTNET_CLI_HOME = Join-Path $toolsRoot 'dotnet-home'
}
$env:PYTHONUTF8 = '1'
