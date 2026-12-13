param(
  [string]$RepoRoot = "",
  [string]$OutputRoot = "",
  [string]$PythonExe = "",
  [switch]$SkipDependencyInstall,
  [switch]$Offline,
  [switch]$SkipRuntimeSmoke,
  [switch]$DebugConsole,
  [string]$SpecialistPackRoot = "",
  [string]$SpecialistTrustPath = "",
  [ValidateSet("essential", "full")]
  [string]$FeatureTier = "essential"
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"
. (Join-Path $PSScriptRoot "store-build-workspace.ps1")

function Resolve-Python([string]$Preferred) {
  if ($Preferred -and (Get-Command $Preferred -ErrorAction SilentlyContinue)) {
    return (Get-Command $Preferred).Source
  }
  if (Get-Command py -ErrorAction SilentlyContinue) {
    return "py"
  }
  if (Get-Command python -ErrorAction SilentlyContinue) {
    return (Get-Command python).Source
  }
  throw "No Python interpreter was found for the Store build."
}

function Stop-StoreRuntimeProcesses([string]$RuntimeRootPath) {
  if (-not (Test-Path -LiteralPath $RuntimeRootPath)) {
    return
  }
  $normalizedRoot = [System.IO.Path]::GetFullPath($RuntimeRootPath).TrimEnd("\") + [System.IO.Path]::DirectorySeparatorChar
  $running = Get-Process -ErrorAction SilentlyContinue | Where-Object {
    try {
      $_.Path -and ([System.IO.Path]::GetFullPath($_.Path)).StartsWith($normalizedRoot, [System.StringComparison]::OrdinalIgnoreCase)
    } catch {
      $false
    }
  }
  foreach ($process in $running) {
    Stop-Process -Id $process.Id -Force -ErrorAction SilentlyContinue
  }
}

function Resolve-TesseractRoot {
  return (& (Join-Path $PSScriptRoot "provision-tesseract-engine.ps1") -Offline:$Offline)
}

function Copy-TesseractRuntime([string]$SourceRoot, [string]$DestinationRoot) {
  # The installed Tesseract directory also contains training, classifier, and
  # maintenance executables. They are not needed to OCR a user's document and
  # must not become hidden product functionality or dead package weight.
  # Copy only the executable, native runtime libraries, English/orientation
  # language data, and the tiny runtime configuration files used by OCRmyPDF.
  New-Item -ItemType Directory -Force -Path $DestinationRoot | Out-Null

  $requiredRootFiles = @("tesseract.exe")
  foreach ($name in $requiredRootFiles) {
    $source = Join-Path $SourceRoot $name
    if (-not (Test-Path -LiteralPath $source)) {
      throw "Required Tesseract runtime file is missing: $name"
    }
    Copy-Item -LiteralPath $source -Destination (Join-Path $DestinationRoot $name) -Force
  }
  Get-ChildItem -LiteralPath $SourceRoot -File -Filter "*.dll" | ForEach-Object {
    Copy-Item -LiteralPath $_.FullName -Destination (Join-Path $DestinationRoot $_.Name) -Force
  }

  $sourceData = Join-Path $SourceRoot "tessdata"
  $destinationData = Join-Path $DestinationRoot "tessdata"
  New-Item -ItemType Directory -Force -Path $destinationData | Out-Null
  foreach ($name in @("eng.traineddata", "osd.traineddata", "eng.user-patterns", "eng.user-words", "pdf.ttf")) {
    $source = Join-Path $sourceData $name
    if (Test-Path -LiteralPath $source) {
      Copy-Item -LiteralPath $source -Destination (Join-Path $destinationData $name) -Force
    }
  }
  foreach ($directory in @("configs", "tessconfigs")) {
    $source = Join-Path $sourceData $directory
    if (-not (Test-Path -LiteralPath $source)) {
      throw "Required Tesseract runtime configuration directory is missing: $directory"
    }
    Copy-Item -LiteralPath $source -Destination (Join-Path $destinationData $directory) -Recurse -Force
  }

  Copy-Item -LiteralPath (Join-Path $SourceRoot "licenses") -Destination (Join-Path $DestinationRoot "licenses") -Recurse -Force

  foreach ($required in @(
    "tesseract.exe",
    "tessdata\\eng.traineddata",
    "tessdata\\osd.traineddata",
    "tessdata\\configs\\pdf",
    "tessdata\\configs\\hocr"
  )) {
    if (-not (Test-Path -LiteralPath (Join-Path $DestinationRoot $required))) {
      throw "Tesseract runtime staging is incomplete: $required"
    }
  }
  $forbidden = @(
    "lstmtraining.exe", "lstmeval.exe", "mftraining.exe", "cntraining.exe",
    "text2image.exe", "classifier_tester.exe", "tesseract-uninstall.exe"
  )
  foreach ($name in $forbidden) {
    if (Test-Path -LiteralPath (Join-Path $DestinationRoot $name)) {
      throw "Tesseract runtime staging included a forbidden development tool: $name"
    }
  }
}

function Ensure-SpacyModel([string]$PythonPath) {
  & $PythonPath -c "import importlib.util as u, sys; sys.exit(0 if u.find_spec('en_core_web_lg') else 1)"
  if ($LASTEXITCODE -eq 0) {
    return
  }
  & $PythonPath -m spacy download en_core_web_lg
}

function Resolve-InstalledPackagePath([string]$PythonPath, [string]$PackageName, [string]$SubPath = "") {
  $script = @"
import pathlib
import sys
try:
    import $PackageName
except Exception:
    raise SystemExit(1)
root = pathlib.Path($PackageName.__file__).resolve().parent
target = root / r'$SubPath' if r'$SubPath' else root
print(target)
"@
  $resolved = (& $PythonPath -c $script).Trim()
  if (-not $resolved -or -not (Test-Path -LiteralPath $resolved)) {
    throw "Installed package path not found for $PackageName."
  }
  return $resolved
}

if (-not $RepoRoot) {
  $RepoRoot = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot ".."))
}
if (-not $OutputRoot) {
  $OutputRoot = Join-Path $RepoRoot "dist\store"
}
$OutputRoot = Resolve-RepoBuildDirectory $OutputRoot $RepoRoot
$buildTemp = Resolve-RepoBuildDirectory (Join-Path $RepoRoot "dist\build-temp") $RepoRoot
Assert-SeparateBuildDirectories $OutputRoot $buildTemp
Assert-StoreBuildDiskSpace $OutputRoot $(if ($FeatureTier -eq "full") { 12GB } else { 6GB })
$null = Initialize-RepoBuildEnvironment $RepoRoot

