# Launch PinkMen from PowerShell.

$ErrorActionPreference = "Stop"
$projectDir = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $projectDir

$python = Join-Path $projectDir "venv\Scripts\python.exe"
if (-not (Test-Path $python)) {
    throw "Virtual environment not found. Run: py -m venv venv"
}

& $python (Join-Path $projectDir "jarvis.py") @args
