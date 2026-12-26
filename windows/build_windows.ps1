param(
    [string]$Version = "",
    [string]$ReleaseNotes = ""
)

$ErrorActionPreference = "Stop"

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$RepoRoot = (Resolve-Path (Join-Path $ScriptDir "..")).Path

if ([string]::IsNullOrWhiteSpace($Version)) {
    $VersionFile = Join-Path $RepoRoot "VERSION"
    if (Test-Path $VersionFile) {
        $Version = (Get-Content $VersionFile -Raw -Encoding UTF8).Trim()
    } else {
        $Version = "1.1.1"
    }
}
$Version = $Version.TrimStart("v", "V")

Write-Host "=== Build Suivi AV-PER v$Version ==="

$BuildDir = Join-Path $RepoRoot "build"
$DistDir = Join-Path $RepoRoot "dist"
$PythonDlDir = Join-Path $BuildDir "python-dl"
$StageDir = Join-Path $BuildDir "stage"
$StagePython = Join-Path $StageDir "python"
$StageApp = Join-Path $StageDir "app"

if (Test-Path $BuildDir) { Remove-Item -Recurse -Force $BuildDir }
if (Test-Path $DistDir) { Remove-Item -Recurse -Force $DistDir }
New-Item -ItemType Directory -Force -Path $PythonDlDir, $StageDir, $StageApp, $DistDir | Out-Null

# 1. Installer Python 3.12 autonome et relocatable via uv
Write-Host "-> Installation de Python 3.12 via uv..."
& uv python install 3.12 --install-dir $PythonDlDir
if ($LASTEXITCODE -ne 0) { throw "uv python install a échoué." }

$InstalledPythonDirs = @(Get-ChildItem -Path $PythonDlDir -Directory | Where-Object {
    (-not $_.Attributes.HasFlag([System.IO.FileAttributes]::ReparsePoint)) -and
    (Test-Path (Join-Path $_.FullName "python.exe"))
})
if ($InstalledPythonDirs.Count -eq 0) {
    $InstalledPythonDirs = @(Get-ChildItem -Path $PythonDlDir -Directory | Where-Object {
        Test-Path (Join-Path $_.FullName "python.exe")
    })
}
if ($InstalledPythonDirs.Count -eq 0) {
    throw "Aucun répertoire Python valide trouvé sous $PythonDlDir."
}
$SelectedPythonDir = $InstalledPythonDirs | Sort-Object Name -Descending | Select-Object -First 1
Write-Host "-> Python sélectionné : $($SelectedPythonDir.FullName)"
Copy-Item -Path $SelectedPythonDir.FullName -Destination $StagePython -Recurse -Force

$PythonExe = Join-Path $StagePython "python.exe"
if (-not (Test-Path $PythonExe)) { throw "python.exe introuvable dans $StagePython" }

# 2. Installer les dépendances directement dans le Python embarqué (sans .venv)
Write-Host "-> Installation des dépendances Python..."
$ReqFile = Join-Path $RepoRoot "requirements.txt"
& uv pip install --system --break-system-packages --python $PythonExe -r $ReqFile
if ($LASTEXITCODE -ne 0) { throw "uv pip install a échoué." }

# 3. Nettoyer les fichiers de test volumineux dans le Python embarqué
Write-Host "-> Nettoyage du runtime Python..."
foreach ($RelPath in @("Lib\test", "Lib\idlelib", "Lib\ensurepip", "Lib\tkinter\test")) {
    $Target = Join-Path $StagePython $RelPath
    if (Test-Path $Target) { Remove-Item -Recurse -Force $Target }
}
Get-ChildItem -Path $StagePython -Recurse -Filter "*.pdb" -File -ErrorAction SilentlyContinue | Remove-Item -Force -ErrorAction SilentlyContinue

# 4. Copier les fichiers applicatifs propres dans build/stage/app
Write-Host "-> Copie des fichiers de l'application..."
Get-ChildItem -Path $RepoRoot -Filter "*.py" -File | Where-Object { $_.Name -notlike "test_*.py" } | ForEach-Object {
    Copy-Item -Path $_.FullName -Destination $StageApp -Force
}
Copy-Item -Path (Join-Path $RepoRoot "VERSION") -Destination $StageApp -Force
Copy-Item -Path (Join-Path $RepoRoot "Calibri*.ttf") -Destination $StageApp -Force
$UserGuidePdf = Join-Path $RepoRoot "Mode_Emploi_Suivi_AV_PER.pdf"
if (Test-Path $UserGuidePdf) { Copy-Item -Path $UserGuidePdf -Destination $StageApp -Force }

$StageViews = Join-Path $StageApp "views"
New-Item -ItemType Directory -Force -Path $StageViews | Out-Null
Get-ChildItem -Path (Join-Path $RepoRoot "views") -Filter "*.py" -File | Copy-Item -Destination $StageViews -Force

$StageStreamlit = Join-Path $StageApp ".streamlit"
New-Item -ItemType Directory -Force -Path $StageStreamlit | Out-Null
Copy-Item -Path (Join-Path $RepoRoot ".streamlit\config.toml") -Destination $StageStreamlit -Force

