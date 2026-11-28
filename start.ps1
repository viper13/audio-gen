param(
    [switch]$Lan,
    [switch]$LocalOnly,
    [string]$HostAddr = "",
    [int]$Port = 8765
)

$ErrorActionPreference = "Stop"
$RootDir = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $RootDir

# Keep all model weights, caches, and temporary files on this drive (D:)
$ModelsDir = Join-Path $RootDir "models"
$CacheDir = Join-Path $RootDir ".cache"
$HfCacheDir = Join-Path $ModelsDir "hf-cache"
$TmpDir = Join-Path $CacheDir "tmp"

foreach ($dir in @($ModelsDir, $CacheDir, $HfCacheDir, (Join-Path $HfCacheDir "hub"), (Join-Path $CacheDir "torch"), (Join-Path $CacheDir "pip"), (Join-Path $CacheDir "xdg"), $TmpDir)) {
    if (-not (Test-Path $dir)) {
        New-Item -ItemType Directory -Path $dir -Force | Out-Null
    }
}

$env:STUDIO_MODELS_DIR = $ModelsDir
$env:STUDIO_OUTPUTS_DIR = Join-Path $RootDir "outputs"
$env:STUDIO_CACHE_DIR = $CacheDir
$env:HF_HOME = $HfCacheDir
$env:HF_HUB_CACHE = Join-Path $HfCacheDir "hub"
$env:HUGGINGFACE_HUB_CACHE = Join-Path $HfCacheDir "hub"
$env:HF_XET_CACHE = Join-Path $HfCacheDir "xet"
$env:TORCH_HOME = Join-Path $CacheDir "torch"
$env:PIP_CACHE_DIR = Join-Path $CacheDir "pip"
$env:XDG_CACHE_HOME = Join-Path $CacheDir "xdg"
$env:TMP = $TmpDir
$env:TEMP = $TmpDir
$env:PYTHONUTF8 = "1"
$env:PYTHONIOENCODING = "utf-8"

if ($LocalOnly) {
    $env:STUDIO_HOST = "127.0.0.1"
} elseif ($Lan) {
    $env:STUDIO_HOST = "0.0.0.0"
} elseif ($HostAddr) {
    $env:STUDIO_HOST = $HostAddr
} elseif (-not $env:STUDIO_HOST) {
    $env:STUDIO_HOST = "127.0.0.1"
}

if ($PSBoundParameters.ContainsKey("Port") -or (-not $env:STUDIO_PORT)) {
    $env:STUDIO_PORT = "$Port"
}

$PythonExe = Join-Path $RootDir ".venv\Scripts\python.exe"
if (-not (Test-Path $PythonExe)) {
    Write-Error "Virtual environment not found at $PythonExe"
    exit 1
}

if ($env:STUDIO_HOST -eq "0.0.0.0") {
    Write-Host "Starting YuE2 Studio (Windows CUDA) on LAN:" -ForegroundColor Cyan
    Write-Host "  Local    : http://127.0.0.1:$($env:STUDIO_PORT)" -ForegroundColor Cyan
    try {
        Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue |
            Where-Object {
                $_.IPAddress -notlike "127.*" -and
                $_.IPAddress -notlike "169.254.*" -and
                $_.InterfaceAlias -notlike "*Loopback*" -and
                $_.InterfaceAlias -notlike "*vEthernet*"
            } |
            Select-Object -ExpandProperty IPAddress -Unique |
            ForEach-Object { Write-Host "  LAN IP   : http://${_}:$($env:STUDIO_PORT)" -ForegroundColor Cyan }
    } catch {}
    if ($env:COMPUTERNAME) {
        Write-Host "  Hostname : http://$($env:COMPUTERNAME.ToLower()).local:$($env:STUDIO_PORT)" -ForegroundColor Cyan
    }
} else {
    Write-Host "Starting YuE2 Studio (Windows CUDA) at http://$($env:STUDIO_HOST):$($env:STUDIO_PORT)" -ForegroundColor Cyan
}
Write-Host "  Models dir : $env:STUDIO_MODELS_DIR" -ForegroundColor DarkGray
Write-Host "  HF cache   : $env:HF_HOME" -ForegroundColor DarkGray
Write-Host "  Temp/cache : $env:STUDIO_CACHE_DIR" -ForegroundColor DarkGray

& $PythonExe -X utf8 -m studio.server
