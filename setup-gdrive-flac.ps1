<#
.SYNOPSIS
    Links `albums\flac` to Google Drive for Desktop so all lossless 24-bit/48kHz FLAC
    album duplicates automatically sync across Windows, macOS, and Google Drive cloud
    while Git (`albums/`) keeps lightweight MP3, TXT, ABC, and JSON files.

.EXAMPLE
    .\setup-gdrive-flac.ps1
    Auto-detects Google Drive (`G:\My Drive`, `%USERPROFILE%\Google Drive`, etc.),
    moves existing `albums\flac\*` into `<Google Drive>\YuE2-Albums-FLAC`, and links
    `albums\flac` via a Windows Directory Junction (no Administrator rights required).

.EXAMPLE
    .\setup-gdrive-flac.ps1 -GDrivePath "G:\My Drive\Music\YuE2-FLAC"

.EXAMPLE
    .\setup-gdrive-flac.ps1 -Status
#>
param(
    [string]$GDrivePath = "",
    [string]$FolderName = "YuE2-Albums-FLAC",
    [switch]$UseEnvOnly,
    [switch]$Status
)

$ErrorActionPreference = "Stop"
$RootDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$AlbumsFlacPath = Join-Path $RootDir "albums\flac"
$EnvFilePath = Join-Path $RootDir ".env"

function Find-GoogleDriveRoot {
    # 1. Common mounted drive letters for Google Drive for Desktop (G:, H:, etc.)
    foreach ($letter in @("G", "H", "I", "F", "E")) {
        foreach ($sub in @("My Drive", "Мій диск", "Мой диск")) {
            $cand = "${letter}:\${sub}"
            if (Test-Path -LiteralPath $cand) {
                return $cand
            }
        }
    }
    # 2. Classic user-profile folders
    foreach ($rel in @("Google Drive\My Drive", "Google Drive", "My Drive")) {
        $cand = Join-Path $env:USERPROFILE $rel
        if (Test-Path -LiteralPath $cand) {
            return $cand
        }
    }
    return $null
}

if ($Status) {
    Write-Host "=== YuE2 Studio — albums\flac Google Drive Sync Status ===" -ForegroundColor Cyan
    if (Test-Path -LiteralPath $AlbumsFlacPath) {
        $item = Get-Item -LiteralPath $AlbumsFlacPath -Force
        $isLink = [bool]($item.Attributes -band [IO.FileAttributes]::ReparsePoint)
        $flacFiles = @(Get-ChildItem -LiteralPath $AlbumsFlacPath -Recurse -Filter "*.flac" -ErrorAction SilentlyContinue)
        $totalMb = [math]::Round((($flacFiles | Measure-Object -Property Length -Sum).Sum) / 1MB, 1)
        Write-Host "Local Path   : $AlbumsFlacPath"
        Write-Host "Junction/Link: $isLink $(if ($isLink -and $item.Target) { '-> ' + ($item.Target -join ', ') } else { '' })"
        Write-Host "FLAC Count   : $($flacFiles.Count) files ($totalMb MB)"
    } else {
        Write-Host "Local Path   : $AlbumsFlacPath (not created yet)" -ForegroundColor Yellow
    }
    if (Test-Path -LiteralPath $EnvFilePath) {
        $envLine = Select-String -Path $EnvFilePath -Pattern "^STUDIO_ALBUMS_FLAC_DIR=" -ErrorAction SilentlyContinue
        if ($envLine) {
            Write-Host ".env Override: $($envLine.Line)" -ForegroundColor Green
        }
    }
    exit 0
}

