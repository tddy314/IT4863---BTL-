param([int]$Port = 8080)
$ErrorActionPreference = "Stop"
Push-Location $PSScriptRoot
try {
    $pythonExe = if (Test-Path -LiteralPath ".venv\Scripts\python.exe") { ".venv\Scripts\python.exe" } else { "python" }
    & $pythonExe scripts/app.py serve --port $Port
    if ($LASTEXITCODE -ne 0) { throw "Khong the khoi dong. Xem README.md de cai dat va tao chi muc." }
} finally {
    Pop-Location
}
