param(
  [string]$RepoRoot = "",
  [string]$OutputRoot = "",
  [string]$PackagingRoot = "",
  [string]$IdentityConfigPath = "",
  [string]$IdentityName = "",
  [string]$Publisher = "",
  [string]$PublisherDisplayName = "",
  [string]$PackageDisplayName = "",
  [string]$PackageVersion = "",
  [string]$CertificatePfxPath = "",
  [string]$CertificatePassword = "",
  [switch]$UseDevIdentity,
  [switch]$Unsigned,
  [switch]$Offline,
  [string]$ReuseFrozenRuntimeSha256 = "",
  [string]$ReuseFrozenRuntimeSeal = "",
  [string]$SpecialistPackRoot = "",
  [string]$SpecialistTrustPath = "",
  [ValidateSet("essential", "full")]
  [string]$FeatureTier = "essential"
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"
. (Join-Path $PSScriptRoot "store-build-workspace.ps1")

# Store distribution is signed by Microsoft. Never mint a development private
# key for the production identity or silently label it production signing.
if (-not $Unsigned -and -not $CertificatePfxPath -and -not $UseDevIdentity) {
  throw "Choose -Unsigned for Microsoft Store submission, an approved -CertificatePfxPath, or explicit -UseDevIdentity for isolated QA."
}

function Resolve-SdkTool([string]$ToolName) {
  $path = Get-ChildItem "C:\Program Files (x86)\Windows Kits\10\bin" -Recurse -Filter $ToolName -ErrorAction SilentlyContinue |
    Where-Object { $_.FullName -match "\\x64\\" } | Select-Object -First 1 -ExpandProperty FullName
  if (-not $path) { throw "Windows SDK tool not found: $ToolName" }
  return $path
}

function Convert-ToPackageVersion([string]$VersionText) {
  $parts = $VersionText.Trim().Split(".")
  if ($parts.Count -ne 3 -and $parts.Count -ne 4) { throw "Package version must be three-part or four-part version text." }
  $normalizedParts = @()
  foreach ($part in $parts) {
    if ($part -notmatch '^\d+$') { throw "Package version segments must be numeric." }
    $value = [int]$part
    if ($value -lt 0 -or $value -gt 65535) { throw "Package version segments must be between 0 and 65535." }
    $normalizedParts += $value.ToString()
  }
  if ($normalizedParts.Count -eq 3) { $normalizedParts += "0" }
  if ($normalizedParts[3] -ne "0") { throw "Package version revision must be zero for this Store release." }
  return ($normalizedParts -join ".")
}

function Get-Sha256Hex([string]$Path) {
  $stream = [System.IO.File]::OpenRead($Path)
  try {
    $sha = [System.Security.Cryptography.SHA256]::Create()
    try { return ([System.BitConverter]::ToString($sha.ComputeHash($stream))).Replace("-", "").ToLowerInvariant() }
    finally { $sha.Dispose() }
  } finally {
    $stream.Dispose()
  }
}

function Assert-FrozenEngineIdentity([string]$Exe, [string]$Digest, [object[]]$Packages, [string]$Tier) {
  if ($Digest -cnotmatch '^[a-f0-9]{64}$' -or (Get-Sha256Hex $Exe) -cne $Digest) {
    throw "The staged executable does not match the frozen smoke candidate."
  }
  if ($Tier -eq "full") {
    foreach ($name in @("docling", "presidio-analyzer")) {
      $rows = @($Packages | Where-Object { $_.package_name -ceq $name })
      if ($rows.Count -ne 1) { throw "Expected exactly one frozen worker record for $name." }
      $probe = $rows[0].offline_functional_smoke_result
      if ($probe.status -cne "pass" -or $probe.execution_level -cne "frozen_document_worker" -or
          $probe.runtime_sha256 -cne $Digest) {
        throw "The $name worker did not qualify this exact executable."
      }
    }
  }
}

function New-EphemeralCertificatePassword {
  $bytes = New-Object byte[] 32
  $rng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
  try {
    $rng.GetBytes($bytes)
  } finally {
    $rng.Dispose()
  }
  return [Convert]::ToBase64String($bytes)
}

function Resolve-SafeMutableDirectory([string]$PathText, [string]$Label, [string]$RepoRootPath) {
  if (-not $PathText) { throw "$Label is required." }
  $fullPath = [System.IO.Path]::GetFullPath($PathText).TrimEnd("\\")
  $volumeRoot = [System.IO.Path]::GetPathRoot($fullPath).TrimEnd("\\")
  if (-not $fullPath -or $fullPath -eq $volumeRoot) {
    throw "$Label must name a dedicated directory, not a drive root."
  }
  $repoPath = [System.IO.Path]::GetFullPath($RepoRootPath).TrimEnd("\\")
  if ($fullPath.Equals($repoPath, [System.StringComparison]::OrdinalIgnoreCase)) {
    throw "$Label must not be the source repository."
  }
  return Resolve-RepoBuildDirectory $fullPath $RepoRootPath
}

function Ensure-DevCertificate([string]$PublisherName, [string]$TargetRoot, [string]$PasswordText) {
  $certDir = Join-Path $TargetRoot "dev-signing"
  New-Item -ItemType Directory -Force -Path $certDir | Out-Null
  $pfxPath = Join-Path $certDir "MaineFamilyLawLLM-Dev.pfx"
  $cerPath = Join-Path $certDir "MaineFamilyLawLLM-Dev.cer"
  $secure = ConvertTo-SecureString -String $PasswordText -AsPlainText -Force
  $cert = New-SelfSignedCertificate -Type Custom -Subject $PublisherName -KeyUsage DigitalSignature `
    -TextExtension @("2.5.29.37={text}1.3.6.1.5.5.7.3.3", "2.5.29.19={text}") -FriendlyName "Maine Family Law LLM Dev" `
    -HashAlgorithm SHA256 -CertStoreLocation "Cert:\CurrentUser\My"
  Export-PfxCertificate -Cert "Cert:\CurrentUser\My\$($cert.Thumbprint)" -FilePath $pfxPath -Password $secure | Out-Null
  Export-Certificate -Cert "Cert:\CurrentUser\My\$($cert.Thumbprint)" -FilePath $cerPath | Out-Null
  return @{ pfx = $pfxPath; cer = $cerPath }
}

if (-not $RepoRoot) { $RepoRoot = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot "..")) }
if (-not $OutputRoot) { $OutputRoot = Join-Path $RepoRoot "dist\store" }
if (-not $PackagingRoot) { $PackagingRoot = Join-Path $RepoRoot "dist\msix-stage" }
$RepoRoot = [System.IO.Path]::GetFullPath($RepoRoot)
$OutputRoot = Resolve-RepoBuildDirectory $OutputRoot $RepoRoot
$PackagingRoot = Resolve-SafeMutableDirectory $PackagingRoot "PackagingRoot" $RepoRoot
Assert-SeparateBuildDirectories $OutputRoot $PackagingRoot
$buildTemp = Resolve-RepoBuildDirectory (Join-Path $RepoRoot "dist\build-temp") $RepoRoot
Assert-SeparateBuildDirectories $OutputRoot $buildTemp
Assert-SeparateBuildDirectories $PackagingRoot $buildTemp
Assert-StoreBuildDiskSpace $OutputRoot $(if ($FeatureTier -eq "full") { 12GB } else { 6GB })
$null = Initialize-RepoBuildEnvironment $RepoRoot
if (-not $IdentityConfigPath) { $IdentityConfigPath = Join-Path $RepoRoot "store\msix\identity.example.json" }
$identityConfig = Get-Content -LiteralPath $IdentityConfigPath -Raw | ConvertFrom-Json
if (-not $IdentityName) { $IdentityName = $identityConfig.identity_name }
if (-not $Publisher) { $Publisher = $identityConfig.publisher }
if (-not $PublisherDisplayName) { $PublisherDisplayName = $identityConfig.publisher_display_name }
if (-not $PackageDisplayName) { $PackageDisplayName = $identityConfig.package_display_name }
if (-not $PackageVersion) { $PackageVersion = $identityConfig.package_version }
if ($UseDevIdentity) {
  # Deliberately override the configured Store identity. Previously these
  # defaults ran after config hydration and silently kept the real identity.
  # A QA certificate/package must never replace the user's Store installation.
  $IdentityName = "MaineFamilyLawLLM.LocalQA"
  $Publisher = "CN=MaineFamilyLawLLM-LocalQA"
  $PublisherDisplayName = "Maine Family Law LLM Local QA"
  $PackageDisplayName = "Maine Family Law LLM (Local QA)"
}
$PackageVersion = Convert-ToPackageVersion $PackageVersion