$basePython = Resolve-Python $PythonExe
# New dependencies stay under ignored dist, never in the shipped source/payload.
# Offline builds may consume an existing external environment read-only.
$venvRoot = Get-StoreBuildEnvironment $RepoRoot $FeatureTier ([bool]$Offline)
Assert-SeparateBuildDirectories $OutputRoot $venvRoot
$venvPython = Join-Path $venvRoot "Scripts\python.exe"
$requirementsFile = if ($FeatureTier -eq 'essential') { 'requirements-store-essential.txt' } else { 'requirements-store-build.txt' }
$requirementsPath = Join-Path $RepoRoot "store\pyinstaller\$requirementsFile"
$specPath = Join-Path $RepoRoot "store\pyinstaller\maine_family_law_llm.spec"
$pyiDistRoot = Join-Path $OutputRoot "pyinstaller"
$pyiWorkRoot = Join-Path $OutputRoot "build"
$runtimeRoot = Join-Path $OutputRoot "runtime"
$specialistValidationPath = Join-Path $buildTemp "bundled-specialist-validation.json"

if (-not (Test-Path -LiteralPath $venvPython)) {
  if ($Offline) { throw "Offline build requires an existing provisioned Store build environment." }
  if ($basePython -eq "py") {
    & py -3.11 -m venv $venvRoot
  } else {
    & $basePython -m venv $venvRoot
  }
}

