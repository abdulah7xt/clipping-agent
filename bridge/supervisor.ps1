param(
    [Parameter(Position = 0)]
    [ValidateSet('start', 'status', 'stop')]
    [string]$Action = 'start',
    [switch]$Selftest,
    [double]$MaxHours = 8
)

$ErrorActionPreference = 'Stop'
$root = Split-Path $PSScriptRoot -Parent
$python = Join-Path $root '.venv\Scripts\python.exe'
if (-not (Test-Path $python)) {
    Write-Error "Python venv not found: $python"
    exit 1
}

$cliArgs = @($Action, '--max-hours', $MaxHours)
if ($Selftest) { $cliArgs += '--selftest' }

& $python (Join-Path $PSScriptRoot 'supervisor.py') @cliArgs
exit $LASTEXITCODE
