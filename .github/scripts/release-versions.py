#!/usr/bin/env python3
"""Print a Markdown table of the component versions built into the snap.

Usage: release-versions.py <dir>

<dir> holds these files, unpacked from the published snap:
  snap/manifest.yaml   parts with their source tags, primed stage-packages
  ovms/metadata.json   OpenVINO and GenAI versions and the toolkit revision
  gpu-runtime/VERSION  intel-compute-runtime-bundle tag

Every value comes from the snap itself, so the table describes exactly what
was published.
"""

import json
import re
import sys
from pathlib import Path

import yaml

# Part name -> label, in table order. Parts with a source-tag that are not
# listed here are added after them, under their part name.
PARTS = {
    "ovms": "OpenVINO Model Server",
    "gpu-runtime": "Intel compute runtime bundle",
    "opencv": "OpenCV",
    "onetbb": "oneTBB",
    "azure-sdk": "Azure SDK for C++",
}


def repo_link(source, tag):
    m = re.match(r"https://github\.com/([^/]+/[^/.]+)(?:\.git)?$", source or "")
    if not m:
        return source or ""
    return f"[{m[1]}](https://github.com/{m[1]}/tree/{tag})"


def toolkit_source(manifest, metadata):
    """Where the OpenVINO runtime came from: the pinned store revision (from
    metadata.json, falling back to the manifest's download URL or channel)."""
    src = metadata.get("OPENVINO source", "")
    if src:
        return src.removesuffix(" snap")
    part = manifest["parts"].get("openvino-toolkit-dev", {})
    m = re.search(r"_(\d+)\.snap$", part.get("source") or "")
    if m:
        return f"openvino-toolkit-2404 revision {m[1]}"
    return ", ".join(part.get("stage-snaps") or [])


def main(root):
    root = Path(root)
    manifest = yaml.safe_load((root / "snap/manifest.yaml").read_text())
    metadata = json.loads((root / "ovms/metadata.json").read_text())
    gpu_version = (root / "gpu-runtime/VERSION").read_text().strip()
    parts = manifest["parts"]
    toolkit = toolkit_source(manifest, metadata)

    rows = []
    tagged = [n for n in PARTS if n in parts] + sorted(
        n for n, p in parts.items() if p.get("source-tag") and n not in PARTS)
    for name in tagged:
        part = parts[name]
        tag = part.get("source-tag", "")
        if name == "gpu-runtime" and tag != gpu_version:
            sys.exit(f"gpu-runtime/VERSION ({gpu_version}) does not match "
                     f"the gpu-runtime part's source-tag ({tag})")
        version = tag
        if name == "onetbb" and "(" in metadata.get("oneTBB", ""):
            # e.g. "(tpause backoff disabled)"
            version += " " + metadata["oneTBB"][metadata["oneTBB"].index("("):]
        rows.append((PARTS.get(name, name), version, repo_link(part.get("source"), tag)))
        if name == "ovms":
            rows.append(("OpenVINO runtime", metadata["OPENVINO backend"], toolkit))
            rows.append(("OpenVINO GenAI", metadata["OPENVINO GenAI"], toolkit))

    out = ["| Component | Version | Source |", "|---|---|---|"]
    out += [f"| {c} | `{v}` | {s} |" for c, v, s in rows]

    packages = manifest.get("primed-stage-packages") or []
    if packages:
        out += ["", "Ubuntu packages bundled in `ovms/lib`:", "",
                "| Package | Version |", "|---|---|"]
        for pkg in sorted(packages):
            name, _, version = pkg.partition("=")
            out.append(f"| {name.split(':')[0]} | `{version}` |")

    out += ["", f"Base `{manifest['base']}`, built with snapcraft "
                f"`{manifest.get('snapcraft-version', 'unknown')}`."]
    print("\n".join(out))


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    main(sys.argv[1])
