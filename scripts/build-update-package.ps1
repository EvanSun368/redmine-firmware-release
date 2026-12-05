param(
    [string]$OutputDir = "",
    [switch]$SkipFrontendBuild
)

$ErrorActionPreference = "Stop"
$Root = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$VersionFile = Join-Path $Root "release_tool\version.py"

if (-not (Test-Path $VersionFile)) {
    throw "Cannot find $VersionFile"
}

$versionText = Get-Content -Path $VersionFile -Raw -Encoding utf8
if ($versionText -match 'APP_VERSION\s*=\s*["'']([^"'']+)["'']') {
    $appVersion = $Matches[1].Trim()
} else {
    throw "Failed to parse APP_VERSION from $VersionFile"
}

if (-not $SkipFrontendBuild) {
    $npm = Get-Command npm -ErrorAction SilentlyContinue
    if (-not $npm) {
        throw "npm not found. Install Node.js or rerun with -SkipFrontendBuild if frontend\dist is already built."
    }
    Write-Host "Building frontend..."
    Push-Location (Join-Path $Root "frontend")
    try {
        npm run build
        if ($LASTEXITCODE -ne 0) {
            throw "Frontend build failed with exit code $LASTEXITCODE"
        }
    } finally {
        Pop-Location
    }
}

$DistIndex = Join-Path $Root "frontend\dist\index.html"
if (-not (Test-Path $DistIndex)) {
    throw "frontend\dist\index.html not found. Build frontend first or omit -SkipFrontendBuild."
}

if (-not $OutputDir) {
    $OutputDir = Join-Path $Root "dist"
}
if (-not (Test-Path $OutputDir)) {
    New-Item -ItemType Directory -Path $OutputDir | Out-Null
}

$safeVersion = ($appVersion -replace '[^A-Za-z0-9._-]', '_')
$zipPath = Join-Path $OutputDir ("redmine-release-tool-v" + $safeVersion + ".zip")
if (Test-Path $zipPath) {
    Remove-Item -Path $zipPath -Force
}

$stagingDir = Join-Path ([System.IO.Path]::GetTempPath()) ("release-tool-pkg-" + [System.Guid]::NewGuid().ToString("N"))
New-Item -ItemType Directory -Path $stagingDir | Out-Null

try {
    foreach ($file in @("main.py", "requirements.txt", "README.md", "run.bat")) {
        $src = Join-Path $Root $file
        if (Test-Path $src) {
            Copy-Item -Path $src -Destination (Join-Path $stagingDir $file)
        }
    }

    foreach ($dir in @("release_tool", "frontend\dist", "scripts", "docs")) {
        $srcDir = Join-Path $Root $dir
        if (-not (Test-Path $srcDir)) {
            continue
        }
        $files = Get-ChildItem -Path $srcDir -Recurse -File | Where-Object {
            $_.FullName -notmatch '\\__pycache__\\' -and
            $_.Extension -notin @(".pyc", ".pyo") -and
            $_.FullName -ne (Join-Path $Root "scripts\production.env")
        }
        foreach ($item in $files) {
            $rel = $item.FullName.Substring($Root.Length + 1)
            $dst = Join-Path $stagingDir $rel
            $dstParent = Split-Path -Path $dst -Parent
            if (-not (Test-Path $dstParent)) {
                New-Item -ItemType Directory -Path $dstParent -Force | Out-Null
            }
            Copy-Item -Path $item.FullName -Destination $dst
        }
    }

    Compress-Archive -Path (Join-Path $stagingDir "*") -DestinationPath $zipPath -CompressionLevel Optimal
    Write-Host "Update package created: $zipPath"
} finally {
    if (Test-Path $stagingDir) {
        Remove-Item -Path $stagingDir -Recurse -Force
    }
}
