# AUTOGOD installer for Windows. Run it again any time to update.
#   irm https://raw.githubusercontent.com/jackdavisonpowell-eng/autogod/main/install/install.ps1 | iex
# It installs into its own folder (%LOCALAPPDATA%\AUTOGOD) and adds one command, `autogod`, to your user PATH.
# Nothing else on your PC is touched. Uninstall: delete %LOCALAPPDATA%\AUTOGOD and remove its bin folder from PATH.
$ErrorActionPreference = "Stop"

$Repo = if ($env:AUTOGOD_REPO) { $env:AUTOGOD_REPO } else { "https://github.com/jackdavisonpowell-eng/autogod" }
$Ref  = if ($env:AUTOGOD_REF)  { $env:AUTOGOD_REF }  else { "v1.0.2" }
$Home_ = Join-Path $env:LOCALAPPDATA "AUTOGOD"
$Venv = Join-Path $Home_ "venv"
$Bin  = Join-Path $Home_ "bin"

function Say($m) { Write-Host $m -ForegroundColor Cyan }
function Die($m) { Write-Host "error: $m" -ForegroundColor Red; exit 1 }

$py = $null
foreach ($c in @("py -3.13", "py -3.12", "py -3.11", "py -3.10", "python")) {
    $parts = $c.Split(" ")
    try {
        & $parts[0] @($parts[1..9] | Where-Object { $_ }) -c "import sys; sys.exit(sys.version_info < (3, 10))" 2>$null
        if ($LASTEXITCODE -eq 0) { $py = $parts; break }
    } catch {}
}
if (-not $py) { Die "AUTOGOD needs Python 3.10 or newer. Get it from python.org (tick 'Add to PATH') or run: winget install Python.Python.3.12" }
if (-not (Get-Command git -ErrorAction SilentlyContinue)) { Die "git is needed. Run: winget install Git.Git   then open a new terminal and run this again." }

Say "AUTOGOD: installing into $Home_"
$vpy = Join-Path $Venv "Scripts\python.exe"
if (-not (Test-Path $vpy)) { & $py[0] @($py[1..9] | Where-Object { $_ }) -m venv $Venv }
& $vpy -m pip install --quiet --upgrade pip
& $vpy -m pip install --quiet --upgrade --force-reinstall --no-deps "git+$Repo@$Ref"
& $vpy -m pip install --quiet "git+$Repo@$Ref"
if ($LASTEXITCODE -ne 0) { Die "pip could not install AUTOGOD (see above)." }

New-Item -ItemType Directory -Force -Path $Bin | Out-Null
# A tiny launcher, so `autogod` works in any terminal without activating anything.
Set-Content -Path (Join-Path $Bin "autogod.cmd") -Encoding ASCII -Value "@echo off`r`n`"$vpy`" -m autogod_code %*"

$userPath = [Environment]::GetEnvironmentVariable("Path", "User")
if (-not (($userPath -split ";") -contains $Bin)) {
    [Environment]::SetEnvironmentVariable("Path", ($(if ($userPath) { "$userPath;" } else { "" }) + $Bin), "User")
    $env:Path = "$env:Path;$Bin"
    Say "Added $Bin to your PATH (new terminals pick it up)."
}

$ver = & $vpy -m autogod_code --version
Say "AUTOGOD $ver is installed. Open a folder in a terminal and type: autogod"
Say "First run writes %USERPROFILE%\.autogod\config.yaml. Point a seat at your model server (llama.cpp, Ollama, LM Studio...)."
