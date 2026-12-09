# Builds "Virtual Pit Wall.exe" and puts it in the lmu_engineer folder (its data goes in userdata\ beside it).
# Run from anywhere:  powershell -ExecutionPolicy Bypass -File packaging\build_exe.ps1
$ErrorActionPreference = "Stop"
$root = Split-Path $PSScriptRoot -Parent
Set-Location $root
$py = Join-Path $root "..\.venv\Scripts\python.exe"
$work = Join-Path $PSScriptRoot "build"
$dist = Join-Path $PSScriptRoot "dist"
# PyInstaller logs to stderr. When the script's output is redirected, Windows PowerShell turns each of
# those lines into an error record, which "Stop" would treat as a failure: let them through and judge
# the build by its exit code instead.
$ErrorActionPreference = "Continue"
& $py -m PyInstaller (Join-Path $PSScriptRoot "pitwall.spec") --noconfirm --clean --workpath $work --distpath $dist 2>&1 |
    ForEach-Object { "$_" }
$code = $LASTEXITCODE
$ErrorActionPreference = "Stop"
if ($code -ne 0) { throw "PyInstaller failed (exit $code)" }
Copy-Item (Join-Path $dist "Virtual Pit Wall.exe") (Join-Path $root "Virtual Pit Wall.exe") -Force
Remove-Item $work, $dist -Recurse -Force
Write-Host "Built $(Join-Path $root 'Virtual Pit Wall.exe')"