if (-not $SkipDependencyInstall -and -not $Offline) {
  & $venvPython -m pip install --upgrade "pip>=26.2"
  if ($LASTEXITCODE -ne 0) { throw "Store pip provisioning failed." }
  & $venvPython -m pip install -r $requirementsPath
  if ($LASTEXITCODE -ne 0) { throw "Store dependency provisioning failed." }
  if ($FeatureTier -eq "full") {
    Ensure-SpacyModel $venvPython
  }
}

if ($Offline) {
  & $venvPython -B -m pip check
  if ($LASTEXITCODE -ne 0) { throw "Offline build dependencies are inconsistent; provision them separately before building." }
  if ($FeatureTier -eq "full") {
    & $venvPython -B -c "import importlib.util as u, sys; sys.exit(0 if u.find_spec('en_core_web_lg') else 1)"
    if ($LASTEXITCODE -ne 0) { throw "Offline full build requires the cached spaCy model; no download was attempted." }
  }
}

& $venvPython -B (Join-Path $RepoRoot "scripts\check-dependency-security.py") --include-build --strict-optional
if ($LASTEXITCODE -ne 0) { throw "Store dependency security floors failed; no runtime was built." }

Stop-StoreRuntimeProcesses $runtimeRoot

if ($SpecialistPackRoot) {
  if ($FeatureTier -ne "full") {
    throw "Bundled specialists require -FeatureTier full."
  }
  $SpecialistPackRoot = [System.IO.Path]::GetFullPath($SpecialistPackRoot)
  if (-not (Test-Path -LiteralPath $SpecialistPackRoot -PathType Container)) {
    throw "Bundled specialist pack root was not found."
  }
  if (-not $SpecialistTrustPath) {
    $SpecialistTrustPath = Join-Path $RepoRoot "configs\fast_interchange_admission_trust.json"
  }
  $SpecialistTrustPath = [System.IO.Path]::GetFullPath($SpecialistTrustPath)
  if (-not (Test-Path -LiteralPath $SpecialistTrustPath -PathType Leaf)) {
    throw "Bundled specialist trust configuration was not found."
  }
  $specialistStateRoot = Join-Path $buildTemp "bundled-specialist-validation-state"
  & $venvPython -B (Join-Path $RepoRoot "scripts\validate_bundled_mfl_specialists.py") `
    --pack $SpecialistPackRoot --trust $SpecialistTrustPath `
    --state-root $specialistStateRoot --output $specialistValidationPath
  if ($LASTEXITCODE -ne 0 -or -not (Test-Path -LiteralPath $specialistValidationPath)) {
    throw "Bundled specialist release validation failed. No model weights were packaged."
  }
}

foreach ($path in @($pyiDistRoot, $pyiWorkRoot, $runtimeRoot)) {
  $path = Resolve-RepoBuildDirectory $path $RepoRoot
  if (Test-Path -LiteralPath $path) {
    Remove-Item -LiteralPath $path -Recurse -Force
  }
}
New-Item -ItemType Directory -Force -Path $pyiDistRoot, $pyiWorkRoot | Out-Null

$pyInstallerEnv = @{
  MFL_STORE_DEBUG_CONSOLE = $(if ($DebugConsole) { "1" } else { "0" })
  MFL_STORE_FEATURE_TIER = $FeatureTier
  MFL_STORE_BUNDLED_SPECIALIST_PACK_ROOT = $SpecialistPackRoot
  MFL_STORE_BUNDLED_SPECIALIST_VALIDATION = $(if ($SpecialistPackRoot) { $specialistValidationPath } else { "" })
}
foreach ($pair in $pyInstallerEnv.GetEnumerator()) {
  [System.Environment]::SetEnvironmentVariable($pair.Key, $pair.Value, "Process")
}
& $venvPython -B -m PyInstaller --noconfirm --clean --distpath $pyiDistRoot --workpath $pyiWorkRoot $specPath
if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed; this runtime must not be packaged." }

