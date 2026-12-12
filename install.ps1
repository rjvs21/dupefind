# dupefind installer for Windows (PowerShell 5.1 or newer). No admin rights needed.
#
#   .\install.ps1              install or update
#   .\install.ps1 -Uninstall   remove
#
# Without downloading first:
#   irm https://raw.githubusercontent.com/rjvs21/dupefind/HEAD/install.ps1 | iex

$Repo    = "rjvs21/dupefind"
$AppDir  = if ($env:DUPEFIND_HOME) { $env:DUPEFIND_HOME } else { Join-Path $env:LOCALAPPDATA "dupefind" }
$BinDir  = Join-Path $AppDir "bin"
$LibDir  = Join-Path $AppDir "lib"
$DoUninstall = $args -contains "-Uninstall"

function Get-UserPathParts {
    $p = [Environment]::GetEnvironmentVariable("Path", "User")
    if ($p) { return @($p.Split(";") | Where-Object { $_ }) }
    return @()
}

function Test-SameDir($a, $b) {
    return ($a.TrimEnd("\", "/") -ieq $b.TrimEnd("\", "/"))
}

function Find-Python {
    $ErrorActionPreference = "Continue"   # a failing probe must not abort the search
    $candidates = @(@("py", "-3"), @("python"), @("python3"))
    foreach ($c in $candidates) {
        $exe = $c[0]
        if (-not (Get-Command $exe -ErrorAction SilentlyContinue)) { continue }
        $extra = @()
        if ($c.Length -gt 1) { $extra = $c[1..($c.Length - 1)] }
        try {
            $out = & $exe @extra -c "import sys; print(sys.executable) if sys.version_info >= (3, 9) else sys.exit(1)" 2>$null
            if ($LASTEXITCODE -eq 0 -and $out) { return ($out | Select-Object -First 1).ToString().Trim() }
        } catch { }
    }
    return $null
}

function Uninstall-Dupefind {
    if (Test-Path (Join-Path $AppDir "entry.py")) { Remove-Item -Recurse -Force $AppDir }
    $parts = @(Get-UserPathParts)
    $kept = @($parts | Where-Object { -not (Test-SameDir $_ $BinDir) })
    if ($kept.Count -ne $parts.Count) {
        [Environment]::SetEnvironmentVariable("Path", ($kept -join ";"), "User")
    }
    Write-Host "dupefind has been removed."
}

function Install-Dupefind {
    $ErrorActionPreference = "Stop"
    $tmp = $null
    try {
        # Find the source: this folder, or download it.
        $here = $PSScriptRoot
        if (-not $here -or -not (Test-Path (Join-Path (Join-Path $here "src") "dupefind"))) {
            [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
            $tmp = Join-Path ([IO.Path]::GetTempPath()) ("dupefind-" + [guid]::NewGuid().ToString("N"))
            New-Item -ItemType Directory -Path $tmp | Out-Null
            $zip = Join-Path $tmp "dupefind.zip"
            $url = if ($env:DUPEFIND_SOURCE_URL) { $env:DUPEFIND_SOURCE_URL } else { "https://github.com/$Repo/archive/HEAD.zip" }
            Write-Host "Downloading dupefind..."
            Invoke-WebRequest -Uri $url -OutFile $zip -UseBasicParsing
            Expand-Archive -Path $zip -DestinationPath $tmp -Force
            $here = (Get-ChildItem -Path $tmp -Directory | Select-Object -First 1).FullName
        }
        $srcPkg = Join-Path (Join-Path $here "src") "dupefind"
        $srcEntry = Join-Path (Join-Path $here "installer") "dupefind_entry.py"
        if (-not (Test-Path $srcPkg)) { throw "Could not find the dupefind source files." }

        # Find Python 3.9+.
        $py = Find-Python
        if (-not $py) {
            throw "Python 3.9 or newer was not found. Install it from https://www.python.org/downloads/ and run this installer again."
        }

        # Install files.
        New-Item -ItemType Directory -Force -Path $BinDir, $LibDir | Out-Null
        $target = Join-Path $LibDir "dupefind"
        if (Test-Path $target) { Remove-Item -Recurse -Force $target }
        Copy-Item -Recurse -Path $srcPkg -Destination $target
        Get-ChildItem -Path $target -Recurse -Directory -Filter "__pycache__" -ErrorAction SilentlyContinue |
            Remove-Item -Recurse -Force -ErrorAction SilentlyContinue
        $entry = Join-Path $AppDir "entry.py"
        Copy-Item -Path $srcEntry -Destination $entry -Force

        # The command: dupefind.cmd
        $cmdFile = Join-Path $BinDir "dupefind.cmd"
        $lines = @("@echo off", "`"$py`" `"$entry`" %*")
        Set-Content -Path $cmdFile -Value $lines -Encoding ASCII

        # Make sure the folder is on the user PATH (no admin needed).
        $parts = @(Get-UserPathParts)
        $already = @($parts | Where-Object { Test-SameDir $_ $BinDir })
        $pathAdded = $false
        if ($already.Count -eq 0) {
            [Environment]::SetEnvironmentVariable("Path", ((@($parts) + $BinDir) -join ";"), "User")
            $pathAdded = $true
        }
        $sessionHas = @(($env:Path -split ";") | Where-Object { $_ -and (Test-SameDir $_ $BinDir) })
        if ($sessionHas.Count -eq 0) { $env:Path = "$env:Path;$BinDir" }

        # Verify.
        $version = (& $py $entry --version) | Select-Object -First 1
        if ($LASTEXITCODE -ne 0) { throw "Installed, but the test run failed." }

        Write-Host ""
        Write-Host "Installed $version"
        Write-Host ""
        if ($pathAdded) {
            Write-Host "Last step: close this window and open a new PowerShell or Command Prompt."
            Write-Host "Then run:  dupefind help"
        } else {
            Write-Host "Try it now:  dupefind help"
        }
        return $true
    }
    catch {
        Write-Host ""
        Write-Host "Error: $($_.Exception.Message)" -ForegroundColor Red
        return $false
    }
    finally {
        if ($tmp -and (Test-Path $tmp)) { Remove-Item -Recurse -Force $tmp -ErrorAction SilentlyContinue }
    }
}

if ($DoUninstall) {
    Uninstall-Dupefind
} else {
    $ok = @(Install-Dupefind)[-1]
    # Only set an exit code when run as a file; 'exit' would close a window when piped to iex.
    if (-not $ok -and $PSScriptRoot) { exit 1 }
}
