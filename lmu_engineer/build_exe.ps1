# Builds PitWall.exe and puts it in this folder, next to the app's data.
# Run from anywhere:  powershell -ExecutionPolicy Bypass -File build_exe.ps1
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot
$py = Join-Path $PSScriptRoot "..\.venv\Scripts\python.exe"
& $py -m PyInstaller pitwall.spec --noconfirm --clean
if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed" }
Copy-Item "dist\PitWall.exe" "PitWall.exe" -Force
Remove-Item "build", "dist" -Recurse -Force
Write-Host "Built $(Join-Path $PSScriptRoot 'PitWall.exe')"
