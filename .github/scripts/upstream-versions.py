#!/usr/bin/env python3
"""Work out the upstream versions snap/snapcraft.yaml should build, and update
it in place.

The OVMS release decides everything else, because OVMS pins its dependencies:

  ovms part           newest stable openvinotoolkit/model_server tag (vX.Y[.Z])
  openvino-toolkit    the openvino-toolkit-2604 revision on latest/stable
                      (TOOLKIT_TRACK; set it to None to use <major>/stable),
                      which must have the OpenVINO version OVMS pins
                      (versions.mk). The part is pinned to that revision's
                      store download URL and sha3-384. If the track doesn't
                      have that version yet, OVMS (and its deps) and the
                      toolkit pin stay where they are and a warning is printed.
  opencv part         ARG OPENCV_VERSION in OVMS Dockerfile.ubuntu
  azure-sdk part      azure-storage-blobs_* tag in OVMS Dockerfile.ubuntu
  onetbb part         oneTBB release that OpenVINO's cmake/dependencies.cmake
                      downloads for Linux x86_64
  gpu-runtime part    newest canonical/intel-compute-runtime-bundle tag (not
                      pinned by OVMS; the driver OVMS ships in its own GPU
                      image is reported for reference)

Usage: upstream-versions.py [snapcraft.yaml]
Prints a summary and, when run in GitHub Actions, writes outputs to
$GITHUB_OUTPUT: update (true/false), ovms_tag, openvino_version, summary
(multi-line Markdown table). Uses $GH_TOKEN for the GitHub API if set.
"""
import http.client
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request

YAML = sys.argv[1] if len(sys.argv) > 1 else "snap/snapcraft.yaml"
TOOLKIT = "openvino-toolkit-2604"
# openvino-toolkit-2604 only has the latest track for now. None means the
# <OpenVINO major>/stable track, as openvino-toolkit-2404 uses.
TOOLKIT_TRACK = "latest"

# The Snap Store (and GitHub) API fail transiently, so retry with exponential
# backoff: waits of 30, 60, 120, 240 and 480 s (about 15 minutes) before giving
# up. The workflow doesn't need to be fast.
ATTEMPTS = 6
FIRST_DELAY = 30
MAX_DELAY = 600


def transient(err):
    """Network errors, timeouts, 5xx and 429 are worth retrying; other HTTP
    errors (e.g. 404) are real and fail at once."""
    if isinstance(err, urllib.error.HTTPError):
        return err.code >= 500 or err.code == 429
    return isinstance(err, (urllib.error.URLError, http.client.HTTPException, TimeoutError, ConnectionError))


def get(url, raw=True):
    headers = {"User-Agent": "upstream-versions"}
    if "api.github.com" in url:
        headers["Accept"] = "application/vnd.github.raw" if raw else "application/vnd.github+json"
        if os.environ.get("GH_TOKEN"):
            headers["Authorization"] = "Bearer " + os.environ["GH_TOKEN"]
    if "api.snapcraft.io" in url:
        headers["Snap-Device-Series"] = "16"
    delay = FIRST_DELAY
    for attempt in range(1, ATTEMPTS + 1):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=60) as r:
                return r.read().decode()
        except Exception as err:
            if attempt == ATTEMPTS or not transient(err):
                raise
            print(f"GET {url} failed: {err} (attempt {attempt}/{ATTEMPTS}), retrying in {delay}s", file=sys.stderr)
            time.sleep(delay)
            delay = min(delay * 2, MAX_DELAY)


def gh_file(repo, path, ref):
    return get(f"https://api.github.com/repos/{repo}/contents/{path}?ref={ref}")


def gh_tags(repo):
    tags, page = [], 1
    while True:
        batch = json.loads(get(f"https://api.github.com/repos/{repo}/tags?per_page=100&page={page}", raw=False))
        tags += [t["name"] for t in batch]
        if len(batch) < 100:
            return tags
        page += 1


def vkey(v):
    return tuple(int(x) for x in re.findall(r"\d+", v))


def search(pattern, text, what):
    m = re.search(pattern, text)
    if not m:
        sys.exit(f"ERROR: could not find {what}")
    return m.group(1)