$runtimeRoot = Join-Path $OutputRoot "runtime"
$msixRoot = Join-Path $OutputRoot "msix"
$evidenceRoot = Join-Path $OutputRoot "evidence"
$storeBuildPython = Join-Path (Get-StoreBuildEnvironment $RepoRoot $FeatureTier ([bool]$Offline)) "Scripts\python.exe"
$storePython = if (Test-Path -LiteralPath $storeBuildPython) { $storeBuildPython } else { "python" }
$hygiene = Join-Path $RepoRoot "scripts\store_payload_hygiene.py"
$stageRoot = Join-Path $packagingRoot "stage"
$packageRoot = Join-Path $stageRoot "package"
$shortOutRoot = Join-Path $packagingRoot "out"
$assetsRoot = Join-Path $packagingRoot "generated-assets"
$msixFileName = "MaineFamilyLawLLM_${PackageVersion}_x64.msix"
$msixPath = Join-Path $msixRoot $msixFileName
$shortMsixPath = Join-Path $shortOutRoot $msixFileName
if (Test-Path -LiteralPath $msixPath) {
  throw "This Store version already has a local MSIX. Reuse those exact bytes or increment the package version; the existing package was not replaced."
}
$manifestTemplate = Join-Path $RepoRoot "store\msix\AppxManifest.xml.in"
$manifestPath = Join-Path $packageRoot "AppxManifest.xml"
$makeAppx = Resolve-SdkTool "makeappx.exe"
$makePri = Resolve-SdkTool "makepri.exe"
$signTool = if ($Unsigned) { $null } else { Resolve-SdkTool "signtool.exe" }
$makeAppxLog = Join-Path $msixRoot "makeappx-pack.log"
$tracePath = Join-Path $evidenceRoot "bytecode-regeneration-trace.json"
$runtimeCleanup = Join-Path $evidenceRoot "final-runtime-cleanup.json"
$stageCleanup = Join-Path $evidenceRoot "final-staging-cleanup.json"
$sealPath = Join-Path $evidenceRoot "sealed-msix-payload.json"
$sealAudit = Join-Path $evidenceRoot "sealed-msix-payload-audit.json"
$archiveAudit = Join-Path $evidenceRoot "sealed-msix-archive-audit.json"
$sizeBudgetReport = Join-Path $evidenceRoot "package-size-budget.json"

