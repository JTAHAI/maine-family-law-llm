"""Helpers for resolving and launching the installed Windows package."""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
from dataclasses import asdict, dataclass
from pathlib import Path, PureWindowsPath
from urllib.parse import unquote
from zipfile import ZipFile
from defusedxml import ElementTree
from typing import Any

from .version import APP_EXECUTABLE_NAME, PACKAGE_VERSION


def run_package_query(command: str, package_name: str) -> subprocess.CompletedProcess | None:
    """Run a fixed package query with its selector passed separately as data."""
    if re.fullmatch(r"[A-Za-z0-9.-]{3,50}", package_name) is None:
        raise ValueError("Invalid Windows package identity name")
    try:
        return subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", command],
            env={**os.environ, "FAMILY_LAW_PACKAGE_QUERY": package_name},
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.TimeoutExpired):
        return None

DEFAULT_PACKAGE_NAME = "TAHAIWebServices.MaineFamilyLawLLM"


def query_package_registration(package_name: str = DEFAULT_PACKAGE_NAME) -> dict[str, str]:
    command = (
        "$pkg = Get-AppxPackage -Name $env:FAMILY_LAW_PACKAGE_QUERY -ErrorAction SilentlyContinue | "
        "Select-Object -First 1 PackageFullName,InstallLocation,Publisher,"
        "@{Name='SignatureKind';Expression={[string]$_.SignatureKind}},@{Name='Version';Expression={[string]$_.Version}}; "
        "if ($pkg) { $pkg | ConvertTo-Json -Compress }"
    )
    completed = run_package_query(command, package_name)
    if completed is None or completed.returncode != 0:
        return {}
    try:
        payload = json.loads(completed.stdout)
    except json.JSONDecodeError:
        return {}
    fields = ("PackageFullName", "InstallLocation", "Version")
    if not isinstance(payload, dict) or not all(
        isinstance(payload.get(key), str) and payload[key].strip() for key in fields
    ):
        return {}
    if not payload["PackageFullName"].casefold().startswith(package_name.casefold() + "_"):
        return {}
    return {key: payload[key] for key in (*fields, "Publisher", "SignatureKind") if isinstance(payload.get(key), str)}


@dataclass(frozen=True)
class InstalledRuntimeResolution:
    package_name: str
    package_full_name: str
    install_location: str
    version: str
    executable_path: str
    source: str
    available: bool

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def require_installed_candidate(msix: Path, digest: str, *, isolated: bool) -> InstalledRuntimeResolution:
    """Bind a disposable Windows registration to a pinned archive, never to dist/runtime."""
    if not isolated:
        raise ValueError("isolated registration required")
    runtime = resolve_installed_runtime_executable()
    if not runtime or not runtime.available or runtime.source != "appx_package":
        raise ValueError("installed registration required")
    registration = query_package_registration()
    root = Path(runtime.install_location).resolve(strict=True)
    if (runtime.version != PACKAGE_VERSION or registration.get("Version") != runtime.version
            or registration.get("PackageFullName") != runtime.package_full_name
            or registration.get("InstallLocation") != runtime.install_location
            or not registration.get("Publisher") or registration.get("SignatureKind") not in {"Store", "Developer", "Enterprise"}
            or Path(runtime.executable_path).resolve(strict=True) != root / APP_EXECUTABLE_NAME):
        raise ValueError("installed registration mismatch")
    with msix.open("rb") as handle:
        if hashlib.file_digest(handle, "sha256").hexdigest() != digest.lower():
            raise ValueError("MSIX digest mismatch")
        handle.seek(0)
        with ZipFile(handle) as archive:
            identity = ElementTree.fromstring(archive.read("AppxManifest.xml")).find("{*}Identity")
            if (identity is None or identity.get("Name") != DEFAULT_PACKAGE_NAME
                    or identity.get("Version") != PACKAGE_VERSION or identity.get("ProcessorArchitecture") != "x64"
                    or identity.get("Publisher") != registration["Publisher"]):
                raise ValueError("MSIX identity mismatch")
            seen = set()
            for entry in archive.infolist():
                if entry.is_dir() or entry.filename in {"AppxSignature.p7x", "AppxBlockMap.xml", "[Content_Types].xml",
                                                         "AppxMetadata/CodeIntegrity.cat"}:
                    continue
                name = PureWindowsPath(unquote(entry.filename))
                if (name.anchor or ".." in name.parts or ":" in str(name) or name in seen):
                    raise ValueError("invalid MSIX payload path")
                seen.add(name)
                file = root.joinpath(*name.parts)
                if not file.is_file() or file.resolve() != file or file.stat().st_size != entry.file_size:
                    raise ValueError("installed payload missing or changed")
                with archive.open(entry) as packed, file.open("rb") as installed:
                    if hashlib.file_digest(packed, "sha256").digest() != hashlib.file_digest(installed, "sha256").digest():
                        raise ValueError("installed payload mismatch")
            if PureWindowsPath(APP_EXECUTABLE_NAME) not in seen:
                raise ValueError("missing executable in payload")
    return runtime


def _fallback_runtime_executable(fallback_runtime_root: Path | None = None) -> Path | None:
    candidates: list[Path] = []
    env_root = str(os.environ.get("MFL_RUNTIME_ROOT") or "").strip()
    if env_root:
        candidates.append(Path(env_root))
    if fallback_runtime_root is not None:
        candidates.append(Path(fallback_runtime_root))
    repo_runtime = Path(__file__).resolve().parents[2] / "dist" / "store" / "runtime"
    candidates.append(repo_runtime)
    for root in candidates:
        exe = root / APP_EXECUTABLE_NAME
        if exe.is_file():
            return exe
    return None


def resolve_installed_runtime_executable(
    package_name: str = DEFAULT_PACKAGE_NAME,
    *,
    fallback_runtime_root: Path | None = None,
) -> InstalledRuntimeResolution:
    """Resolve the installed Store package executable, or fall back to the bundled runtime."""

    registration = query_package_registration(package_name)
    if registration:
        exe = Path(registration["InstallLocation"]) / APP_EXECUTABLE_NAME
        if exe.is_file():
            return InstalledRuntimeResolution(
                package_name=package_name,
                package_full_name=registration["PackageFullName"],
                install_location=registration["InstallLocation"],
                version=registration["Version"],
                executable_path=str(exe),
                source="appx_package",
                available=True,
            )

    fallback_exe = _fallback_runtime_executable(fallback_runtime_root)
    if fallback_exe is not None:
        return InstalledRuntimeResolution(
            package_name=package_name,
            package_full_name="",
            install_location=str(fallback_exe.parent),
            version="",
            executable_path=str(fallback_exe),
            source="bundled_runtime",
            available=False,
        )

    return InstalledRuntimeResolution(
        package_name=package_name,
        package_full_name="",
        install_location="",
        version="",
        executable_path="",
        source="unresolved",
        available=False,
    )