# --- snapcraft.yaml helpers -------------------------------------------------
def part_block(text, part):
    m = re.search(rf"(?ms)^  {re.escape(part)}:\n.*?(?=^  \S|^\S|\Z)", text)
    if not m:
        sys.exit(f"ERROR: part {part} not found in {YAML}")
    return m


def get_tag(text, part):
    return search(r"(?m)^    source-tag:\s*\"?([^\"\s]+)\"?", part_block(text, part).group(0), f"{part} source-tag")


def set_tag(text, part, tag):
    m = part_block(text, part)
    block = re.sub(r"(?m)^(    source-tag:\s*)(\"?)[^\"\s]+(\"?)", lambda x: f"{x.group(1)}{x.group(2)}{tag}{x.group(3)}", m.group(0), count=1)
    return text[: m.start()] + block + text[m.end():]


# --- resolve ------------------------------------------------------------------
def gpu_driver(makefile, versions):
    """Ubuntu 26.04 GPU driver: GPU_DRIVER_VERSION_UBUNTU26 in versions.mk
    (2026.5 onwards; earlier releases have no 26.04 build)."""
    return search(r"(?m)^GPU_DRIVER_VERSION_UBUNTU26\s*\?=\s*(\S+)", versions, "Ubuntu 26.04 GPU driver version")


def ovms_deps(tag):
    """Versions an OVMS release pins."""
    versions = gh_file("openvinotoolkit/model_server", "versions.mk", tag)
    dockerfile = gh_file("openvinotoolkit/model_server", "Dockerfile.ubuntu", tag)
    makefile = gh_file("openvinotoolkit/model_server", "Makefile", tag)
    pkg = search(r"DLDT_PACKAGE_URL_UBUNTU26\s*\?=\s*\S+_(\d+\.\d+\.\d+)[.\w]*_x86_64\.tar\.gz", versions, "OpenVINO version in versions.mk")
    deps = {
        "openvino": pkg,
        "opencv": search(r"ARG OPENCV_VERSION=(\S+)", dockerfile, "OPENCV_VERSION"),
        # A git branch up to 2026.4, a release tarball URL from 2026.5.
        "azure-sdk": search(r"(?:--branch |/tags/)(azure-storage-blobs_[\w.]+?)(?:\.tar\.gz|\s)", dockerfile, "azure-sdk tag"),
        "gpu-driver": gpu_driver(makefile, versions),
    }
    cmake = gh_file("openvinotoolkit/openvino", "cmake/dependencies.cmake", deps["openvino"])
    deps["onetbb"] = "v" + search(r"oneapi-tbb-([\d.]+)-lin-release\.tgz", cmake, "oneTBB version in OpenVINO dependencies.cmake")
    return deps


def toolkit_tracks():
    """amd64 <track>/stable -> {version, revision, url, sha3-384}."""
    info = json.loads(get(f"https://api.snapcraft.io/v2/snaps/info/{TOOLKIT}?fields=version,revision,download"))
    return {c["channel"]["track"]: {"version": c["version"], "revision": c["revision"],
                                    "url": c["download"]["url"], "sha3-384": c["download"]["sha3-384"]}
            for c in info["channel-map"]
            if c["channel"]["risk"] == "stable" and c["channel"]["architecture"] == "amd64"}


# The toolkit part is pinned with a store download URL, its checksum and a
# comment recording where the revision came from.
TOOLKIT_URL = r"(?m)^(    source: )(https://api\.snapcraft\.io/api/v1/snaps/download/\S+_(\d+)\.snap)$"
TOOLKIT_SUM = r"(?m)^(    source-checksum: )sha3_384/[0-9a-f]+$"
TOOLKIT_NOTE = rf"(?m)^(  # ){TOOLKIT} \S+ revision \d+ \(\S+\)$"


def get_toolkit(text):
    block = part_block(text, "openvino-toolkit-dev").group(0)
    m = re.search(TOOLKIT_URL, block)
    if not m or not re.search(TOOLKIT_SUM, block) or not re.search(TOOLKIT_NOTE, text):
        sys.exit(f"ERROR: could not find the pinned {TOOLKIT} source, checksum and note in {YAML}")
    return f"revision {m.group(3)}"


