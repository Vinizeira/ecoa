<#
.SYNOPSIS  Builds the Ecoa Windows installer: icons -> PyInstaller -> Inno Setup.
.EXAMPLE   powershell -ExecutionPolicy Bypass -File packaging\build.ps1
Output: dist\installer\Ecoa-Setup-<version>.exe
#>
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

# Python: the project venv if present, otherwise whatever `python` is on PATH (CI).
$py = Join-Path $root '.venv\Scripts\python.exe'
if (-not (Test-Path $py)) { $py = (Get-Command python -ErrorAction Stop).Source }

function Find-Iscc {
    $candidates = @(
        (Get-Command ISCC.exe -ErrorAction SilentlyContinue).Source,
        "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe",
        "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe",
        "$env:ProgramFiles\Inno Setup 6\ISCC.exe"
    )
    $candidates | Where-Object { $_ -and (Test-Path $_) } | Select-Object -First 1
}

function Invoke-Step([string]$title, [scriptblock]$body) {
    Write-Host "`n==> $title" -ForegroundColor Cyan
    & $body
    if ($LASTEXITCODE -ne 0) { throw "Step failed: $title (exit code $LASTEXITCODE)" }
}

Invoke-Step 'Icons and wizard bitmaps' { & $py packaging\make_icons.py }

Invoke-Step 'PyInstaller (dist\Ecoa)' {
    & $py -m PyInstaller packaging\ecoa.spec --noconfirm --clean --distpath dist --workpath build\pyinstaller
}

$iscc = Find-Iscc
if (-not $iscc) {
    Write-Host "`n==> Inno Setup not found - installing with winget" -ForegroundColor Yellow
    winget install --id JRSoftware.InnoSetup -e --silent --accept-package-agreements --accept-source-agreements
    $iscc = Find-Iscc
    if (-not $iscc) { throw 'Inno Setup was installed but ISCC.exe was not found; open a new terminal and retry.' }
}

Invoke-Step "Inno Setup ($iscc)" { & $iscc packaging\ecoa.iss }

$setup = Get-ChildItem dist\installer\Ecoa-Setup-*.exe | Sort-Object LastWriteTime -Descending | Select-Object -First 1
Write-Host ("`nInstaller: {0}  ({1:N1} MB)" -f $setup.FullName, ($setup.Length / 1MB)) -ForegroundColor Green
