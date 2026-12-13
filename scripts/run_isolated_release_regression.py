"""Run every collected test in sequential fresh interpreters with coverage accounting.

Evidence and the single owned fixture root stay in repository dist. Authority
tests must supply synthetic repo identities rather than use external scratch.
No tests are deselected or retried to manufacture a passing aggregate.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def junit_identity(nodeid: str) -> tuple[str, str]:
    module, separator, tail = nodeid.partition("::")
    if not separator or not module.endswith(".py"):
        raise ValueError(f"Invalid collected test ID: {nodeid}")
    before, bracket, parameters = tail.partition("[")
    parts = before.split("::")
    classname = module[:-3].replace("/", ".").replace("\\", ".")
    if len(parts) > 1:
        classname += "." + ".".join(parts[:-1])
    return classname, parts[-1] + bracket + parameters


def audit_junit(path: Path, expected: list[str]) -> dict:
    cases = list(ET.parse(path).getroot().iter("testcase"))
    expected_keys = Counter(junit_identity(nodeid) for nodeid in expected)
    actual_keys = Counter((case.get("classname", ""), case.get("name", "")) for case in cases)
    failures = [
        f"{case.get('classname')}::{case.get('name')}"
        for case in cases
        if case.find("failure") is not None or case.find("error") is not None
    ]
    skips = [
        {
            "test": f"{case.get('classname')}::{case.get('name')}",
            "reason": case.find("skipped").get("message", ""),
        }
        for case in cases
        if case.find("skipped") is not None
    ]
    return {
        "coverage_matches_collection": actual_keys == expected_keys,
        "tests": len(cases),
        "failed_or_error": len(failures),
        "passed": len(cases) - len(failures) - len(skips),
        "skipped": len(skips),
        "failures": failures,
        "skip_reasons": skips,
        "report_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
    }


def partition_modules(nodeids: list[str], limit: int) -> list[list[str]]:
    modules: dict[str, list[str]] = {}
    for nodeid in nodeids:
        modules.setdefault(nodeid.partition("::")[0], []).append(nodeid)
    batches: list[list[str]] = []
    current: list[str] = []
    for items in modules.values():
        if current and len(current) + len(items) > limit:
            batches.append(current)
            current = []
        current.extend(items)
    if current:
        batches.append(current)
    return batches


def write_report(path: Path, payload: dict) -> None:
    path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def fixture_workspace(output: Path):
    directory = output.resolve(strict=True)
    dist = (ROOT / "dist").resolve()
    if directory == dist or not directory.is_relative_to(dist):
        raise ValueError("Fixture storage must remain in repository dist")
    return tempfile.TemporaryDirectory(prefix="fixtures-", dir=directory)


def fixture_environment(parent: dict, workspace: Path) -> dict:
    """Do not inherit a developer's pytest selection, temp roots or app profile."""
    env = parent.copy()
    env.pop("PYTEST_ADDOPTS", None)
    paths = {
        "tmp": ("TEMP", "TMP", "TMPDIR"),
        "cache": ("XDG_CACHE_HOME",),
        "cache/pip": ("PIP_CACHE_DIR",),
        "cache/ruff": ("RUFF_CACHE_DIR",),
        "cache/pyinstaller": ("PYINSTALLER_CONFIG_DIR",),
        "cache/hf": ("HF_HOME",),
        "cache/fixtures": ("MFL_FIXTURE_CACHE_ROOT",),
        "profile/runtime": ("MFL_RUNTIME_ROOT",),
        "profile/vault": ("MFL_VAULT_KEY_ROOT",),
        "cache/torch": ("TORCH_HOME",),
        "profile/local": ("LOCALAPPDATA",),
        "profile/roaming": ("APPDATA",),
        "profile/config": ("XDG_CONFIG_HOME",),
        "profile/data": ("XDG_DATA_HOME",),
    }
    for child, keys in paths.items():
        path = workspace / child
        path.mkdir(parents=True, exist_ok=True)
        for key in keys:
            env[key] = str(path)
    return env