if ($ReuseFrozenRuntimeSha256 -or $ReuseFrozenRuntimeSeal) {
  if (-not $Offline -or $SpecialistPackRoot -or $SpecialistTrustPath -or -not $ReuseFrozenRuntimeSeal -or $ReuseFrozenRuntimeSha256 -cnotmatch '^[a-f0-9]{64}$') {
    throw "An offline repack requires a pinned frozen executable and does not admit additional model weights."
  }
  $runtimeRoot = Resolve-RepoBuildDirectory $runtimeRoot $RepoRoot
  $reuseExe = Join-Path $runtimeRoot "MaineFamilyLawLLM.exe"
  if (-not (Test-Path -LiteralPath $reuseExe -PathType Leaf) -or (Get-Sha256Hex $reuseExe) -cne $ReuseFrozenRuntimeSha256) {
    throw "The frozen runtime does not match the pinned executable digest."
  }
  $ReuseFrozenRuntimeSeal = [System.IO.Path]::GetFullPath($ReuseFrozenRuntimeSeal)
  $reuseReceiptDir = Resolve-RepoBuildDirectory (Split-Path -Parent $ReuseFrozenRuntimeSeal) $RepoRoot
  Assert-SeparateBuildDirectories $reuseReceiptDir $OutputRoot
  Assert-SeparateBuildDirectories $reuseReceiptDir $PackagingRoot
  $reuseReceipt = Get-Item -LiteralPath $ReuseFrozenRuntimeSeal -Force
  if ($reuseReceipt.PSIsContainer -or ($reuseReceipt.Attributes -band [System.IO.FileAttributes]::ReparsePoint)) {
    throw "The frozen runtime seal must be a regular receipt file."
  }
  & $storePython -B $hygiene verify --root $runtimeRoot --seal $ReuseFrozenRuntimeSeal --output (Join-Path $reuseReceiptDir "frozen-repack-input-audit.json")
  if ($LASTEXITCODE -ne 0) { throw "The frozen runtime no longer matches its input seal." }
}

