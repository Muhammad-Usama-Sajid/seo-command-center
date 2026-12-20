# SEO Command Center: install on this PC (run by "Install on this PC.cmd"; safe to run again).
# Everything goes in this folder (owner, 15 Dec 2026: "Everything must be on D for now and for future"):
#   runtime\python         the tool's own copy of Python 3.13
#   runtime\ms-playwright  the browser for screenshots, PDFs and speed tests
#   runtime\lighthouse     Lighthouse (speed tests)
#   runtime\tmp, runtime\cache   temporary files and download caches
#   data\                  your sites, reports, screenshots (was %LOCALAPPDATA%\SEOCommandCenter: moved here)
# 1. Python 3.13 (copied into runtime\python), Git and Node.js (via winget, only if missing)
# 2. the tool's own Python environment (engine\.venv) with the browser for screenshots and PDFs
# 3. Lighthouse for speed tests
# 4. your moved data and keys (the _move folder, if present; deleted afterwards)
# 5. Start-menu and desktop shortcuts, the nightly task, then the app opens

# -Test: everything except shortcuts, the nightly task and opening the app (for trying it out safely).
param([switch]$Test)
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$engine = Join-Path $root "engine"
$venvPy = Join-Path $engine ".venv\Scripts\python.exe"
$seo = Join-Path $engine ".venv\Scripts\seo.exe"
$runtime = Join-Path $root "runtime"
$toolPython = Join-Path $runtime "python\python.exe"
$dataDir = Join-Path $root "data"
$oldDataDir = Join-Path $env:LOCALAPPDATA "SEOCommandCenter"
# Downloads, caches and temporary files of this install stay in the tool's folder too.
foreach ($d in "tmp", "cache\pip", "cache\npm", "ms-playwright") { New-Item -ItemType Directory -Force -Path (Join-Path $runtime $d) | Out-Null }
$env:TEMP = Join-Path $runtime "tmp"; $env:TMP = $env:TEMP
$env:PIP_CACHE_DIR = Join-Path $runtime "cache\pip"
$env:PLAYWRIGHT_BROWSERS_PATH = Join-Path $runtime "ms-playwright"

function Step($text) { Write-Host ""; Write-Host "== $text" -ForegroundColor Cyan }
function Ok($text) { Write-Host "   OK  $text" -ForegroundColor Green }
function Have($cmd) { [bool](Get-Command $cmd -ErrorAction SilentlyContinue) }
function Refresh-Path {
  $env:Path = [Environment]::GetEnvironmentVariable("Path", "Machine") + ";" + [Environment]::GetEnvironmentVariable("Path", "User")
}
function Winget-Install($id, $name) {
  if (-not (Have winget)) {
    throw "winget is missing. Open the Microsoft Store, install or update 'App Installer', then run this again."
  }
  Write-Host "   Installing $name (a minute or two; Windows may ask for permission) ..."
  winget install --id $id -e --silent --accept-package-agreements --accept-source-agreements | Out-Host
  Refresh-Path
}
function Find-Python {
  if (Test-Path $toolPython) { return $toolPython }
  foreach ($p in @("$env:LOCALAPPDATA\Programs\Python\Python313\python.exe", "C:\Program Files\Python313\python.exe")) {
    if (Test-Path $p) { return $p }
  }
  if (Have py) {
    $p = & py -3.13 -c "import sys; print(sys.executable)" 2>$null
    if ($LASTEXITCODE -eq 0 -and $p) { return $p.Trim() }
  }
  return $null
}

Write-Host "SEO Command Center: installing on this PC" -ForegroundColor White
Write-Host "Folder: $root"
if ($root -match "OneDrive") {
  Write-Host "   Note: this folder is inside OneDrive. It works, but a folder outside OneDrive (for example D:\SEO-Command-Center) is faster and safer." -ForegroundColor Yellow
}
# Windows limits paths to 260 characters unless long paths are switched on; some files of the tool's browser
# package sit about 125 characters deep, so the folder itself must be short.
$long = (Get-ItemProperty "HKLM:\SYSTEM\CurrentControlSet\Control\FileSystem" -ErrorAction SilentlyContinue).LongPathsEnabled -eq 1
if (-not $long -and $root.Length -gt 110) {
  throw "This folder's path is too long for Windows ($($root.Length) characters). Move the SEO-Command-Center folder to a short path such as D:\SEO-Command-Center and double-click 'Install on this PC' again."
}
# Files from a downloaded zip are marked "from the internet"; unblock them so Windows runs them quietly.
Get-ChildItem -Path $root -Recurse -File -ErrorAction SilentlyContinue | Unblock-File -ErrorAction SilentlyContinue

Step "1/6 Python 3.13"
$python = Find-Python
if (-not $python) { Winget-Install "Python.Python.3.13" "Python 3.13"; $python = Find-Python }
if (-not $python) { throw "Python 3.13 could not be installed. Install it from python.org (3.13, 64-bit), then run this again." }
if ($python -ne $toolPython) {
  # The tool runs on its own copy of Python inside its folder, not on the one Windows installed under C:\Users.
  $from = Split-Path -Parent $python
  Write-Host "   Copying Python from $from into $runtime\python ..."
  & robocopy $from (Join-Path $runtime "python") /E /NFL /NDL /NJH /NJS /NP /XD __pycache__ | Out-Null
  if ($LASTEXITCODE -ge 8) { throw "Copying Python into $runtime\python failed (robocopy code $LASTEXITCODE)." }
  $python = $toolPython
}
Ok ((& $python --version) + " in $runtime\python")

