# Bridger MCP launcher for Windows (PowerShell 5.1+).
#
#   powershell -ExecutionPolicy Bypass -File scripts\start.ps1 --dir C:\path\to\project
#   powershell -ExecutionPolicy Bypass -File scripts\start.ps1 --dir C:\path\to\project --profile full --tunnel tailscale
#
# Startup behavior:
#   1. Uses repo .venv\Scripts\python.exe if present (auto-installs requirements.txt if needed).
#   2. Otherwise uses $env:BRIDGER_PYTHON if it is Python 3.10+ with dependencies already installed.
#   3. Otherwise finds a native Windows CPython 3.10+ (skipping Microsoft Store stubs and
#      MSYS2/MinGW Python), creates .venv, installs requirements.txt, and launches Bridger.
#   Set $env:BRIDGER_NO_AUTO_SETUP = '1' to disable automatic .venv creation / pip install.

$ErrorActionPreference = 'Stop'
$RepoRoot = Split-Path -Parent $PSScriptRoot
$VenvDir = Join-Path $RepoRoot '.venv'
$LocalVenvPy = Join-Path $VenvDir 'Scripts\python.exe'
$ReqFile = Join-Path $RepoRoot 'requirements.txt'
$AutoSetup = ($env:BRIDGER_NO_AUTO_SETUP -ne '1')

function Test-BridgerPython {
    param(
        [string]$Exe,
        [string[]]$Pre = @(),
        [switch]$RequireNative,
        [switch]$RequireDeps
    )
    if (-not $Exe) { return $false }
    if ($Exe -match '(?i)\\WindowsApps\\') { return $false }
    $prevPref = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        if ($RequireDeps) {
            $code = "import sys, mcp, uvicorn, pydantic; print(1 if sys.version_info >= (3, 10) else 0)"
        } elseif ($RequireNative) {
            $code = "import os, sys; v = sys.version.lower(); p = sys.executable.lower(); ok = (sys.version_info >= (3, 10) and os.name == 'nt' and 'msc' in v and '\\msys' not in p and '\\mingw' not in p and '\\cygwin' not in p and '\\windowsapps\\' not in p); print(1 if ok else 0)"
        } else {
            $code = "import sys; print(1 if sys.version_info >= (3, 10) else 0)"
        }
        $out = & $Exe @Pre -c $code 2>$null
        return ($LASTEXITCODE -eq 0 -and "$out".Trim() -eq '1')
    } catch {
        return $false
    } finally {
        $ErrorActionPreference = $prevPref
    }
}