def snapshot_source(output: Path) -> tuple[Path, dict]:
    """Use a real, small source identity with sibling authority fixtures.

    Never copy ignored build/model caches or use links back to writable source.
    Each byte is hashed so this remains verification of the dirty worktree,
    rather than an untraceable clean checkout or a weakened authority guard.
    """
    output = output.resolve(strict=True)
    if not output.is_relative_to((ROOT / "dist").resolve()):
        raise ValueError("Source snapshot must stay in repository dist")
    listed = subprocess.check_output(
        ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"], cwd=ROOT,
    ).decode("utf-8").split("\0")
    files = []
    total = 0
    for relative in sorted(set(filter(None, listed))):
        path = ROOT / relative
        if not path.exists():  # Preserve tracked deletions from the worktree.
            continue
        resolved = path.resolve(strict=True)
        if (
            not resolved.is_relative_to(ROOT.resolve())
            or Path(relative).parts[0] in {"dist", ".git"}
            or any(
                item.is_symlink() or getattr(item, "is_junction", lambda: False)()
                for item in (path, *path.parents)
                if item.is_relative_to(ROOT)
            )
        ):
            raise ValueError("Source snapshot contains forbidden link or path")
        if path.is_file():
            files.append((relative, path))
            total += path.stat().st_size
    if total > 256 * 1024**2 or shutil.disk_usage(output).free < total + 1024**3:
        raise ValueError("Source snapshot exceeds bounded disk budget")
    snapshot = output / "source-snapshot"
    snapshot.mkdir()
    rows = []
    digest = hashlib.sha256()
    for relative, source in files:
        destination = snapshot / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, destination)
        file_hash = hashlib.sha256(destination.read_bytes()).hexdigest()
        size = destination.stat().st_size
        rows.append({"path": relative, "size": size, "sha256": file_hash})
        digest.update(f"{relative}\0{size}\0{file_hash}\n".encode())
    proof = {
        "source": str(ROOT), "snapshot": str(snapshot), "bytes": total,
        "files": rows, "tree_sha256": digest.hexdigest(),
        "includes_uncommitted_source": True, "includes_ignored_model_or_build_data": False,
    }
    write_report(output / "source-snapshot.json", proof)
    return snapshot, proof


