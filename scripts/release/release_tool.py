#!/usr/bin/env python3
"""Zero-cost release management utility for ReconcileIQ (Phase 8A).

Provides stdlib-only SemVer tag validation, manifest parity checks, git changelog
generation, CycloneDX 1.5 JSON SBOM export, SHA-256 checksum manifests, and
release metadata packaging without external SaaS dependencies.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import json
import re
import subprocess
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]

SEMVER_TAG_RE = re.compile(
    r"^v(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)"
    r"(?:-((?:0|[1-9]\d*|\d*[a-zA-Z-][0-9a-zA-Z-]*)"
    r"(?:\.(?:0|[1-9]\d*|\d*[a-zA-Z-][0-9a-zA-Z-]*))*))?$"
)
_PYPROJECT_VERSION_RE = re.compile(r'^version\s*=\s*"([^"]+)"\s*$', re.MULTILINE)
_CONSTRAINT_REQ_RE = re.compile(r"^([A-Za-z0-9_.-]+)\s*(==|>=|<=|>|<|~=)?\s*([^\s;#]+)?")


def parse_semver_tag(tag: str) -> tuple[str, bool]:
    cleaned = tag.strip()
    match = SEMVER_TAG_RE.match(cleaned)
    if not match:
        raise ValueError(
            f"Invalid SemVer release tag '{tag}'. Expected 'vMAJOR.MINOR.PATCH' or "
            "'vMAJOR.MINOR.PATCH-prerelease' (e.g. 'v0.3.0' or 'v0.3.1-rc.1')."
        )
    version = cleaned[1:]
    is_prerelease = match.group(4) is not None
    return version, is_prerelease


def read_repo_versions(repo_root: Path = REPO_ROOT) -> dict[str, str]:
    version_file = (repo_root / "VERSION").read_text(encoding="utf-8").strip()
    pkg = json.loads((repo_root / "package.json").read_text(encoding="utf-8"))
    pkg_version = str(pkg.get("version") or "").strip()

    pyproject_text = (repo_root / "backend" / "pyproject.toml").read_text(encoding="utf-8")
    py_match = _PYPROJECT_VERSION_RE.search(pyproject_text)
    if not py_match:
        raise ValueError("Unable to parse version from backend/pyproject.toml")
    pyproject_version = py_match.group(1).strip()

    return {
        "VERSION": version_file,
        "package.json": pkg_version,
        "backend/pyproject.toml": pyproject_version,
    }


def validate_tag_parity(tag: str, repo_root: Path = REPO_ROOT) -> dict[str, object]:
    version, is_prerelease = parse_semver_tag(tag)
    versions = read_repo_versions(repo_root)
    mismatches = {name: val for name, val in versions.items() if val != version}
    if mismatches:
        details = ", ".join(f"{name}={val!r}" for name, val in sorted(versions.items()))
        raise ValueError(
            f"Release tag '{tag}' ({version}) does not match repository manifests ({details})."
        )
    return {
        "tag": tag.strip(),
        "version": version,
        "is_prerelease": is_prerelease,
        "manifests": versions,
    }


def _git_output(args: list[str], repo_root: Path = REPO_ROOT) -> str | None:
    try:
        proc = subprocess.run(
            ["git", *args],
            cwd=str(repo_root),
            check=False,
            capture_output=True,
            text=True,
        )
        if proc.returncode != 0:
            return None
        return proc.stdout.strip()
    except OSError:
        return None


def _categorize_commit_subject(subject: str) -> str:
    lower = subject.lower()
    if lower.startswith(("feat:", "feat(")):
        return "Features"
    if lower.startswith(("fix:", "fix(")):
        return "Fixes"
    if lower.startswith(("sec:", "security:", "security(", "hardening:")):
        return "Security & Hardening"
    if lower.startswith(("ci:", "ci(", "cd:", "release:", "ops:", "deploy:")):
        return "CI/CD & Operations"
    if lower.startswith(("docs:", "docs(")):
        return "Documentation"
    return "Other Changes"


def build_changelog_markdown(
    *,
    tag: str,
    repo_root: Path = REPO_ROOT,
    git_sha: str | None = None,
) -> str:
    version, is_prerelease = parse_semver_tag(tag)
    resolved_sha = (git_sha or _git_output(["rev-parse", "--short=12", "HEAD"], repo_root) or "unknown")

    tags_raw = _git_output(["tag", "--list", "v*", "--sort=-v:refname"], repo_root)
    prev_tag: str | None = None
    if tags_raw:
        for candidate in tags_raw.splitlines():
            cand = candidate.strip()
            if cand and cand != tag and SEMVER_TAG_RE.match(cand):
                prev_tag = cand
                break

    log_range = f"{prev_tag}..HEAD" if prev_tag else "HEAD"
    raw_log = _git_output(
        ["log", log_range, "--no-merges", "--pretty=format:%h\t%s"],
        repo_root,
    )

    sections: dict[str, list[str]] = {
        "Features": [],
        "Fixes": [],
        "Security & Hardening": [],
        "CI/CD & Operations": [],
        "Documentation": [],
        "Other Changes": [],
    }
    if raw_log:
        for line in raw_log.splitlines():
            if "\t" not in line:
                continue
            short_hash, subject = line.split("\t", 1)
            subject = subject.strip()
            if not subject:
                continue
            sections[_categorize_commit_subject(subject)].append(f"- {subject} (`{short_hash.strip()}`)")

    lines = [
        f"# ReconcileIQ {tag}",
        "",
        f"- **Version:** `{version}` ({'Pre-release' if is_prerelease else 'Release'})",
        f"- **Commit:** `{resolved_sha}`",
        f"- **Previous Tag:** `{prev_tag or 'initial release'}`",
        "",
        "## Changes",
        "",
    ]

    any_entries = False
    for heading, items in sections.items():
        if not items:
            continue
        any_entries = True
        lines.append(f"### {heading}")
        lines.extend(items)
        lines.append("")

    if not any_entries:
        lines.append("- Baseline versioned release packaging (no prior commit delta detected).")
        lines.append("")

    lines.extend(
        [
            "## Verification & Checksums",
            "",
            "Verify downloaded artifacts before loading images onto a deployment host:",
            "",
            "```bash",
            "sha256sum -c SHA256SUMS.txt",
            "```",
            "",
            "Container images included in the workflow release bundle:",
            f"- `reconcileiq-backend:{version}`",
            f"- `reconcileiq-frontend:{version}`",
            "",
        ]
    )
    return "\n".join(lines)


def _cyclonedx_document(
    *,
    component_name: str,
    version: str,
    components: list[dict[str, object]],
) -> dict[str, object]:
    return {
        "bomFormat": "CycloneDX",
        "specVersion": "1.5",
        "serialNumber": f"urn:uuid:{uuid.uuid4()}",
        "version": 1,
        "metadata": {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "component": {
                "type": "application",
                "name": component_name,
                "version": version,
            },
        },
        "components": components,
    }


def generate_frontend_sbom(version: str, repo_root: Path = REPO_ROOT) -> dict[str, object]:
    lock = json.loads((repo_root / "package-lock.json").read_text(encoding="utf-8"))
    packages = lock.get("packages", {})
    components: list[dict[str, object]] = []
    seen: set[tuple[str, str]] = set()
    for pkg_path, info in sorted(packages.items()):
        if not pkg_path or not isinstance(info, dict):
            continue
        pkg_name = info.get("name")
        if not pkg_name:
            parts = pkg_path.split("node_modules/")
            pkg_name = parts[-1] if parts else pkg_path
        pkg_ver = str(info.get("version") or "").strip()
        if not pkg_name or not pkg_ver:
            continue
        key = (str(pkg_name), pkg_ver)
        if key in seen:
            continue
        seen.add(key)
        entry: dict[str, object] = {
            "type": "library",
            "name": str(pkg_name),
            "version": pkg_ver,
            "purl": f"pkg:npm/{pkg_name}@{pkg_ver}",
        }
        if info.get("license"):
            entry["licenses"] = [{"license": {"id": str(info["license"])}}]
        components.append(entry)

    return _cyclonedx_document(
        component_name="reconcileiq-frontend",
        version=version,
        components=components,
    )


def _parse_constraints_components(constraints_path: Path) -> list[dict[str, object]]:
    components: list[dict[str, object]] = []
    if not constraints_path.is_file():
        return components
    for line in constraints_path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        match = _CONSTRAINT_REQ_RE.match(stripped)
        if not match:
            continue
        name = match.group(1)
        op = match.group(2) or ""
        ver = match.group(3) or "constrained"
        components.append(
            {
                "type": "library",
                "name": name,
                "version": ver if op == "==" else f"{op}{ver}".strip(),
                "purl": f"pkg:pypi/{name.lower()}@{ver}" if op == "==" else f"pkg:pypi/{name.lower()}",
            }
        )
    return components


def generate_backend_sbom(version: str, repo_root: Path = REPO_ROOT) -> dict[str, object]:
    constraints_path = repo_root / "backend" / "constraints.txt"
    constraint_names = {
        c["name"].lower()  # type: ignore[union-attr]
        for c in _parse_constraints_components(constraints_path)
    }

    components: list[dict[str, object]] = []
    seen: set[tuple[str, str]] = set()
    try:
        dists = list(importlib.metadata.distributions())
    except Exception:
        dists = []

    for dist in dists:
        meta_name = (dist.metadata.get("Name") or "").strip()
        dist_ver = (dist.version or "").strip()
        if not meta_name or not dist_ver:
            continue
        if meta_name.lower() == "reconcileiq-backend":
            continue
        if constraint_names and meta_name.lower() not in constraint_names:
            # Also include transitive deps when running inside an installed backend environment
            pass
        key = (meta_name.lower(), dist_ver)
        if key in seen:
            continue
        seen.add(key)
        components.append(
            {
                "type": "library",
                "name": meta_name,
                "version": dist_ver,
                "purl": f"pkg:pypi/{meta_name.lower()}@{dist_ver}",
            }
        )

    # Fallback / supplement from constraints.txt when executed in minimal Python environment
    if not any(c["name"].lower() == "fastapi" for c in components):  # type: ignore[union-attr]
        components = _parse_constraints_components(constraints_path)

    components.sort(key=lambda item: str(item["name"]).lower())
    return _cyclonedx_document(
        component_name="reconcileiq-backend",
        version=version,
        components=components,
    )


def compute_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65_536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def write_checksums(artifact_dir: Path, output_file: Path) -> Path:
    lines: list[str] = []
    for item in sorted(artifact_dir.iterdir(), key=lambda p: p.name):
        if not item.is_file() or item.resolve() == output_file.resolve():
            continue
        lines.append(f"{compute_sha256(item)}  {item.name}")
    output_file.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
    return output_file


def write_release_manifest(
    *,
    version: str,
    tag: str,
    git_sha: str,
    build_date: str,
    artifact_dir: Path,
    output_file: Path,
) -> Path:
    files: list[dict[str, object]] = []
    for item in sorted(artifact_dir.iterdir(), key=lambda p: p.name):
        if not item.is_file() or item.resolve() == output_file.resolve():
            continue
        files.append(
            {
                "filename": item.name,
                "size_bytes": item.stat().st_size,
                "sha256": compute_sha256(item),
            }
        )

    manifest = {
        "schema_version": "1.0",
        "application": "reconcileiq",
        "version": version,
        "tag": tag,
        "git_sha": git_sha,
        "build_date": build_date,
        "images": [
            f"reconcileiq-backend:{version}",
            f"reconcileiq-frontend:{version}",
        ],
        "artifacts": files,
    }
    output_file.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return output_file


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="ReconcileIQ Phase 8 release automation CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    p_val = sub.add_parser("validate-tag", help="Validate SemVer tag and manifest parity")
    p_val.add_argument("tag")

    p_log = sub.add_parser("generate-changelog", help="Generate Markdown release notes")
    p_log.add_argument("--tag", required=True)
    p_log.add_argument("--git-sha", default=None)
    p_log.add_argument("--output", required=True)

    p_sbom = sub.add_parser("generate-sbom", help="Generate CycloneDX 1.5 SBOM JSON files")
    p_sbom.add_argument("--version", required=True)
    p_sbom.add_argument("--output-dir", required=True)

    p_sum = sub.add_parser("write-checksums", help="Generate SHA256SUMS.txt for release artifacts")
    p_sum.add_argument("--dir", required=True)
    p_sum.add_argument("--output", required=True)

    p_man = sub.add_parser("write-manifest", help="Generate release-manifest.json")
    p_man.add_argument("--version", required=True)
    p_man.add_argument("--tag", required=True)
    p_man.add_argument("--git-sha", required=True)
    p_man.add_argument("--build-date", required=True)
    p_man.add_argument("--dir", required=True)
    p_man.add_argument("--output", required=True)

    args = parser.parse_args(argv)

    try:
        if args.command == "validate-tag":
            result = validate_tag_parity(args.tag)
            print(json.dumps(result, indent=2))
            return 0
        if args.command == "generate-changelog":
            md = build_changelog_markdown(tag=args.tag, git_sha=args.git_sha)
            out = Path(args.output)
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(md, encoding="utf-8")
            print(f"Wrote release notes to {out}")
            return 0
        if args.command == "generate-sbom":
            out_dir = Path(args.output_dir)
            out_dir.mkdir(parents=True, exist_ok=True)
            fe_bom = generate_frontend_sbom(args.version)
            be_bom = generate_backend_sbom(args.version)
            (out_dir / f"reconcileiq-frontend-{args.version}.cdx.json").write_text(
                json.dumps(fe_bom, indent=2) + "\n", encoding="utf-8"
            )
            (out_dir / f"reconcileiq-backend-{args.version}.cdx.json").write_text(
                json.dumps(be_bom, indent=2) + "\n", encoding="utf-8"
            )
            print(f"Generated CycloneDX SBOMs in {out_dir}")
            return 0
        if args.command == "write-checksums":
            out = write_checksums(Path(args.dir), Path(args.output))
            print(f"Wrote checksums to {out}")
            return 0
        if args.command == "write-manifest":
            out = write_release_manifest(
                version=args.version,
                tag=args.tag,
                git_sha=args.git_sha,
                build_date=args.build_date,
                artifact_dir=Path(args.dir),
                output_file=Path(args.output),
            )
            print(f"Wrote release manifest to {out}")
            return 0
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
