$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
$env:Path += ';' + [Environment]::GetEnvironmentVariable('Path', 'Machine') + ';' +
             [Environment]::GetEnvironmentVariable('Path', 'User')
$python = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $python)) {
    throw 'The host environment (.venv) has not been created. setup_windows.ps1 must finish successfully before starting the host. If setup reported MSI 1625, an installation was blocked; see the Windows setup troubleshooting in README.md.'
}
# One window: the host's log is inside it, so it starts without a console window
# (pythonw). Errors before the window opens are shown in a message box and kept in
# %LOCALAPPDATA%\DKRemote\host.log.
$pythonw = Join-Path $PSScriptRoot '.venv\Scripts\pythonw.exe'
if ((Test-Path -LiteralPath $pythonw) -and $env:DK_CONSOLE -ne '1') {
    Start-Process -FilePath $pythonw -ArgumentList 'remote_host.py' -WorkingDirectory $PSScriptRoot
    Write-Host 'DK Remote is starting in its own window (its log is inside it).'
} else {
    & $python remote_host.py
}
