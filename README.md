# openvino-model-server-2404

[![openvino-model-server-2404](https://img.shields.io/snapcraft/v/openvino-model-server-2404/latest/stable?label=latest%2Fstable)](https://snapcraft.io/openvino-model-server-2404)

OpenVINO Model Server (OVMS) built from source against the OpenVINO runtime of
the [openvino-toolkit-2404](https://snapcraft.io/openvino-toolkit-2404)
snap (a pinned 2026/stable revision), for use by inference snaps.

| Component        | Source                                                        |
|------------------|---------------------------------------------------------------|
| OVMS             | Upstream release (`--config=mp_on`: MediaPipe on, no Python support) |
| OpenVINO         | OpenVINO, GenAI and tokenizers from openvino-toolkit-2404     |
| oneTBB           | Built with the `tpause` backoff disabled ([openvino-toolkit-snap#54](https://github.com/canonical/openvino-toolkit-snap/issues/54)) |
| OpenCV           | Same module set as upstream OVMS                              |
| GPU runtime      | intel-compute-runtime-bundle                                  |
| Base             | core24                                                        |

The component versions of each build are listed in the GitHub release notes
and in `ovms/metadata.json` and `gpu-runtime/VERSION` inside the snap. The
pinned versions are in `snap/snapcraft.yaml`.

## What's in the snap

Every delivery mechanism ships the same two relocatable directories:

```
ovms/
  bin/ovms
  bin/ovms-env              optional wrapper: adds the GPU runtime and NPU
                            libraries to the library path, then runs ovms
  lib/                      OVMS, OpenVINO, plugins (lib/openvino-<version>/), TBB,
                            OpenCV, Azure SDK, libcurl, libxml2, ...
  share/espeak-ng-data/
  LICENSE  thirdparty-licenses/  metadata.json
gpu-runtime/                Intel GPU user-space runtime from
                            intel-compute-runtime-bundle:
  usr/lib/x86_64-linux-gnu/ OpenCL ICD loader, IGC, Level Zero GPU driver, GMM,
                            intel-opencl/ (current + legacy platforms)
  etc/OpenCL/vendors/       ICD files using bare library names (relocatable)
  VERSION
```

`ovms/` works on its own for CPU: all ELF files use `$ORIGIN`-relative
RUNPATHs, so `ovms/bin/ovms` runs from anywhere with no `LD_LIBRARY_PATH`.

## GPU and NPU

Like upstream OVMS, the snap runs inference on Intel GPUs and NPUs. Use
`--target_device GPU` or `NPU`.

| Device | Driver source | How `ovms` finds it |
|---|---|---|
| GPU | bundled `gpu-runtime/` (or one you supply) | `ovms-env` adds `<ovms>/../gpu-runtime` to the library path and sets `OCL_ICD_VENDORS` |
| NPU | the `intel-npu-driver` snap, through its `npu-libs` content slot (same as existing inference snaps) | `ovms-env` adds `<ovms>/../npu-libs` to the library path |

The kernel drivers come from the host. The snap needs the `opengl` plug for
GPU device access, and the `accel` interface (provided by snapd, auto-connected)
for the NPU device node `/dev/accel/accel*`.

Using the standalone snap:

```
sudo snap install openvino-model-server-2404 --edge
sudo snap install intel-npu-driver --edge            # NPU only
sudo snap connect openvino-model-server-2404:npu-libs  intel-npu-driver:npu-libs
# Models live in the snap's $SNAP_USER_DATA (~/snap/openvino-model-server-2404/current).
# The snap has no home plug, so it can't read other directories in $HOME.
M=~/snap/openvino-model-server-2404/current/models
openvino-model-server-2404.ovms --source_model OpenVINO/Qwen3-4B-int4-ov \
  --model_repository_path $M --rest_port 8000 --target_device GPU
```

### `ovms-env`

`ovms/bin/ovms-env <command>` puts directories on `LD_LIBRARY_PATH` in this
order:

1. `ovms/lib`. This must come first: `npu-libs` ships its own `libtbb.so.12`
   (stock 2021.11, with tpause) and `libhwloc`, and `LD_LIBRARY_PATH` is
   searched before RUNPATH. If `ovms/lib` weren't first, the TBB fix would be
   silently lost.
2. `$OVMS_GPU_RUNTIME` (default `<ovms>/../gpu-runtime`), if it exists.
3. `$OVMS_NPU_LIBS` (default `<ovms>/../npu-libs`), if it holds
   `libze_intel_npu.so.1`.

Set either variable to another directory to point at your own copy, or to an
empty string to disable it. If you build your own launcher instead, keep
`ovms/lib` ahead of `npu-libs`.

### Bringing your own GPU runtime

`gpu-runtime/` is a separate tree, so a consumer that needs a different
compute-runtime version can leave it out and supply its own:

- stage-snaps or tarball: drop `gpu-runtime` from the part's `stage:` list.
- content interface: don't plug `intel-gpu-runtime`.

Then either:

- stage [intel-compute-runtime-bundle](https://github.com/canonical/intel-compute-runtime-bundle)
  at `<tag>` into a `gpu-runtime/` directory next to `ovms/`. Rewrite the
  `.icd` files to bare library names (see the `gpu-runtime` part in
  `snap/snapcraft.yaml`), and `ovms-env` keeps working. Or
- set `OVMS_GPU_RUNTIME` to wherever you staged it, or set it to an empty
  string and provide `LD_LIBRARY_PATH`/`OCL_ICD_VENDORS` yourself (for example
  the existing `layout: /etc/OpenCL/vendors` approach used by inference snaps).

## Delivery mechanisms

### 1. stage-snaps (build time)

The tree is copied into your snap when it is built. This is the simplest
option, and your snap stays self-contained.

```yaml
plugs:
  npu-libs:
    interface: content
    content: npu-libs-2404
    target: $SNAP/npu-libs

parts:
  openvino-model-server:
    plugin: nil
    stage-snaps:
      - openvino-model-server-2404/latest/edge
    stage:
      - ovms
      - gpu-runtime       # remove to bring your own GPU runtime
    # inference-snaps component:
    # organize:
    #   ovms: (component/openvino-model-server)/ovms
    #   gpu-runtime: (component/openvino-model-server)/gpu-runtime
apps:
  server:
    command: ovms/bin/ovms-env $SNAP/ovms/bin/ovms
    plugs: [network-bind, opengl, accel, npu-libs]
```

Full example: `examples/stage-snap/`.

### 2. Content interface (run time)

The trees are mounted from the installed `openvino-model-server-2404` snap.
Your snap stays small and receives OVMS updates without being rebuilt, but it
depends on a second snap being installed and connected.

```yaml
plugs:
  openvino-model-server:
    interface: content
    content: openvino-model-server-2404
    target: $SNAP/ovms
    default-provider: openvino-model-server-2404
  intel-gpu-runtime:        # omit to bring your own GPU runtime
    interface: content
    content: openvino-model-server-2404-gpu-runtime
    target: $SNAP/gpu-runtime
    default-provider: openvino-model-server-2404
  # + npu-libs as above; add accel to the app's plugs
```

snapd creates the content mount points itself. Run `$SNAP/ovms/bin/ovms-env $SNAP/ovms/bin/ovms`. Full example with a
wrapper that checks the connection: `examples/content/`.

```
sudo snap install openvino-model-server-2404 --edge
sudo snap install --dangerous ovms-consumer-content_0.1_amd64.snap
sudo snap connect ovms-consumer-content:openvino-model-server openvino-model-server-2404:openvino-model-server
sudo snap connect ovms-consumer-content:intel-gpu-runtime openvino-model-server-2404:intel-gpu-runtime
```

The provider has two content slots, so `snap connect` needs the slot name.

### 3. Release tarball (build time)

Each GitHub release (tag `<version>-rev<revision>-2404`, matching the store
revision) has `openvino-model-server-2404_amd64.tar.gz`, its
`.sha256` and the `.snap` attached. The tarball contains the same `ovms/` and
`gpu-runtime/` trees as that snap revision, unpacked from the published snap.
You can use it in a snap (pick the release tag you want):

```yaml
parts:
  openvino-model-server:
    plugin: dump
    source: https://github.com/canonical/openvino-model-server-snap/releases/download/<version>-rev<revision>-2404/openvino-model-server-2404_amd64.tar.gz
    source-checksum: sha256/<from the .sha256 asset>
    stage:
      - ovms
      - gpu-runtime       # remove to bring your own GPU runtime
```

Plugs, the npu-libs mount point and the app are the same as in the stage-snaps
example. You can also unpack the tarball on an Ubuntu 24.04 host and run
`ovms/bin/ovms-env ovms/bin/ovms` directly. Full example: `examples/tarball/`.

### Which one?

| | stage-snaps | content interface | tarball |
|---|---|---|---|
| Consumer snap size | +~100 MB compressed | minimal | +~100 MB compressed |
| OVMS update | rebuild consumer | refresh provider | rebuild consumer |
| Pinning | store channel | none (provider decides) | exact URL + checksum |
| Extra install/connect step | no | yes | no |
| Usable outside snaps | no | no | yes (24.04 host) |

## Building

```
snapcraft pack
```

Building takes about 15 minutes on 96 cores. You need roughly 60 GB of free
disk.

## Testing

```
tests/check-tree.sh <dir-containing-bin-and-lib>   # self-containment, plugins, no tpause in TBB
tests/smoke-test.sh openvino-model-server-2404.ovms   # installed snap, CPU chat completion
tests/smoke-test.sh ./ovms/bin/ovms-env ./ovms/bin/ovms   # unpacked tarball
DEVICE=GPU tests/smoke-test.sh ...                    # or DEVICE=NPU
DEVICES="CPU GPU NPU" tests/test-examples.sh <snap> <tarball> [stage-snap content tarball]
                      # builds, installs and smoke-tests the examples against
                      # local, unpublished artifacts (needs snapcraft + sudo)
```

`check-tree.sh` resolves every library with the core24 loader and core24
library directories only. A library that is missing from the tree, or that
would come from the host, therefore makes it fail.

## CI

The workflows follow those of
[openvino-ai-plugins-gimp-snap](https://github.com/canonical/openvino-ai-plugins-gimp-snap).

- `pull-request.yaml` (pull requests from branches in this repository) builds
  the snap, runs the store review tools and `check-tree.sh`, installs the snap
  and runs the confined CPU smoke test, then builds the release tarball from
  the snap. The tarball is not smoke-tested there, because the runner is
  Ubuntu 22.04 and the tarball needs a 24.04 userspace. `release.yaml`
  smoke-tests it on an `ubuntu-24.04` runner. The build needs the self-hosted xlarge
  runners.
- `release.yaml` (pushes to `main`, or manual) builds the snap and uploads it
  to `latest/edge` (`SNAP_STORE_PE_BOT` secret). It then tags the commit
  `<version>-rev<revision>-2404` and creates a GitHub pre-release with that tag,
  named `<version>-2404-<n>`, linking the other base's release of the same
  version if there is one. The
  release assets are made from the published revision: the `.snap`, the
  tarball and its `.sha256`.
- `integration-tests.yaml` runs after a successful release (or manually). It
  builds the Checkbox provider in `checkbox/` and submits a Testflinger job to
  Intel Core Ultra MTL, ARL, LNL and PTL machines. Each job installs
  `latest/edge` and `intel-npu-driver` from the store and runs the Checkbox
  test plan: device permissions, `ovms --version`, `check-tree.sh`, and the
  confined smoke test on CPU, GPU and NPU. It does this twice, on the
  certified image and again after `apt upgrade` and a reboot, and uploads both
  submissions to Test Observer. Needs the `PE_BOT_PAT`,
  `TESTFLINGER_CLIENT_ID`, `TESTFLINGER_SECRET_KEY`,
  `PE_BOT_LAB_DEVICES_READ_AND_WRITE` and `TEST_OBSERVER_API_KEY_PRODUCTION`
  secrets. See `checkbox/README.md` to run the test plan by hand.
- `release-notification.yaml` (manual, run on `main` only) looks up the
  `latest/stable` revisions of `openvino-model-server-2404` and
  `openvino-model-server-2604`, posts one Mattermost message linking both
  GitHub releases, and marks those releases as full releases (the `2604` one
  as Latest). With `bases: both` it fails unless both snaps have the same
  version on `latest/stable`; pick one base to post only that snap.
- `cla.yaml` checks that pull request authors have signed the Canonical CLA.
- `upstream-release-check.yaml` (weekly, or manual) runs
  `.github/scripts/upstream-versions.py` and opens one PR that bumps OVMS and
  everything it pins: the `openvino-toolkit-2404` revision, OpenCV, the Azure SDK
  and oneTBB, plus the newest `intel-compute-runtime-bundle` tag. A new OVMS
  release is only picked up once `openvino-toolkit-2404` `<major>/stable` has
  the OpenVINO version it pins. Until then a warning is logged.

Release flow: merge to `main` → snap is on `latest/edge`, a
`<version>-rev<revision>-2404` GitHub pre-release is created with the tarball,
and the integration tests run → promote the revision in the store → run the
release notification on `main`.

## License

Packaging: Apache-2.0 (`LICENSE`). OVMS, OpenVINO and third-party licenses
ship in `ovms/LICENSE` and `ovms/thirdparty-licenses/`.