function Find-NativeWindowsPython {
    $candidates = @()

    if ($env:BRIDGER_PYTHON) {
        $candidates += ,@($env:BRIDGER_PYTHON, @())
    }

    if (Get-Command py -ErrorAction SilentlyContinue) {
        foreach ($ver in @('-3.12', '-3.11', '-3.13', '-3.10', '-3')) {
            $candidates += ,@('py', @($ver))
        }
    }

    # PEP 514 Windows Registry (catches official installs in custom drives/paths)
    $regExes = @()
    foreach ($regRoot in @('HKCU:\Software\Python\PythonCore', 'HKLM:\Software\Python\PythonCore', 'HKLM:\Software\WOW6432Node\Python\PythonCore')) {
        if (Test-Path $regRoot) {
            Get-ChildItem -Path $regRoot -ErrorAction SilentlyContinue | ForEach-Object {
                $verTag = $_.PSChildName
                $ip = Join-Path $_.PSPath 'InstallPath'
                if (Test-Path $ip) {
                    $props = Get-ItemProperty -Path $ip -ErrorAction SilentlyContinue
                    $exe = $props.ExecutablePath
                    if (-not $exe -and $props.'(default)') {
                        $exe = Join-Path $props.'(default)' 'python.exe'
                    }
                    if ($exe -and (Test-Path $exe)) {
                        $regExes += [PSCustomObject]@{ Tag = $verTag; Exe = $exe }
                    }
                }
            }
        }
    }
    foreach ($prefVer in @('3.12', '3.11', '3.13', '3.10')) {
        foreach ($item in ($regExes | Where-Object { $_.Tag -like "$prefVer*" })) {
            $candidates += ,@($item.Exe, @())
        }
    }
    foreach ($item in ($regExes | Sort-Object Tag -Descending)) {
        $candidates += ,@($item.Exe, @())
    }

    # Standard Windows install folders
    $stdDirs = @()
    foreach ($base in @("$env:LOCALAPPDATA\Programs\Python", "$env:ProgramFiles", 'C:\')) {
        if ($base -and (Test-Path $base)) {
            $found = Get-ChildItem -Path $base -Directory -Filter 'Python3*' -ErrorAction SilentlyContinue
            if ($found) { $stdDirs += $found }
        }
    }
    $prefOrder = @('Python312', 'Python311', 'Python313', 'Python310')
    $orderedDirs = @()
    foreach ($pName in $prefOrder) {
        $orderedDirs += ($stdDirs | Where-Object { $_.Name -ieq $pName })
    }
    $orderedDirs += ($stdDirs | Where-Object { $prefOrder -notcontains $_.Name } | Sort-Object Name -Descending)
    foreach ($d in $orderedDirs) {
        $exe = Join-Path $d.FullName 'python.exe'
        if (Test-Path $exe) {
            $candidates += ,@($exe, @())
        }
    }

    # uv-managed CPython builds (%APPDATA%\uv\python\cpython-3.*)
    $uvBase = if ($env:APPDATA) { Join-Path $env:APPDATA 'uv\python' } else { '' }
    if ($uvBase -and (Test-Path $uvBase)) {
        $uvDirs = Get-ChildItem -Path $uvBase -Directory -Filter 'cpython-3.*-windows-*' -ErrorAction SilentlyContinue
        foreach ($prefVer in @('cpython-3.12.', 'cpython-3.11.', 'cpython-3.13.', 'cpython-3.10.')) {
            foreach ($d in ($uvDirs | Where-Object { $_.Name -like "$prefVer*" } | Sort-Object Name -Descending)) {
                $exe = Join-Path $d.FullName 'python.exe'
                if (Test-Path $exe) { $candidates += ,@($exe, @()) }
            }
        }
        foreach ($d in ($uvDirs | Sort-Object Name -Descending)) {
            $exe = Join-Path $d.FullName 'python.exe'
            if (Test-Path $exe) { $candidates += ,@($exe, @()) }
        }
    }

    foreach ($name in @('python3', 'python')) {
        $cmds = Get-Command $name -All -ErrorAction SilentlyContinue
        foreach ($cmd in $cmds) {
            if ($cmd.Source -and ($cmd.Source -notmatch '(?i)\\WindowsApps\\')) {
                $candidates += ,@($cmd.Source, @())
            }
        }
    }

    $seen = @{}
    foreach ($c in $candidates) {
        $key = "$($c[0])|$($c[1] -join ' ')"
        if ($seen.ContainsKey($key)) { continue }
        $seen[$key] = $true
        if (Test-BridgerPython -Exe $c[0] -Pre $c[1] -RequireNative) {
            return ,$c
        }
    }
    return $null
}

$python = $null
$pre = @()

# 1. Existing repo .venv
if (Test-Path $LocalVenvPy) {
    if (Test-BridgerPython -Exe $LocalVenvPy -RequireDeps) {
        $python = $LocalVenvPy
    } elseif (Test-BridgerPython -Exe $LocalVenvPy) {
        if ($AutoSetup -and (Test-Path $ReqFile)) {
            Write-Host '[Bridger] Installing dependencies into .venv...'
            & $LocalVenvPy -m pip install -r $ReqFile
            if ($LASTEXITCODE -ne 0) {
                Write-Host '[Bridger] pip install failed. Fix the error above and retry.' -ForegroundColor Red
                exit $LASTEXITCODE
            }
            $python = $LocalVenvPy
        } else {
            Write-Host 'Bridger: dependencies are missing in .venv. Run: .\.venv\Scripts\python.exe -m pip install -r requirements.txt' -ForegroundColor Red
            exit 1
        }
    }
}

# 2. Explicit $env:BRIDGER_PYTHON that already has Bridger dependencies installed
if (-not $python -and $env:BRIDGER_PYTHON) {
    if (Test-BridgerPython -Exe $env:BRIDGER_PYTHON -RequireDeps) {
        $python = $env:BRIDGER_PYTHON
    }
}

# 3. First-time bootstrap: find native Windows Python 3.10+, create .venv, install requirements.txt
if (-not $python) {
    $native = Find-NativeWindowsPython
    if (-not $native) {
        Write-Host 'Bridger: Native Windows Python 3.10-3.13 was not found.' -ForegroundColor Red
        Write-Host '  Note: Microsoft Store stubs (WindowsApps) and MSYS2/MinGW Python are skipped because they break Windows .venv/wheels.' -ForegroundColor Yellow
        Write-Host '  Install official Windows Python 3.11 or 3.12, or set $env:BRIDGER_PYTHON to your python.exe.' -ForegroundColor Yellow
        exit 1
    }

    if (-not $AutoSetup) {
        if (Test-BridgerPython -Exe $native[0] -Pre $native[1] -RequireDeps) {
            $python = $native[0]
            $pre = $native[1]
        } else {
            Write-Host 'Bridger: .venv is not set up and BRIDGER_NO_AUTO_SETUP=1.' -ForegroundColor Red
            $hintCmd = if ($native[1].Count -gt 0) { "& `"$($native[0])`" $($native[1] -join ' ') -m venv .venv" } else { "& `"$($native[0])`" -m venv .venv" }
            Write-Host "  Run: $hintCmd" -ForegroundColor Yellow
            Write-Host '       .\.venv\Scripts\python.exe -m pip install -r requirements.txt' -ForegroundColor Yellow
            exit 1
        }
    } else {
        if ((Test-Path $VenvDir) -and -not (Test-Path $LocalVenvPy)) {
            Write-Host '[Bridger] Existing .venv is incomplete or was created by MSYS2/Unix Python. Recreating with native Windows Python...' -ForegroundColor Yellow
            Remove-Item -Recurse -Force $VenvDir
        }
        $baseLabel = if ($native[1].Count -gt 0) { "$($native[0]) $($native[1] -join ' ')" } else { $native[0] }
        Write-Host "[Bridger] First-time setup: creating .venv using $baseLabel..."
        & $native[0] @($native[1]) -m venv $VenvDir
        if ($LASTEXITCODE -ne 0 -or -not (Test-Path $LocalVenvPy)) {
            Write-Host '[Bridger] Failed to create .venv. Verify your Windows Python installation or set $env:BRIDGER_PYTHON.' -ForegroundColor Red
            exit 1
        }
        if (Test-Path $ReqFile) {
            Write-Host '[Bridger] Installing dependencies from requirements.txt...'
            & $LocalVenvPy -m pip install -r $ReqFile
            if ($LASTEXITCODE -ne 0) {
                Write-Host '[Bridger] pip install failed. Fix the error above and retry.' -ForegroundColor Red
                exit $LASTEXITCODE
            }
        }
        $python = $LocalVenvPy
    }
}

$env:PYTHONPATH = if ($env:PYTHONPATH) { "$RepoRoot;$env:PYTHONPATH" } else { $RepoRoot }
& $python @pre -m bridger.cli @args
exit $LASTEXITCODE
