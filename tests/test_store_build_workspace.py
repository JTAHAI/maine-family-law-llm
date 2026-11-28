"""Non-destructive Windows build-containment checks; never run a package build."""

import os
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest

ROOT = Path(__file__).resolve().parents[1]
HELPER = ROOT / "scripts/store-build-workspace.ps1"
pytestmark = pytest.mark.skipif(os.name != "nt", reason="PowerShell Windows build guards")


def ps(code: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [
            "powershell.exe",
            "-NoProfile",
            "-NoLogo",
            "-NonInteractive",
            "-ExecutionPolicy",
            "Bypass",
            "-Command",
            f"$ErrorActionPreference='Stop'; . '{HELPER}'; {code}",
        ],
        capture_output=True,
        text=True,
        # Include cold Windows PowerShell startup in the test-process budget.
        timeout=60,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        cwd=ROOT,
    )


@pytest.mark.parametrize(
    "candidate",
    [
        "C:\\",
        "C:\\mfl-new-stage",
        str(ROOT),
        str(ROOT / "dist"),
        str(ROOT / "dist-elsewhere/stage"),
        str(ROOT / "dist/../source"),
    ],
)
def test_external_or_broad_paths_are_rejected_without_writes(candidate):
    result = ps(f"Resolve-RepoBuildDirectory '{candidate}' '{ROOT}'")
    assert result.returncode != 0
    assert "dedicated children of repository dist" in result.stderr


def test_valid_repo_build_path_is_resolved_without_creating_it():
    path = ROOT / "dist/guard-proof/nonexistent-stage"
    existed = path.exists()
    result = ps(f"Resolve-RepoBuildDirectory '{path}' '{ROOT}'")
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == str(path)
    assert path.exists() == existed


def test_overlapping_build_paths_rejected_and_sibling_prefix_allowed():
    parent = ROOT / "dist/stage"
    for child in (parent, parent / "output"):
        result = ps(f"Assert-SeparateBuildDirectories '{parent}' '{child}'")
        assert result.returncode != 0
    sibling = ROOT / "dist/stage-other"
    assert ps(f"Assert-SeparateBuildDirectories '{parent}' '{sibling}'").returncode == 0


def test_disk_guard_fails_before_any_build_for_impossible_budget():
    result = ps(f"Assert-StoreBuildDiskSpace '{ROOT}' 9000000000000000000")
    assert result.returncode != 0
    assert "existing artifacts preserved" in result.stderr


def test_existing_same_version_msix_is_not_replaced():
    dist = ROOT / "dist"
    dist.mkdir(exist_ok=True)
    with TemporaryDirectory(prefix="store-version-guard-", dir=dist) as tmp:
        output = Path(tmp) / "output"
        stage = Path(tmp) / "stage"
        issued = output / "msix" / "MaineFamilyLawLLM_9.0.2.0_x64.msix"
        issued.parent.mkdir(parents=True)
        issued.write_bytes(b"fictional already-issued package")
        result = ps(
            f"& '{ROOT / 'scripts/build-msix.ps1'}' -RepoRoot '{ROOT}' "
            f"-OutputRoot '{output}' -PackagingRoot '{stage}' "
            "-PackageVersion '9.0.2.0' -Offline -Unsigned"
        )
        assert result.returncode != 0
        assert "This Store version already has a local MSIX" in result.stderr
        assert issued.read_bytes() == b"fictional already-issued package"
        assert not stage.exists()


def test_archive_audit_checks_staged_and_delivered_paths():
    source = (ROOT / "scripts/build-msix.ps1").read_text(encoding="utf-8")
    before_move, after_move = source.split("Move-Item -LiteralPath $shortMsixPath")
    assert (
        "verify-archive --msix-path $shortMsixPath --seal $sealPath --output "
        '(Join-Path $evidenceRoot "sealed-msix-staged-archive-audit.json")'
    ) in before_move
    assert "verify-archive --msix-path $msixPath --seal $sealPath --output $archiveAudit" in after_move
    assert after_move.index("verify-archive") < after_move.index("MSIX build: PASS")


def test_all_entry_scripts_parse_and_use_shared_containment():
    for name in ("build-msix.ps1", "build-store-runtime.ps1", "provision-whisper-engine.ps1"):
        path = ROOT / "scripts" / name
        source = path.read_text(encoding="utf-8")
        assert "store-build-workspace.ps1" in source
        assert "Resolve-RepoBuildDirectory" in source
        result = ps(
            f"$tokens=$null; $errors=$null; "
            f"[System.Management.Automation.Language.Parser]::ParseFile('{path}', "
            "[ref]$tokens, [ref]$errors) | Out-Null; "
            "if ($errors.Count) { $errors | Out-String | Write-Error }"
        )
        assert result.returncode == 0, result.stderr
    build = (ROOT / "scripts/build-msix.ps1").read_text(encoding="utf-8")
    assert '$PackagingRoot = "C:\\mfl6"' not in build
    assert "Move-Item -LiteralPath $shortMsixPath" in build
    helper = HELPER.read_text(encoding="utf-8")
    assert "$env:PYINSTALLER_CONFIG_DIR = Join-Path $tempRoot 'pyinstaller'" in helper