foreach ($path in @($packagingRoot, $evidenceRoot)) {
  $path = Resolve-RepoBuildDirectory $path $RepoRoot
  if (Test-Path -LiteralPath $path) { Remove-Item -LiteralPath $path -Recurse -Force }
}
New-Item -ItemType Directory -Force -Path $evidenceRoot, $shortOutRoot, $msixRoot | Out-Null

# All qualification occurs while runtime is mutable. The snapshots prove the exact
# command that first introduced any bytecode residue.
# A parent PowerShell process started with ``-ExecutionPolicy Bypass`` does not
# reliably propagate that process-only setting when it invokes another script
# through ``&`` on hosts with AllSigned policy.  Run the child explicitly with
# the same ephemeral bypass so Store builds do not depend on mutating machine or
# user execution policy.
$runtimeBuildArguments = @(
  "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
  (Join-Path $RepoRoot "scripts\build-store-runtime.ps1"),
  "-RepoRoot", $RepoRoot, "-OutputRoot", $OutputRoot, "-FeatureTier", $FeatureTier,
  "-SkipRuntimeSmoke"
)
# The conditional argument-array form is the powershell.exe-safe equivalent of
# passing -Offline:$Offline directly to build-store-runtime.ps1.
if ($Offline) { $runtimeBuildArguments += "-Offline" }
if ($SpecialistPackRoot) {
  $runtimeBuildArguments += @("-SpecialistPackRoot", $SpecialistPackRoot)
}
if ($SpecialistTrustPath) {
  $runtimeBuildArguments += @("-SpecialistTrustPath", $SpecialistTrustPath)
}
if (-not $ReuseFrozenRuntimeSha256) {
  & powershell.exe @runtimeBuildArguments
  if ($LASTEXITCODE -ne 0) { throw "Frozen runtime build failed." }
}
if (-not (Test-Path -LiteralPath $storeBuildPython)) { throw "Provisioned Store interpreter missing." }
$storePython = $storeBuildPython
$frozenDigest = Get-Sha256Hex (Join-Path $runtimeRoot "MaineFamilyLawLLM.exe")
& $storePython -B $hygiene snapshot --root $runtimeRoot --output $tracePath --checkpoint after_pyinstaller --command "PyInstaller frozen runtime build" --parent-command "build-store-runtime.ps1"
& powershell.exe -NoProfile -ExecutionPolicy Bypass -File (Join-Path $RepoRoot "scripts\test-store-runtime.ps1") -RepoRoot $RepoRoot -RuntimeRoot $runtimeRoot -EvidenceRoot $evidenceRoot -BuildPython $storePython
if ($LASTEXITCODE -ne 0) { throw "Frozen runtime qualification failed; no MSIX may be sealed." }
$frozenSmoke = Get-Content -LiteralPath (Join-Path $evidenceRoot "store-build-smoke.json") -Raw | ConvertFrom-Json
if ((Convert-ToPackageVersion $frozenSmoke.application_version) -ne $PackageVersion) {
  throw "The frozen application version does not match the MSIX manifest version."
}
& $storePython -B $hygiene snapshot --root $runtimeRoot --output $tracePath --checkpoint after_frozen_runtime_smoke --command "test-store-runtime.ps1 frozen runtime smoke" --parent-command "build-msix.ps1"
$inventoryPath = Join-Path $evidenceRoot "bundled-engine-inventory.json"
& $storePython -B (Join-Path $RepoRoot "scripts\generate_bundled_engine_inventory.py") --runtime-root $runtimeRoot --output $inventoryPath --feature-tier $FeatureTier
if ($LASTEXITCODE -ne 0 -or -not (Test-Path -LiteralPath $inventoryPath -PathType Leaf)) {
  throw "Bundled engine inventory generation failed. Do not seal this runtime."
}
$inventory = Get-Content -LiteralPath $inventoryPath -Raw -Encoding UTF8 | ConvertFrom-Json
if ($inventory.status -cne "pass" -or $inventory.feature_tier -cne $FeatureTier -or
    $inventory.runtime_root -ne $runtimeRoot -or $inventory.package_count -lt 1 -or
    $inventory.package_count -ne @($inventory.packages).Count -or @($inventory.failures).Count -ne 0) {
  throw "Bundled engine inventory is incomplete, failed or belongs to another candidate."
}
& $storePython -B $hygiene snapshot --root $runtimeRoot --output $tracePath --checkpoint after_bundled_engine_inventory --command "generate_bundled_engine_inventory.py" --parent-command "build-msix.ps1"
$probePath = Join-Path $evidenceRoot "runtime-dependency-probe.json"
& $storePython -B -c "import importlib, json, sys; sys.dont_write_bytecode=True; names=['fastapi','uvicorn','httpx','pypdf','pypdfium2']; print(json.dumps({'status':'pass','imports':{n:bool(importlib.import_module(n)) for n in names}}))" | Set-Content -LiteralPath $probePath -Encoding UTF8
if ($LASTEXITCODE -ne 0) { throw "Runtime dependency probe failed." }
& $storePython -B $hygiene snapshot --root $runtimeRoot --output $tracePath --checkpoint after_dependency_probe --command "runtime dependency probe" --parent-command "build-msix.ps1"