Step "2/6 Git and Node.js"
if (-not (Have git)) { Winget-Install "Git.Git" "Git" }
if (-not (Have git)) { $env:Path += ";C:\Program Files\Git\cmd" }
if (-not (Have git)) { throw "Git could not be installed. Install it from git-scm.com, then run this again." }
Ok (git --version)
if (-not (Have node)) { Winget-Install "OpenJS.NodeJS.LTS" "Node.js" }
if (-not (Have node)) { $env:Path += ";C:\Program Files\nodejs" }
if (Have node) { Ok ("Node.js " + (node --version)) } else { Write-Host "   Node.js is missing: speed tests (Lighthouse) will not work until it is installed." -ForegroundColor Yellow }

Step "3/6 The tool and its browser"
# A .venv copied from another PC points to that PC's Python and cannot run here: rebuild it.
# A .venv made from a Python outside runtime\python (for example C:\Users\...\Python313) is rebuilt too.
$venvDir = Join-Path $engine ".venv"
if (Test-Path $venvPy) {
  $venvWorks = $false
  try { & $venvPy -c "import sys" 2>$null; $venvWorks = ($LASTEXITCODE -eq 0) } catch { $venvWorks = $false }
  $cfg = Join-Path $venvDir "pyvenv.cfg"
  $home_ = if (Test-Path $cfg) { ((Get-Content $cfg | Where-Object { $_ -match '^home\s*=' }) -replace '^home\s*=\s*', '').Trim() } else { "" }
  $onToolPython = ($home_ -eq (Split-Path -Parent $toolPython))
  if (-not $venvWorks -or -not $onToolPython) {
    if (-not $venvWorks) { Write-Host "   The tool's Python environment was made on another PC. Rebuilding it ..." }
    else { Write-Host "   The tool's Python environment uses Python from $home_. Rebuilding it on $runtime\python ..." }
    # The app and the nightly run lock files in .venv while they run: close them first.
    Get-CimInstance Win32_Process -ErrorAction SilentlyContinue |
      Where-Object { $_.ExecutablePath -and $_.ExecutablePath.StartsWith($venvDir, [StringComparison]::OrdinalIgnoreCase) -or
                     ($_.CommandLine -and $_.CommandLine -like "*$venvDir*") } |
      ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
    Start-Sleep -Seconds 2
    Remove-Item -Recurse -Force $venvDir
  }
}
if (-not (Test-Path $venvPy)) { & $python -m venv $venvDir }
& $venvPy -m pip install --quiet --upgrade pip
& $venvPy -m pip install --quiet -e "$engine[render,ai]"
if ($LASTEXITCODE -ne 0) { throw "Installing the tool's Python packages failed (see above)." }
& $venvPy -m playwright install chromium
if ($LASTEXITCODE -ne 0) { throw "Downloading the browser for screenshots and PDFs failed (see above)." }
Ok "installed in $engine\.venv"

Step "4/6 Lighthouse (speed tests)"
$lh = Join-Path $runtime "lighthouse"
if (Test-Path (Join-Path $lh "node_modules\lighthouse\cli\index.js")) { Ok "already installed" }
elseif (Have npm) {
  New-Item -ItemType Directory -Force -Path $lh | Out-Null
  & npm.cmd install --prefix $lh --cache (Join-Path $runtime "cache\npm") --no-fund --no-audit lighthouse@13 | Out-Host
  if ($LASTEXITCODE -eq 0) { Ok "installed in $lh" } else { Write-Host "   Lighthouse could not be installed; speed tests will wait for it." -ForegroundColor Yellow }
} else { Write-Host "   Skipped (no Node.js)." -ForegroundColor Yellow }

Step "5/6 Your sites, reports and keys"
# Data from before 15 Dec 2026 lived in %LOCALAPPDATA%\SEOCommandCenter: move it into the tool's data folder.
if (Test-Path (Join-Path $oldDataDir "scc.db")) {
  if (Test-Path (Join-Path $dataDir "scc.db")) {
    Write-Host "   Old data is still in $oldDataDir, but $dataDir already has a database: nothing moved. Check both." -ForegroundColor Yellow
  } else {
    Write-Host "   Moving your data from $oldDataDir to $dataDir ..."
    New-Item -ItemType Directory -Force -Path $dataDir | Out-Null
    & robocopy $oldDataDir $dataDir /E /MOVE /NFL /NDL /NJH /NJS /NP | Out-Null
    if ($LASTEXITCODE -ge 8) { throw "Moving the data to $dataDir failed (robocopy code $LASTEXITCODE). Nothing was deleted." }
    Ok "data moved to $dataDir"
  }
}
$move = Join-Path $root "_move"
if (Test-Path (Join-Path $move "data\scc.db")) {
  & $seo move restore $move
  if ($LASTEXITCODE -ne 0) {
    $answer = Read-Host "   This PC already has SEO Command Center data. Replace it with the moved data? (it is backed up first) [y/N]"
    if ($answer -match "^[yY]") { & $seo move restore $move --replace } else { Write-Host "   Kept the data already on this PC; the moved data is still in $move." }
  }
} else { Ok "nothing to restore (no _move folder): starting fresh" }

Step "6/6 Shortcuts and the nightly check"
if ($Test) { Ok "skipped (test run)" } else {
  & $seo app --install
  & $seo jobs install --yes
  Ok "Start menu and desktop: 'SEO Command Center'"
}

Write-Host ""
Write-Host "Done. The app is opening." -ForegroundColor Green
Write-Host "Still to do by hand, only if you use them:"
Write-Host "  - Claude Code for 'Fix' and the design review: install VS Code, add the Claude Code extension and sign in."
Write-Host "  - Google Search Console: Setup screen, 'Sign in with Google' (a sign-in cannot be moved between PCs)."
Write-Host "  - Coded sites: connect each site's code folder again in Setup (the app lists them)."
if (-not $Test) { Start-Process -FilePath $seo -ArgumentList "app" -WindowStyle Hidden }
