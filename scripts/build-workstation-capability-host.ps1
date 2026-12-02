param(
    [Parameter(Mandatory = $true)][string]$Python,
    [Parameter(Mandatory = $true)][string]$CapabilityPublicKeyFile,
    [Parameter(Mandatory = $true)][string]$OutputRoot
)
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
$workerRoot = Join-Path $projectRoot 'worker'
$distBoundary = [System.IO.Path]::GetFullPath((Join-Path $projectRoot 'dist')).TrimEnd('\') + '\'
$output = [System.IO.Path]::GetFullPath($OutputRoot)
if (-not $output.StartsWith($distBoundary, [StringComparison]::OrdinalIgnoreCase)) {
    throw 'Output must be a fresh directory inside this worktree dist.'
}
if (Test-Path -LiteralPath $output) { throw 'Output already exists.' }
if (-not (Test-Path -LiteralPath $Python -PathType Leaf)) { throw 'Python is missing.' }
if (-not (Test-Path -LiteralPath $CapabilityPublicKeyFile -PathType Leaf)) { throw 'Capability public key is missing.' }
if ([System.IO.Path]::GetFileName($CapabilityPublicKeyFile) -ne 'capability-public-key.txt') {
    throw 'Public key file must be named capability-public-key.txt.'
}
try {
    $publicKey = [Convert]::FromBase64String([System.IO.File]::ReadAllText($CapabilityPublicKeyFile).Trim())
    if ($publicKey.Length -ne 32) { throw 'Invalid key length.' }
} catch { throw 'Capability public key must be a base64 encoded Ed25519 public key.' }
$keyPath = (Resolve-Path -LiteralPath $CapabilityPublicKeyFile).ProviderPath
New-Item -ItemType Directory -Path $output -Force | Out-Null
$build = Join-Path $output 'build'
$packages = Join-Path $output 'packages'
Push-Location $workerRoot
try {
    & $Python -m PyInstaller --noconfirm --onedir --console --name capability-host `
        --distpath $packages --workpath $build --specpath $build --paths $workerRoot `
        --add-data "${keyPath};." (Join-Path $workerRoot 'app\native_capability_entry.py')
    if ($LASTEXITCODE -ne 0) { throw 'Capability host build failed.' }
} finally { Pop-Location }
$exe = Join-Path $packages 'capability-host\capability-host.exe'
if (-not (Test-Path -LiteralPath $exe -PathType Leaf)) { throw 'Capability host is missing.' }
$check = Start-Process -FilePath $exe -ArgumentList '--check-runtime-imports' -WindowStyle Hidden -PassThru
if (-not $check.WaitForExit(60000)) { Stop-Process -Id $check.Id -Force; throw 'Capability host smoke timed out.' }
if ($check.ExitCode -ne 0) { throw 'Capability host smoke failed.' }
Write-Output "Capability host: $exe"