Copy-Item -Path (Join-Path $RepoRoot "defaults") -Destination (Join-Path $StageApp "defaults") -Recurse -Force
$StageAnonymizeVault = Join-Path $StageApp "defaults\anonymize_vault.json"
if (Test-Path $StageAnonymizeVault) { Remove-Item -Force $StageAnonymizeVault }

$StagePdfAv = Join-Path $StageApp "pdf\AV"
$StagePdfPer = Join-Path $StageApp "pdf\PER"
New-Item -ItemType Directory -Force -Path $StagePdfAv, $StagePdfPer | Out-Null
Get-ChildItem -Path (Join-Path $RepoRoot "pdf\AV") -Filter "*.pdf" -File | Copy-Item -Destination $StagePdfAv -Force
Get-ChildItem -Path (Join-Path $RepoRoot "pdf\PER") -Filter "*.pdf" -File | Copy-Item -Destination $StagePdfPer -Force

$StageWindows = Join-Path $StageApp "windows"
New-Item -ItemType Directory -Force -Path $StageWindows | Out-Null
foreach ($WinAsset in @("launcher.py", "app_icon.ico", "smoke_test.py")) {
    Copy-Item -Path (Join-Path $ScriptDir $WinAsset) -Destination $StageWindows -Force
}

# Precompiler le bytecode
Write-Host "-> Précompilation du bytecode Python..."
& $PythonExe -m compileall -q $StageApp
if ($LASTEXITCODE -ne 0) { throw "compileall a échoué." }

# 5. Test de relocalisation avec espace et accent dans le chemin
Write-Host "-> Exécution du smoke test de relocalisation..."
$RelocRoot = Join-Path $env:TEMP "Test Éspace\Suivi_AV_PER"
$RelocData = Join-Path $env:TEMP "Test Éspace\Data"
if (Test-Path (Split-Path -Parent $RelocRoot)) {
    Remove-Item -Recurse -Force (Split-Path -Parent $RelocRoot)
}
New-Item -ItemType Directory -Force -Path $RelocRoot, $RelocData | Out-Null
Copy-Item -Path (Join-Path $StageDir "*") -Destination $RelocRoot -Recurse -Force

$PrevDataDir = $env:SUIVI_AV_PER_DATA_DIR
$PrevPythonUtf8 = $env:PYTHONUTF8
try {
    $env:SUIVI_AV_PER_DATA_DIR = $RelocData
    $env:PYTHONUTF8 = "1"
    & (Join-Path $RelocRoot "python\python.exe") (Join-Path $RelocRoot "app\windows\smoke_test.py") --strict
    if ($LASTEXITCODE -ne 0) { throw "Le smoke test de relocalisation a échoué." }
}
finally {
    if ($null -eq $PrevDataDir) {
        Remove-Item Env:SUIVI_AV_PER_DATA_DIR -ErrorAction SilentlyContinue
    } else {
        $env:SUIVI_AV_PER_DATA_DIR = $PrevDataDir
    }
    if ($null -eq $PrevPythonUtf8) {
        Remove-Item Env:PYTHONUTF8 -ErrorAction SilentlyContinue
    } else {
        $env:PYTHONUTF8 = $PrevPythonUtf8
    }
    Remove-Item -Recurse -Force (Split-Path -Parent $RelocRoot) -ErrorAction SilentlyContinue
}

# 6. Compiler l'installeur Inno Setup
Write-Host "-> Recherche de Inno Setup 6 (iscc.exe)..."
$IsccCandidates = @(
    (Get-Command "iscc.exe" -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Source -ErrorAction SilentlyContinue),
    "C:\Program Files (x86)\Inno Setup 6\ISCC.exe",
    "C:\Program Files\Inno Setup 6\ISCC.exe"
)
$IsccExe = $IsccCandidates | Where-Object { $_ -and (Test-Path $_) } | Select-Object -First 1
if (-not $IsccExe) {
    throw "ISCC.exe (Inno Setup 6) introuvable."
}

$IssPath = Join-Path $ScriptDir "installer.iss"
Write-Host "-> Compilation Inno Setup avec $IsccExe..."
& $IsccExe "/DAppVersion=$Version" "/DStageDir=$StageDir" "/DOutputDir=$DistDir" $IssPath
if ($LASTEXITCODE -ne 0) { throw "ISCC.exe a échoué." }

$InstallerFile = Join-Path $DistDir "Setup_Suivi_AV_PER_v$Version.exe"
if (-not (Test-Path $InstallerFile)) { throw "Installeur attendu introuvable : $InstallerFile" }

# 7. Générer dist/latest.json (UTF-8 sans BOM)
$LatestPayload = @{
    version     = $Version
    installer   = "Setup_Suivi_AV_PER_v$Version.exe"
    released_at = (Get-Date).ToUniversalTime().ToString("o")
    notes       = $ReleaseNotes
} | ConvertTo-Json -Depth 4

$Utf8NoBom = New-Object System.Text.UTF8Encoding($false)
[System.IO.File]::WriteAllText((Join-Path $DistDir "latest.json"), $LatestPayload + "`n", $Utf8NoBom)

Write-Host "=== Succès : $InstallerFile ==="
