"""Generate deterministic notices from the files PyInstaller actually froze."""

from __future__ import annotations

import argparse
import ast
import hashlib
import importlib.metadata
import json
import os
import platform
import sys
import sysconfig
from pathlib import Path
from typing import Any


LICENSE_PREFIXES = ("COPYING", "COPYRIGHT", "LICENSE", "NOTICE")


def _walk_strings(value: Any) -> set[str]:
    if isinstance(value, str):
        return {value}
    if isinstance(value, (list, tuple, set)):
        strings: set[str] = set()
        for item in value:
            strings.update(_walk_strings(item))
        return strings
    if isinstance(value, dict):
        strings = set()
        for key, item in value.items():
            strings.update(_walk_strings(key))
            strings.update(_walk_strings(item))
        return strings
    return set()


def _atomic_write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    temporary.write_text(content, encoding="utf-8")
    temporary.replace(path)


def _license_files(distribution: importlib.metadata.Distribution) -> list[tuple[str, Path]]:
    found: dict[str, Path] = {}
    for entry in distribution.files or ():
        name = Path(str(entry)).name.upper()
        if not name.startswith(LICENSE_PREFIXES):
            continue
        path = Path(distribution.locate_file(entry)).resolve()
        if path.is_file():
            found[str(entry)] = path
    return [(key, found[key]) for key in sorted(found, key=str.casefold)]


def _declared_license(metadata: importlib.metadata.PackageMetadata) -> str:
    expression = (metadata.get("License-Expression") or "").strip()
    if expression:
        return expression
    declared = (metadata.get("License") or "").strip()
    if declared and declared.upper() not in {"UNKNOWN", "N/A", "NONE"}:
        return declared
    classifiers = [
        item.removeprefix("License :: ").strip()
        for item in metadata.get_all("Classifier", [])
        if item.startswith("License :: ")
    ]
    return "; ".join(classifiers)


def _project_url(metadata: importlib.metadata.PackageMetadata) -> str:
    urls: dict[str, str] = {}
    for value in metadata.get_all("Project-URL", []):
        if "," in value:
            label, url = value.split(",", 1)
            urls[label.strip().casefold()] = url.strip()
    for label in ("source", "repository", "homepage", "home"):
        if urls.get(label):
            return urls[label]
    return (metadata.get("Home-page") or "").strip()


def _python_runtime() -> dict[str, Any]:
    standalone_root = Path(sys.base_prefix).parent
    metadata_path = standalone_root / "PYTHON.json"
    licenses_root = standalone_root / "licenses"
    if metadata_path.is_file() and licenses_root.is_dir():
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
        license_paths = sorted(licenses_root.glob("LICENSE*.txt"), key=lambda path: path.name.casefold())
        if not license_paths:
            raise RuntimeError(f"Standalone CPython license bundle is empty: {licenses_root}")
        provider = "astral-sh/python-build-standalone"
        distribution = "cpython"
        spdx_licenses = metadata.get("licenses", [])
        build_options = metadata.get("build_options", "")
        target_triple = metadata.get("target_triple", "")
        metadata_sha256 = hashlib.sha256(metadata_path.read_bytes()).hexdigest()
    else:
        version = f"python{sys.version_info.major}.{sys.version_info.minor}"
        prefix = Path(sys.base_prefix)
        candidates = (
            prefix / "lib" / version / "LICENSE.txt",
            prefix / "LICENSE.txt",
            Path(sysconfig.get_path("stdlib")) / "LICENSE.txt",
            prefix / "share" / "doc" / version / "copyright",
        )
        license_paths = list(dict.fromkeys(candidate.resolve() for candidate in candidates if candidate.is_file()))
        if not license_paths:
            raise RuntimeError(f"Could not locate the CPython license below {sys.base_prefix}")
        is_anaconda = "anaconda" in sys.version.casefold()
        provider = "anaconda" if is_anaconda else "system"
        distribution = "anaconda" if is_anaconda else "cpython"
        spdx_licenses = ["Python-2.0", "CNRI-Python"]
        build_options = ""
        target_triple = ""
        metadata_sha256 = ""

    return {
        "buildOptions": build_options,
        "compiler": platform.python_compiler(),
        "distribution": distribution,
        "implementation": platform.python_implementation(),
        "licenseFiles": [
            {
                "path": str(path.relative_to(standalone_root)) if path.is_relative_to(standalone_root) else path.name,
                "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                "text": path.read_text(encoding="utf-8", errors="replace").strip(),
            }
            for path in license_paths
        ],
        "machine": platform.machine(),
        "metadataSha256": metadata_sha256,
        "provider": provider,
        "spdxLicenses": spdx_licenses,
        "targetTriple": target_triple,
        "version": platform.python_version(),
    }


