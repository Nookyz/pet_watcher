
$ErrorActionPreference = "Stop"

$Root = Split-Path -Parent $PSScriptRoot

Write-Host "`n=== Pet Watcher: Format Check ===" -ForegroundColor Cyan

# Backend
Write-Host "`n[1/5] Checking Backend..." -ForegroundColor Yellow
Push-Location "$Root/backend"
try {
    black --check .
    if ($LASTEXITCODE -ne 0) {
        throw "Backend formatting check failed!"
    }
}
finally {
    Pop-Location
}

# AI Worker
Write-Host "`n[2/5] Checking AI Worker..." -ForegroundColor Yellow
Push-Location "$Root/ai-worker"
try {
    black --check .
    if ($LASTEXITCODE -ne 0) {
        throw "AI Worker formatting check failed!"
    }
}
finally {
    Pop-Location
}

# Ingest
Write-Host "`n[3/5] Checking Ingest..." -ForegroundColor Yellow
Push-Location "$Root/ingest"
try {
    black --check .
    if ($LASTEXITCODE -ne 0) {
        throw "Ingest formatting check failed!"
    }
}
finally {
    Pop-Location
}

# Frontend
Write-Host "`n[4/5] Checking Frontend..." -ForegroundColor Yellow
Push-Location "$Root/frontend"
try {
    npx prettier --check .
    if ($LASTEXITCODE -ne 0) {
        throw "Frontend formatting check failed!"
    }
}
finally {
    Pop-Location
}

# Firmware
Write-Host "`n[5/5] Checking Firmware..." -ForegroundColor Yellow
Push-Location "$Root/firmware"
try {
    $files = Get-ChildItem -Recurse -File -Include *.cpp,*.hpp,*.h,*.cc,*.c

    if ($files.Count -gt 0) {
        clang-format --dry-run --Werror $files.FullName
        if ($LASTEXITCODE -ne 0) {
            throw "Firmware formatting check failed!"
        }
    }
}
finally {
    Pop-Location
}

Write-Host "`nAll formatting checks passed!" -ForegroundColor Green