def stop_owned_test_process(process, env: dict) -> None:
    """Stop only the launched test tree, including Windows venv children."""
    if sys.platform == "win32":
        result = subprocess.run(
            ["taskkill", "/PID", str(process.pid), "/T", "/F"],
            cwd=ROOT, env=env, capture_output=True, timeout=20, check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if result.returncode != 0 and process.poll() is None:
            raise RuntimeError("Unable to stop owned test process tree")
    else:
        # Only run_command's own session: the launcher, pytest and their
        # workers must not outlive cancellation or hold fixture files open.
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            if process.poll() is None:
                raise RuntimeError("Unable to stop owned test process group")
    process.wait(timeout=15)


def run_command(
    command: list[str], log: Path, timeout: int, env: dict, *, cwd: Path | None = None
) -> dict:
    started = time.monotonic()
    peak_rss = 0
    try:
        import psutil
    except ImportError:
        psutil = None
    with log.open("w", encoding="utf-8") as output:
        process = subprocess.Popen(
            command,
            cwd=cwd or ROOT,
            env=env,
            stdout=output,
            stderr=subprocess.STDOUT,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            start_new_session=sys.platform != "win32",
        )
        timed_out = False
        try:
            last_progress = started
            while process.poll() is None:
                if psutil is not None:
                    try:
                        peak_rss = max(peak_rss, psutil.Process(process.pid).memory_info().rss)
                    except psutil.Error:
                        pass
                now = time.monotonic()
                if now - started >= timeout:
                    timed_out = True
                    break
                if now - last_progress >= 30:
                    print(f"Still running {log.stem}: {now - started:.0f}s", flush=True)
                    last_progress = now
                try:
                    process.wait(timeout=min(1, timeout - (now - started)))
                except subprocess.TimeoutExpired:
                    pass
        finally:
            # Includes Ctrl-C/SystemExit. Reap before closing logs or releasing
            # temporary workspaces, and surface any cleanup failure.
            if process.poll() is None:
                stop_owned_test_process(process, env)
    return {
        "exit_code": process.returncode,
        "timed_out": timed_out,
        "seconds": round(time.monotonic() - started, 3),
        "peak_sampled_parent_rss": peak_rss,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--batch-tests", type=int, default=250)
    parser.add_argument("--batch-timeout", type=int, default=1800)
    parser.add_argument("--collection-timeout", type=int, default=600)
    parser.add_argument("--snapshot-source", action="store_true")
    args = parser.parse_args()
    output = args.output.resolve()
    if not output.is_relative_to(ROOT / "dist") or output == ROOT / "dist":
        parser.error("Evidence must be a dedicated repository dist child")
    if output.exists() or args.batch_tests < 1 or min(args.batch_timeout, args.collection_timeout) < 60:
        parser.error("Use a new evidence directory and positive batch limits")
    output.mkdir(parents=True)
    source_root, snapshot = snapshot_source(output) if args.snapshot_source else (ROOT, None)
    env = os.environ.copy()
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONPATH"] = str(source_root) + os.pathsep + str(source_root / "src")
    env["PATH"] = str(Path(sys.executable).parent) + os.pathsep + env.get("PATH", "")
    collection_log = output / "collection.log"
    with fixture_workspace(output) as collection_temp:
        collection_dir = Path(collection_temp)
        collection_env = fixture_environment(env, collection_dir)
        collection_command = [
            sys.executable, "-m", "pytest", "-o", "addopts=", "--collect-only", "-q", "-rs", "--color=no",
            "-o", f"cache_dir={collection_dir / 'pytest-cache'}",
            f"--basetemp={collection_dir / 'pytest-tmp'}",
        ]
        collected = run_command(
            collection_command, collection_log, args.collection_timeout, collection_env,
            cwd=source_root,
        )
    lines = collection_log.read_text(encoding="utf-8", errors="replace").splitlines()
    # A missing import can skip a whole module before a single test ID exists.
    # Such a gap is not an ordinary test-level skip and must block coverage.
    collection_skips = [line.strip() for line in lines if line.lstrip().startswith("SKIPPED ")]
    nodeids = [
        line.strip()
        for line in lines
        if line.startswith(("tests/", "tests\\")) and "::" in line
    ]
    report = {
        "schema": "mfl.isolated-full-regression.v1",
        "status": "running",
        "python": sys.version,
        "interpreter": sys.executable,
        "git_head": subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=ROOT, text=True
        ).strip(),
        "collection_command": collection_command,
        "collection_exit": collected["exit_code"],
        "collection_skips": collection_skips,
        "collection_timed_out": collected["timed_out"],
        "collection_seconds": collected["seconds"],
        "collected": len(nodeids),
        "collection_sha256": hashlib.sha256("\n".join(nodeids).encode()).hexdigest(),
        "batches": [],
        "retries": 0,
        "deselections": 0,
        "source_root": str(source_root),
        "source_snapshot_tree_sha256": snapshot["tree_sha256"] if snapshot else None,
        "legal_or_installed_app_certification": False,
    }
    report_path = output / "summary.json"
    if (collected["timed_out"] or collected["exit_code"] or collection_skips
            or not nodeids or len(nodeids) != len(set(nodeids))):
        report["status"] = "collection_timed_out" if collected["timed_out"] else "collection_failed"
        report["temporary_fixture_root_removed"] = not Path(collection_temp).exists()
        write_report(report_path, report)
        return 1
    write_report(output / "collection.json", {"nodeids": nodeids})
    write_report(report_path, report)
    batches = partition_modules(nodeids, args.batch_tests)
    started = time.monotonic()
    # Owned, ephemeral fixture storage only; never reuse or delete user paths.
    with fixture_workspace(output) as temporary:
        for index, expected in enumerate(batches, 1):
            name = f"batch-{index:02d}"
            batch_dir = Path(temporary) / name
            batch_env = fixture_environment(env, batch_dir)
            argfile = output / f"{name}.args"
            argfile.write_text("\n".join(expected) + "\n", encoding="utf-8")
            junit = output / f"{name}.xml"
            command = [
                sys.executable,
                "-m",
                "pytest",
                "-o",
                "addopts=",
                "-q",
                "--tb=short",
                "@" + str(argfile),
                "-o", f"cache_dir={batch_dir / 'pytest-cache'}",
                f"--basetemp={batch_dir / 'pytest-tmp'}",
                "--junitxml=" + str(junit),
            ]
            print(f"Starting {name}/{len(batches)}: {len(expected)} tests", flush=True)
            result = run_command(
                command, output / f"{name}.log", args.batch_timeout, batch_env, cwd=source_root
            )
            result.update(name=name, command=command, expected=len(expected))
            try:
                result.update(audit_junit(junit, expected))
            except (OSError, ET.ParseError) as exc:
                result.update(
                    junit_error=type(exc).__name__,
                    coverage_matches_collection=False,
                    tests=0,
                    passed=0,
                    failed_or_error=0,
                    skipped=0,
                )
            report["batches"].append(result)
            write_report(report_path, report)
            print(
                f"Finished {name}: exit={result['exit_code']}, "
                f"passed={result['passed']}, failed={result['failed_or_error']}, "
                f"skipped={result['skipped']}",
                flush=True,
            )
    report["temporary_fixture_root_removed"] = not Path(temporary).exists()
    report["seconds"] = round(time.monotonic() - started, 3)
    report["totals"] = {
        key: sum(row[key] for row in report["batches"])
        for key in ("tests", "passed", "failed_or_error", "skipped")
    }
    report["status"] = (
        "pass"
        if all(
            row["exit_code"] == 0 and not row["timed_out"] and row["coverage_matches_collection"]
            and row["failed_or_error"] == 0
            for row in report["batches"]
        )
        and report["totals"]["tests"] == len(nodeids)
        else "fail"
    )
    write_report(report_path, report)
    print(json.dumps({"status": report["status"], **report["totals"]}), flush=True)
    return 0 if report["status"] == "pass" else 1


if __name__ == "__main__":
    raise SystemExit(main())