def build_inventory(analysis_path: Path) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    analysis = ast.literal_eval(analysis_path.read_text(encoding="utf-8"))
    frozen_paths = {
        Path(value).resolve()
        for value in _walk_strings(analysis)
        if os.path.isabs(value) and "site-packages" in Path(value).parts
    }

    components: list[dict[str, Any]] = []
    unresolved: list[str] = []
    for distribution in importlib.metadata.distributions():
        owned_paths = {
            Path(distribution.locate_file(entry)).resolve()
            for entry in distribution.files or ()
        }
        included = sorted(frozen_paths.intersection(owned_paths))
        if not included:
            continue

        metadata = distribution.metadata
        name = metadata.get("Name") or "unknown"
        license_paths = _license_files(distribution)
        declared_license = _declared_license(metadata)
        if not license_paths and not declared_license:
            unresolved.append(f"{name}=={distribution.version}")
        components.append(
            {
                "declaredLicense": declared_license,
                "licenseFiles": [
                    {
                        "path": relative_path,
                        "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                        "text": path.read_text(encoding="utf-8", errors="replace").strip(),
                    }
                    for relative_path, path in license_paths
                ],
                "name": name,
                "projectUrl": _project_url(metadata),
                "sourceFileCount": len(included),
                "version": distribution.version,
            }
        )

    if unresolved:
        raise RuntimeError(
            "Frozen distributions without license metadata or files: " + ", ".join(sorted(unresolved))
        )
    components.sort(key=lambda item: (item["name"].casefold(), item["version"]))
    if not components:
        raise RuntimeError("PyInstaller analysis did not map to any installed distributions")

    runtime = _python_runtime()
    return runtime, components


def speech_components(root: Path) -> list[dict[str, Any]]:
    """Read provenance from the converter directory that actually goes into the installer."""
    sources = root / "source"
    entries = json.loads((sources / "speech-ffmpeg-sources.json").read_text(encoding="utf-8"))
    build = root / "build-configuration.txt"
    if not (sources / "build-speech-ffmpeg.sh").is_file() or "--disable-gpl" not in build.read_text(encoding="utf-8"):
        raise RuntimeError("Packaged FFmpeg is missing its build script or LGPL configuration")

    components = []
    for entry in entries:
        archive = sources / entry["archive"]
        if archive.stat().st_size != entry["bytes"] or hashlib.sha256(archive.read_bytes()).hexdigest() != entry["sha256"]:
            raise RuntimeError(f"Packaged source archive does not match its pin: {archive.name}")
        licenses = []
        for name in entry["licenseFiles"]:
            path = root / name
            raw = path.read_bytes()
            licenses.append({"path": f"speech-ffmpeg/{name}", "sha256": hashlib.sha256(raw).hexdigest(),
                             "text": raw.decode("utf-8").strip()})
        components.append({
            "name": entry["name"],
            "version": entry["version"],
            "declaredLicense": entry["license"],
            "projectUrl": entry["project"],
            "sourceArchive": f"speech-ffmpeg/source/{archive.name}",
            "sourceSha256": entry["sha256"],
            "sourceUrl": entry["url"],
            "buildScript": "speech-ffmpeg/source/build-speech-ffmpeg.sh",
            "buildConfiguration": "speech-ffmpeg/build-configuration.txt",
            "licenseFiles": licenses,
        })
    if {component["name"] for component in components} != {"FFmpeg", "LAME"}:
        raise RuntimeError("Packaged speech converter is missing FFmpeg or LAME provenance")
    return components