New-Item -ItemType Directory -Force -Path $assetsRoot | Out-Null
& $storePython -B (Join-Path $RepoRoot "scripts\generate_msix_assets.py") --brand-root (Join-Path $RepoRoot "assets\brand\focaf_family_law_llm_brand_kit") --output-dir $assetsRoot --inventory-path (Join-Path $assetsRoot "asset-inventory.json")
if ($LASTEXITCODE -ne 0) { throw "MSIX asset generation failed." }
& $storePython -B $hygiene clean --root $runtimeRoot --output $runtimeCleanup
if ($LASTEXITCODE -ne 0) { throw "Frozen runtime cleanup failed." }
if ($ReuseFrozenRuntimeSeal) {
  & $storePython -B $hygiene verify --root $runtimeRoot --seal $ReuseFrozenRuntimeSeal --output (Join-Path $evidenceRoot "frozen-repack-audit.json")
  if ($LASTEXITCODE -ne 0) { throw "The frozen runtime changed during pre-pack checks." }
}
New-Item -ItemType Directory -Force -Path $packageRoot | Out-Null
& $storePython -B (Join-Path $RepoRoot "scripts\prepare_msix_staging.py") --runtime-root $runtimeRoot --assets-root $assetsRoot --stage-root $stageRoot --manifest-output (Join-Path $evidenceRoot "msix-staging-manifest.json")
if ($LASTEXITCODE -ne 0) { throw "MSIX staging preparation failed." }
& $storePython -B $hygiene clean --root $packageRoot --output $stageCleanup
if ($LASTEXITCODE -ne 0) { throw "MSIX staging cleanup failed." }
& $storePython -B $hygiene snapshot --root $packageRoot --output $tracePath --checkpoint after_msix_staging --command "prepare_msix_staging.py and final staging cleanup" --parent-command "build-msix.ps1"