def set_toolkit(text, track, pin):
    m = part_block(text, "openvino-toolkit-dev")
    block = re.sub(TOOLKIT_URL, lambda x: x.group(1) + pin["url"], m.group(0), count=1)
    block = re.sub(TOOLKIT_SUM, lambda x: x.group(1) + "sha3_384/" + pin["sha3-384"], block, count=1)
    text = text[: m.start()] + block + text[m.end():]
    return re.sub(TOOLKIT_NOTE, lambda x: f"{x.group(1)}{TOOLKIT} {track}/stable revision {pin['revision']} ({pin['version']})",
                  text, count=1)


def main():
    text = open(YAML).read()
    cur = {p: get_tag(text, p) for p in ("ovms", "opencv", "azure-sdk", "onetbb", "gpu-runtime")}
    cur["toolkit"] = get_toolkit(text)
    print("current:", json.dumps(cur, indent=2))

    tags = [t for t in gh_tags("openvinotoolkit/model_server") if re.fullmatch(r"v\d+\.\d+(\.\d+)?", t)]
    latest = max(tags, key=vkey)
    tracks = toolkit_tracks()
    warnings = []

    tag = latest
    deps = ovms_deps(tag)
    major = TOOLKIT_TRACK or deps["openvino"].split(".")[0]
    def track_version(major):
        return tracks[major]["version"] if major in tracks else "no such track"

    if track_version(major) != deps["openvino"]:
        warnings.append(f"OVMS {latest} needs OpenVINO {deps['openvino']}, but {TOOLKIT} {major}/stable has "
                        f"{track_version(major)}. Keeping OVMS at {cur['ovms']}.")
        tag = cur["ovms"]
        deps = ovms_deps(tag)
        major = TOOLKIT_TRACK or deps["openvino"].split(".")[0]

    # Only move the toolkit pin to a revision with the OpenVINO version OVMS
    # pins. A new revision of the same version (a toolkit rebuild) is picked up.
    pin = tracks.get(major) if track_version(major) == deps["openvino"] else None
    if pin is None:
        warnings.append(f"{TOOLKIT} {major}/stable has {track_version(major)}, not OpenVINO {deps['openvino']}. "
                        f"Keeping the toolkit at {cur['toolkit']}.")

    bundle = max((t for t in gh_tags("canonical/intel-compute-runtime-bundle") if re.fullmatch(r"\d+(\.\d+)+", t)), key=vkey)
    new = {"ovms": tag, "opencv": deps["opencv"], "azure-sdk": deps["azure-sdk"], "onetbb": deps["onetbb"],
           "gpu-runtime": bundle, "toolkit": f"revision {pin['revision']}" if pin else cur["toolkit"]}

    for p in ("ovms", "opencv", "azure-sdk", "onetbb", "gpu-runtime"):
        text = set_tag(text, p, new[p])
    if pin:
        text = set_toolkit(text, major, pin)
    text = re.sub(r"oneTBB [\d.]+ \(the version upstream OpenVINO [\d.]+ pins\)",
                  f"oneTBB {new['onetbb'].lstrip('v')} (the version upstream OpenVINO {deps['openvino']} pins)", text)
    open(YAML, "w").write(text)

    rows = ["| Component | Current | New |", "|---|---|---|"]
    rows += [f"| {k} | `{cur[k]}` | `{new[k]}`{' (changed)' if cur[k] != new[k] else ''} |" for k in new]
    summary = "\n".join(rows) + (
        f"\n\nOpenVINO pinned by OVMS {tag}: `{deps['openvino']}`. GPU driver in the OVMS {tag} "
        f"Ubuntu 26.04 GPU image (for reference): `{deps['gpu-driver']}`.")
    if warnings:
        summary += "\n\n" + "\n".join(f"> [!WARNING]\n> {w}" for w in warnings)
    print(summary)
    for w in warnings:
        print(f"::warning::{w}")

    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a") as f:
            f.write(f"update={'true' if cur != new else 'false'}\n")
            f.write(f"ovms_tag={tag}\nopenvino_version={deps['openvino']}\n")
            f.write(f"summary<<EOF_SUMMARY\n{summary}\nEOF_SUMMARY\n")


if __name__ == "__main__":
    main()
