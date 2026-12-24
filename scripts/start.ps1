# Bridger MCP launcher for Windows (PowerShell 5.1+).
#
#   powershell -ExecutionPolicy Bypass -File scripts\start.ps1 --dir C:\path\to\project
#   powershell -ExecutionPolicy Bypass -File scripts\start.ps1 --dir C:\path\to\project --profile full --tunnel tailscale
#
# Python lookup order: repo .venv, $env:BRIDGER_PYTHON, py -3, python3, python.

$ErrorActionPreference = 'Stop'
$RepoRoot = Split-Path -Parent $PSScriptRoot

function Test-BridgerPython([string]$Exe, [string[]]$Pre) {
    $ErrorActionPreference = 'Continue'
    try {
        $out = & $Exe @Pre -c "import sys; print(1 if sys.version_info >= (3, 10) else 0)" 2>$null
        return ($LASTEXITCODE -eq 0 -and "$out".Trim() -eq '1')
    } catch {
        return $false
    }
}

$candidates = @()
$localVenv = Join-Path $RepoRoot '.venv\Scripts\python.exe'
if (Test-Path $localVenv) { $candidates += ,@($localVenv, @()) }
if ($env:BRIDGER_PYTHON) { $candidates += ,@($env:BRIDGER_PYTHON, @()) }
if (Get-Command py -ErrorAction SilentlyContinue) { $candidates += ,@('py', @('-3')) }
foreach ($name in @('python3', 'python')) {
    if (Get-Command $name -ErrorAction SilentlyContinue) { $candidates += ,@($name, @()) }
}

$python = $null
$pre = @()
foreach ($c in $candidates) {
    if (Test-BridgerPython $c[0] $c[1]) { $python = $c[0]; $pre = $c[1]; break }
}
if (-not $python) {
    Write-Host 'Bridger: Python 3.10+ not found. Create a .venv or set BRIDGER_PYTHON.'
    exit 1
}

$env:PYTHONPATH = if ($env:PYTHONPATH) { "$RepoRoot;$env:PYTHONPATH" } else { $RepoRoot }
& $python @pre -m bridger.cli @args
exit $LASTEXITCODE