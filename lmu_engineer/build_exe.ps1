# Builds PitWall.exe and puts it in this folder, next to the app's data.
# Run from anywhere:  powershell -ExecutionPolicy Bypass -File build_exe.ps1
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot
$py = Join-Path $PSScriptRoot "..\.venv\Scripts\python.exe"
# PyInstaller logs to stderr. When the script's output is redirected, Windows PowerShell turns each of
# those lines into an error record, which "Stop" would treat as a failure: let them through and judge
# the build by its exit code instead.
$ErrorActionPreference = "Continue"
& $py -m PyInstaller pitwall.spec --noconfirm --clean 2>&1 | ForEach-Object { "$_" }
$code = $LASTEXITCODE
$ErrorActionPreference = "Stop"
if ($code -ne 0) { throw "PyInstaller failed (exit $code)" }
Copy-Item "dist\PitWall.exe" "PitWall.exe" -Force
Remove-Item "build", "dist" -Recurse -Force
Write-Host "Built $(Join-Path $PSScriptRoot 'PitWall.exe')"