$TargetSyncDir = ""
if ($GDrivePath) {
    $TargetSyncDir = $GDrivePath
} else {
    $DetectedRoot = Find-GoogleDriveRoot
    if (-not $DetectedRoot) {
        Write-Host "Could not auto-detect Google Drive for Desktop mount (e.g. 'G:\My Drive')." -ForegroundColor Yellow
        Write-Host "Install/open Google Drive for Desktop, OR specify your synced folder path explicitly:" -ForegroundColor Cyan
        Write-Host "  .\setup-gdrive-flac.ps1 -GDrivePath `"G:\My Drive\YuE2-Albums-FLAC`"" -ForegroundColor White
        Write-Host ""
        Write-Host "Alternative: In Google Drive for Desktop -> Preferences -> My Computer -> Add Folder," -ForegroundColor DarkGray
        Write-Host "select '$AlbumsFlacPath' directly to sync it in-place." -ForegroundColor DarkGray
        exit 1
    }
    $TargetSyncDir = Join-Path $DetectedRoot $FolderName
}

if (-not (Test-Path -LiteralPath $TargetSyncDir)) {
    New-Item -ItemType Directory -Path $TargetSyncDir -Force | Out-Null
}
$TargetSyncDir = (Resolve-Path -LiteralPath $TargetSyncDir).Path
Write-Host "Target Google Drive FLAC folder: $TargetSyncDir" -ForegroundColor Cyan

# Check if albums\flac already exists and migrate files if it's a normal folder
if (Test-Path -LiteralPath $AlbumsFlacPath) {
    $existingItem = Get-Item -LiteralPath $AlbumsFlacPath -Force
    $alreadyReparse = [bool]($existingItem.Attributes -band [IO.FileAttributes]::ReparsePoint)
    if ($alreadyReparse) {
        Write-Host "Removing previous junction at $AlbumsFlacPath ..." -ForegroundColor DarkGray
        cmd /c rmdir "$AlbumsFlacPath" | Out-Null
    } else {
        Write-Host "Syncing existing FLAC files from $AlbumsFlacPath -> $TargetSyncDir ..." -ForegroundColor Cyan
        $srcFiles = Get-ChildItem -LiteralPath $AlbumsFlacPath -Recurse -File
        foreach ($f in $srcFiles) {
            $rel = $f.FullName.Substring($AlbumsFlacPath.Length).TrimStart('\', '/')
            $dst = Join-Path $TargetSyncDir $rel
            $dstParent = Split-Path -Parent $dst
            if (-not (Test-Path -LiteralPath $dstParent)) {
                New-Item -ItemType Directory -Path $dstParent -Force | Out-Null
            }
            if ((-not (Test-Path -LiteralPath $dst)) -or ($f.LastWriteTimeUtc -gt (Get-Item -LiteralPath $dst).LastWriteTimeUtc)) {
                Copy-Item -LiteralPath $f.FullName -Destination $dst -Force
            }
        }
        if (-not $UseEnvOnly) {
            Remove-Item -LiteralPath $AlbumsFlacPath -Recurse -Force
        }
    }
}

if ($UseEnvOnly) {
    $envLine = "STUDIO_ALBUMS_FLAC_DIR=$TargetSyncDir"
    if (Test-Path -LiteralPath $EnvFilePath) {
        $lines = @(Get-Content -LiteralPath $EnvFilePath | Where-Object { $_ -notmatch "^STUDIO_ALBUMS_FLAC_DIR=" })
        $lines += $envLine
        Set-Content -LiteralPath $EnvFilePath -Value $lines -Encoding UTF8
    } else {
        Set-Content -LiteralPath $EnvFilePath -Value $envLine -Encoding UTF8
    }
    Write-Host "Saved STUDIO_ALBUMS_FLAC_DIR in $EnvFilePath" -ForegroundColor Green
} else {
    New-Item -ItemType Junction -Path $AlbumsFlacPath -Target $TargetSyncDir | Out-Null
    Write-Host "Linked Directory Junction:" -ForegroundColor Green
    Write-Host "  $AlbumsFlacPath  ==>  $TargetSyncDir" -ForegroundColor White
}

$count = @(Get-ChildItem -LiteralPath $TargetSyncDir -Recurse -Filter "*.flac" -ErrorAction SilentlyContinue).Count
Write-Host "Done! $count lossless FLAC tracks are now synced via Google Drive." -ForegroundColor Green
Write-Host "Tip: In Google Drive for Desktop, right-click '$FolderName' -> 'Available offline' for instant local playback." -ForegroundColor DarkCyan