$collectedRoot = Join-Path $pyiDistRoot "MaineFamilyLawLLM"
if (-not (Test-Path -LiteralPath $collectedRoot)) {
  throw "PyInstaller did not produce the expected runtime folder at $collectedRoot"
}
$collectedRoot = Resolve-RepoBuildDirectory $collectedRoot $RepoRoot
# Both paths are validated children of the same repository. Rename the collected
# runtime instead of retaining a second multi-gigabyte copy of identical bytes.
Move-Item -LiteralPath $collectedRoot -Destination $runtimeRoot

# PyInstaller hook data can include third-party test fixtures after the spec's
# data filter runs. Remove only exact test/cache residue from this newly
# created, repository-local runtime; write a receipt before any package audit
# can treat the payload as qualified.
$evidenceRoot = Join-Path $OutputRoot "evidence"
New-Item -ItemType Directory -Force -Path $evidenceRoot | Out-Null
& $venvPython -B (Join-Path $RepoRoot "scripts\prune_store_runtime_residue.py") `
  --runtime-root $runtimeRoot `
  --receipt (Join-Path $evidenceRoot "store-runtime-residue-prune.json") `
  --apply
if ($LASTEXITCODE -ne 0) { throw "Store runtime residue pruning failed; do not package this runtime." }

$tesseractSourceRoot = Resolve-TesseractRoot
$tesseractRuntimeRoot = Join-Path $runtimeRoot "store\tesseract"
Copy-TesseractRuntime -SourceRoot $tesseractSourceRoot -DestinationRoot $tesseractRuntimeRoot

# Native transcription is part of the essential offline product. Provisioning
# happens only in repository dist (old offline caches are read-only), verifies hashes,
# and copies the admitted CPU runtime/model into the frozen payload. The app
# itself never downloads an engine or model.
$whisperRuntimeRoot = Join-Path $runtimeRoot "store\whisper"
& (Join-Path $PSScriptRoot "provision-whisper-engine.ps1") -Destination $whisperRuntimeRoot -Offline:$Offline
if ($LASTEXITCODE -ne 0 -or -not (Test-Path -LiteralPath (Join-Path $whisperRuntimeRoot "whisper-cli.exe"))) {
  throw "Pinned whisper.cpp runtime provisioning failed."
}

if ($FeatureTier -eq "full") {
  $doclingModelsSourceRoot = Resolve-RepoBuildDirectory (Join-Path $RepoRoot "dist\build-cache\docling-models") $RepoRoot
  if ($Offline -and -not (Test-Path -LiteralPath $doclingModelsSourceRoot)) {
    $doclingModelsSourceRoot = Join-Path ([Environment]::GetFolderPath("LocalApplicationData")) "MaineFamilyLawLLM\build-cache\docling-models"
  }
  $requiredDoclingModels = @(
    (Join-Path $doclingModelsSourceRoot "docling-project--docling-layout-heron"),
    (Join-Path $doclingModelsSourceRoot "docling-project--docling-models"),
    (Join-Path $doclingModelsSourceRoot "RapidOcr")
  )
  $missingDoclingModels = @($requiredDoclingModels | Where-Object { -not (Test-Path -LiteralPath $_) })
  if ($missingDoclingModels.Count -gt 0) {
    if ($Offline) { throw "Offline full build requires cached Docling models; no download was attempted." }
    New-Item -ItemType Directory -Force -Path $doclingModelsSourceRoot | Out-Null
    & $venvPython -B -c "from pathlib import Path; import sys; from docling.utils.model_downloader import download_models; download_models(output_dir=Path(sys.argv[1]), progress=False, with_layout=True, with_tableformer=True, with_code_formula=False, with_picture_classifier=False, with_rapidocr=True)" $doclingModelsSourceRoot
    if ($LASTEXITCODE -ne 0) { throw "Docling offline model download failed." }
  }
  foreach ($requiredModel in $requiredDoclingModels) {
    if (-not (Test-Path -LiteralPath $requiredModel)) {
      throw "Required Docling offline model artifact is missing: $requiredModel"
    }
  }
  $doclingModelsRuntimeRoot = Join-Path $runtimeRoot "store\docling\models"
  New-Item -ItemType Directory -Force -Path $doclingModelsRuntimeRoot | Out-Null
  # Never ship the download cache, sibling models, or links outside the model root.
  function Copy-DoclingTree([string]$Source, [string]$Target) {
    if ((Get-Item -Force -LiteralPath $Source).Attributes -band [IO.FileAttributes]::ReparsePoint) {
      throw "Docling model links are not permitted."
    }
    New-Item -ItemType Directory -Force -Path $Target | Out-Null
    foreach ($item in Get-ChildItem -Force -LiteralPath $Source) {
      if ($item.Name.StartsWith(".")) { continue }
      if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw "Docling model links are not permitted." }
      $dest = Join-Path $Target $item.Name
      if ($item.PSIsContainer) { Copy-DoclingTree $item.FullName $dest }
      else { Copy-Item -LiteralPath $item.FullName -Destination $dest }
    }
  }
  if ((Get-Item -Force -LiteralPath $doclingModelsSourceRoot).Attributes -band [IO.FileAttributes]::ReparsePoint) {
    throw "Docling model root cannot be a link."
  }
  foreach ($requiredModel in $requiredDoclingModels) {
    if ((Split-Path $requiredModel -Leaf) -eq "RapidOcr") {
      # The cache may also contain obsolete backends and unneeded visualization
      # resources. Ship only the three weights used by our offline worker.
      $rapidFiles = @(& $venvPython -B -c "import sys; from pathlib import Path; sys.path.insert(0, sys.argv[1]); from legal.document_intelligence.offline_ocr import rapid_paths; print(*rapid_paths(Path(sys.argv[2])).values(), sep=chr(10))" $RepoRoot $doclingModelsSourceRoot)
      if ($LASTEXITCODE -ne 0 -or $rapidFiles.Count -ne 3) { throw "Pinned RapidOCR models unavailable." }
      $rapidDest = Join-Path $doclingModelsRuntimeRoot "RapidOcr"
      New-Item -ItemType Directory -Path $rapidDest -Force | Out-Null
      foreach ($modelPath in $rapidFiles) { Copy-Item -LiteralPath $modelPath -Destination $rapidDest }
      continue
    }
    Copy-DoclingTree $requiredModel (Join-Path $doclingModelsRuntimeRoot (Split-Path $requiredModel -Leaf))
  }
  & $venvPython -B -c "import sys; from pathlib import Path; sys.path.insert(0, sys.argv[1]); from legal.document_intelligence.service import _bundled_docling_artifacts_available; sys.exit(0 if _bundled_docling_artifacts_available(Path(sys.argv[2])) else 1)" $RepoRoot $doclingModelsRuntimeRoot
  if ($LASTEXITCODE -ne 0) { throw "Incomplete packaged Docling assets. Full offline tier cannot be sealed." }
}

$runtimeExe = Join-Path $runtimeRoot "MaineFamilyLawLLM.exe"
if (-not (Test-Path -LiteralPath $runtimeExe)) {
  throw "Frozen runtime executable missing at $runtimeExe"
}

# A successful PyInstaller collection is not enough: dynamic imports can be
# omitted while the binary still exists. Exercise the frozen runtime before a
# later MSIX step can seal an unusable payload.
if (-not $SkipRuntimeSmoke) {
  $smokeScript = Join-Path $PSScriptRoot "test-store-runtime.ps1"
  & powershell -NoProfile -ExecutionPolicy Bypass -File $smokeScript -RepoRoot $RepoRoot -RuntimeRoot $runtimeRoot -EvidenceRoot $evidenceRoot -BuildPython $venvPython
  if ($LASTEXITCODE -ne 0) {
    throw "Frozen Store runtime smoke failed. Do not package this build; inspect $evidenceRoot."
  }
}

Write-Host "Store runtime built at $runtimeRoot"
Write-Host "Executable: $runtimeExe"
Write-Host "Feature tier: $FeatureTier"
