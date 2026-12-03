<#
.SYNOPSIS
  Start the Civic Records Index local workbench on http://127.0.0.1:8765/ (this computer only).

.DESCRIPTION
  Creates the repository virtual environment on first use, installs the pinned dependencies,
  then starts the workbench. Data (meetings, source PDFs, runs, reviews, exports) is stored under
  -DataRoot (default C:\CivicRecords\Workbench), never in the repository.

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File .\apps\workbench\start-workbench.ps1
.EXAMPLE
  .\apps\workbench\start-workbench.ps1 -DataRoot D:\CivicRecords -Port 8770 -NoBrowser
#>
[CmdletBinding()]
param(
    [string]$DataRoot = 'C:\CivicRecords',
    [ValidateRange(1024, 65535)][int]$Port = 8765,
    [switch]$NoBrowser,
    [switch]$SkipInstall
)
$ErrorActionPreference = 'Stop'
$repo = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
$venv = Join-Path $repo '.venv'
$python = Join-Path $venv 'Scripts\python.exe'

if (-not (Test-Path $python)) {
    Write-Host 'Creating virtual environment in' $venv
    $launcher = Get-Command py -ErrorAction SilentlyContinue
    if ($launcher) { & py -3 -m venv $venv } else { & python -m venv $venv }
    if ($LASTEXITCODE -ne 0) { throw 'Could not create the virtual environment (Python 3.11+ required).' }
}
if (-not $SkipInstall) {
    & $python -m pip install --disable-pip-version-check --quiet -r (Join-Path $repo 'requirements.txt') -r (Join-Path $repo 'apps\workbench\requirements.txt')
    if ($LASTEXITCODE -ne 0) { throw 'Dependency installation failed.' }
}
Remove-Item Env:FLASK_DEBUG -ErrorAction SilentlyContinue
$arguments = @('-m', 'apps.workbench', '--data-root', $DataRoot, '--port', "$Port")
if (-not $NoBrowser) { $arguments += '--open-browser' }
Push-Location $repo
try {
    & $python @arguments
} finally {
    Pop-Location
}