$manifestText = (Get-Content -LiteralPath $manifestTemplate -Raw).Replace("__IDENTITY_NAME__", $IdentityName).Replace("__PUBLISHER__", $Publisher).Replace("__PACKAGE_VERSION__", $PackageVersion).Replace("__PACKAGE_DISPLAY_NAME__", $PackageDisplayName).Replace("__PUBLISHER_DISPLAY_NAME__", $PublisherDisplayName)
Set-Content -LiteralPath $manifestPath -Value $manifestText -Encoding UTF8
& $makePri new /pr $packageRoot /cf (Join-Path $RepoRoot "store\msix\priconfig.xml") /mn $manifestPath /of (Join-Path $evidenceRoot "resources.pri") | Out-Null
if ($LASTEXITCODE -ne 0) { throw "makepri failed while generating resources.pri" }
& $storePython -B $hygiene snapshot --root $packageRoot --output $tracePath --checkpoint before_private_data_audit --command "makepri resource generation" --parent-command "build-msix.ps1"
& $storePython -B $hygiene seal --root $packageRoot --output $sealPath --cleanup-evidence $runtimeCleanup --cleanup-evidence $stageCleanup
if ($LASTEXITCODE -ne 0) { throw "MSIX payload could not be sealed." }
Assert-FrozenEngineIdentity (Join-Path $packageRoot "MaineFamilyLawLLM.exe") $frozenDigest $inventory.packages $FeatureTier
& $storePython -B (Join-Path $RepoRoot "scripts\audit_store_package.py") --stage-root $packageRoot --manifest-output (Join-Path $evidenceRoot "package-file-manifest.json") --audit-output (Join-Path $evidenceRoot "private-data-audit.json") --forbidden-path $RepoRoot --forbidden-path $storeBuildPython --forbidden-path ([Environment]::GetFolderPath("UserProfile")) --forbidden-path $env:TEMP --forbidden-path $stageRoot
if ($LASTEXITCODE -ne 0) { throw "Store package audit failed." }
& $storePython -B $hygiene verify --root $packageRoot --seal $sealPath --output $sealAudit
if ($LASTEXITCODE -ne 0) { throw "MSIX payload changed after sealing." }
& $storePython -B (Join-Path $RepoRoot "scripts\audit_msix_staging.py") --stage-root $packageRoot --manifest-input (Join-Path $evidenceRoot "msix-staging-manifest.json") --sealed-manifest $sealPath --audit-output (Join-Path $evidenceRoot "msix-path-audit.json") --map-output (Join-Path $msixRoot "package-map.txt") --makeappx-log $makeAppxLog
if ($LASTEXITCODE -ne 0) { throw "MSIX staging audit failed." }
& $storePython -B $hygiene snapshot --root $packageRoot --output $tracePath --checkpoint before_makeappx --command "sealed payload directory pack" --parent-command "build-msix.ps1"
& $storePython -B $hygiene verify --root $packageRoot --seal $sealPath --output $sealAudit
if ($LASTEXITCODE -ne 0) { throw "MSIX payload changed before packing." }
& $makeAppx pack /v /o /d $packageRoot /p $shortMsixPath 2>&1 | Tee-Object -FilePath $makeAppxLog | Out-Null
if ($LASTEXITCODE -ne 0) { throw "makeappx failed while creating the MSIX package. See $makeAppxLog" }
& $storePython -B $hygiene verify --root $packageRoot --seal $sealPath --output $sealAudit
if ($LASTEXITCODE -ne 0) { throw "MSIX payload changed while packing." }

$certificateCerPath = ""
if (-not $Unsigned) {
  if (-not $CertificatePfxPath) { if (-not $CertificatePassword) { $CertificatePassword = New-EphemeralCertificatePassword }; $certInfo = Ensure-DevCertificate $Publisher $msixRoot $CertificatePassword; $CertificatePfxPath = $certInfo.pfx; $certificateCerPath = $certInfo.cer }
  & $signTool sign /fd SHA256 /f $CertificatePfxPath /p $CertificatePassword $shortMsixPath | Out-Null
  if ($LASTEXITCODE -ne 0) { throw "signtool failed while signing the MSIX package" }
}
& $storePython -B $hygiene verify-archive --msix-path $shortMsixPath --seal $sealPath --output (Join-Path $evidenceRoot "sealed-msix-staged-archive-audit.json")
if ($LASTEXITCODE -ne 0) { throw "Final MSIX archive did not match the sealed payload." }
& $storePython -B (Join-Path $RepoRoot "scripts\analyze-msix-package-size.py") --package $shortMsixPath --tier $FeatureTier --tier-config (Join-Path $RepoRoot "configs\store_feature_tiers.json") --output $sizeBudgetReport
if ($LASTEXITCODE -ne 0) { throw "MSIX package-size tier budget validation failed." }
Move-Item -LiteralPath $shortMsixPath -Destination $msixPath -ErrorAction Stop
# Preflight binds its evidence to the delivered path, not the former staging path.
& $storePython -B $hygiene verify-archive --msix-path $msixPath --seal $sealPath --output $archiveAudit
if ($LASTEXITCODE -ne 0) { throw "Delivered MSIX archive did not match the sealed payload." }

$privateAudit = Get-Content -LiteralPath (Join-Path $evidenceRoot "private-data-audit.json") -Raw | ConvertFrom-Json
$summary = @("MSIX build: PASS", "MSIX path: $msixPath", "Package identity: $IdentityName", "Package version: $PackageVersion", "Package SHA-256: $(Get-Sha256Hex $msixPath)", "Private-data audit: $($privateAudit.status)", "Bundled engine inventory: $($inventory.status)", "Sealed payload audit: pass", "WACK: not_run") -join "`r`n"
Set-Content -LiteralPath (Join-Path $evidenceRoot "test-summary.txt") -Value $summary -Encoding UTF8
if ($certificateCerPath) { Set-Content -LiteralPath (Join-Path $msixRoot "dev-certificate-path.txt") -Value $certificateCerPath -Encoding UTF8 }
Write-Host "MSIX built at $msixPath"