def render_notices(runtime: dict[str, Any], components: list[dict[str, Any]],
                   native_components: list[dict[str, Any]]) -> str:
    lines = [
        "VortoOne Desktop Third-Party Notices",
        "======================================",
        "",
        "This file is generated from the source and metadata paths present in the",
        "PyInstaller Analysis table for the bundled core Gateway runtime.",
        "",
        f"Python runtime: {runtime['implementation']} {runtime['version']} ({runtime['distribution']}, {runtime['machine']})",
        f"Frozen Python distributions: {len(components)}",
        "",
    ]
    for license_file in runtime["licenseFiles"]:
        lines.extend(
            [
                f"--- {runtime['implementation']} runtime: {license_file['path']} ---",
                license_file["text"],
                "",
            ]
        )
    for component in components:
        lines.extend(
            [
                f"=== {component['name']} {component['version']} ===",
                f"Declared license: {component['declaredLicense'] or 'See bundled license text'}",
                f"Project: {component['projectUrl'] or 'Not declared in package metadata'}",
                f"Frozen source evidence: {component['sourceFileCount']} files",
                "",
            ]
        )
        if component["licenseFiles"]:
            for license_file in component["licenseFiles"]:
                lines.extend(
                    [
                        f"--- {license_file['path']} ---",
                        license_file["text"],
                        "",
                    ]
                )
        else:
            lines.extend([component["declaredLicense"], ""])
    for component in native_components:
        lines.extend([
            f"=== {component['name']} {component['version']} (speech converter) ===",
            f"Declared license: {component['declaredLicense']}",
            f"Project: {component['projectUrl']}",
            f"Corresponding source alongside this runtime: {component['sourceArchive']}",
            f"Original source: {component['sourceUrl']}",
            f"Source SHA-256: {component['sourceSha256']}",
            f"Build script: {component['buildScript']}",
            f"Build configuration: {component['buildConfiguration']}",
            "",
        ])
        for license_file in component["licenseFiles"]:
            lines.extend([f"--- {license_file['path']} ---", license_file["text"], ""])
    return "\n".join(lines).rstrip() + "\n"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--analysis", required=True, type=Path)
    parser.add_argument("--inventory", required=True, type=Path)
    parser.add_argument("--notices", required=True, type=Path)
    parser.add_argument("--speech-ffmpeg", type=Path)
    args = parser.parse_args()

    runtime, components = build_inventory(args.analysis)
    native_components = speech_components(args.speech_ffmpeg) if args.speech_ffmpeg is not None else []

    def inventory_component(component):
        return {**component, "licenseFiles": [
            {key: value for key, value in license_file.items() if key != "text"}
            for license_file in component["licenseFiles"]
        ]}

    inventory = {
        "componentCount": len(components),
        "components": [inventory_component(component) for component in components],
        "nativeComponents": [inventory_component(component) for component in native_components],
        "formatVersion": 1,
        "pythonRuntime": {
            key: value for key, value in runtime.items() if key != "licenseFiles"
        }
        | {
            "licenseFiles": [
                {key: value for key, value in license_file.items() if key != "text"}
                for license_file in runtime["licenseFiles"]
            ]
        },
    }
    _atomic_write(args.inventory, json.dumps(inventory, ensure_ascii=False, indent=2) + "\n")
    _atomic_write(args.notices, render_notices(runtime, components, native_components))
    print(f"Generated notices for {len(components)} frozen Python distributions")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
