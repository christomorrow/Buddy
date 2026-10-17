$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
$buddyPython = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $buddyPython)) {
    $buddyBasePython = Get-Command python -ErrorAction SilentlyContinue
    if (-not $buddyBasePython) { throw 'Install Python 3.11, 3.12, or 3.13, then run this launcher again.' }
    & $buddyBasePython.Source -m venv .venv
    if ($LASTEXITCODE -ne 0) { throw 'Could not create the Python environment.' }
}
& $buddyPython -c 'import PySide6, sounddevice, requests, numpy, faster_whisper, pywinauto, PIL' 2>$null
if ($LASTEXITCODE -ne 0) {
    & $buddyPython -m pip install --no-cache-dir -r requirements.txt
    if ($LASTEXITCODE -ne 0) { throw 'Dependency installation failed.' }
}
$buddyRuntimeExecutable = Join-Path $PSScriptRoot '.cache\runtime\ollama\ollama.exe'
if (-not (Test-Path -LiteralPath $buddyRuntimeExecutable)) {
    & $buddyPython (Join-Path $PSScriptRoot 'scripts\fetch_ollama_runtime.py')
    if ($LASTEXITCODE -ne 0) { throw 'Could not prepare the bundled local engine.' }
}
$buddyPythonWindowless = Join-Path $PSScriptRoot '.venv\Scripts\pythonw.exe'
Start-Process -FilePath $buddyPythonWindowless -ArgumentList @('-m', 'buddy.app') -WorkingDirectory $PSScriptRoot -WindowStyle Normal
