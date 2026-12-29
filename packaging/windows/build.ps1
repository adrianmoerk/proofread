# Build a standalone portable Windows proofread.exe using PyInstaller.
# Run from the repository root in PowerShell:
#   .\packaging\windows\build.ps1

$ErrorActionPreference = "Stop"

$Root = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
Set-Location $Root

if (-not (Test-Path ".venv-win")) {
    py -3.11 -m venv .venv-win
}

$Python = ".\.venv-win\Scripts\python.exe"
& $Python -m pip install --upgrade pip
& $Python -m pip install --upgrade pyinstaller
& $Python -m pip install --no-deps -e .

& $Python -m unittest discover -s tests -p "test_windows_app.py" -t .
& $Python -m PyInstaller --clean --noconfirm packaging\windows\proofread.spec

$Out = Join-Path $Root "dist\proofread.exe"
$Hash = (Get-FileHash $Out -Algorithm SHA256).Hash.ToLower()
"$Hash  proofread.exe" | Out-File -Encoding ascii "$Out.sha256"

Write-Host ""
Write-Host "Built: $Out"
Write-Host "SHA-256: $Hash"
