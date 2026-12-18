#!/usr/bin/env bash
# Build the Mattermost message for a stable release of the OVMS snaps, and
# mark their GitHub releases as full releases.
#
# Usage: release-notification.sh <bases> <message file>
#
# <bases> is "both", "2404" or "2604". For each base, the revision on
# latest/stable of openvino-model-server-<base> is looked up in the store and
# matched to its GitHub release (tag <version>-rev<N>-<base>; core24 tags made
# before the base suffix have none). With "both", the two snaps must have the
# same version on latest/stable.
#
# Environment: GH_TOKEN, GITHUB_REPOSITORY, TEST_OBSERVER_API_KEY (optional),
# DRY_RUN=1 to leave the GitHub releases unchanged.
set -euo pipefail

bases="$1"
out="$2"
repo="${GITHUB_REPOSITORY:?}"
store_api="${SNAP_STORE_API:-https://api.snapcraft.io}"
to_url_base="${TEST_OBSERVER_URL:-https://test-observer.canonical.com}"
to_api="${TEST_OBSERVER_API_URL:-https://test-observer-api.canonical.com}"

case "$bases" in
  both) bases="2404 2604" ;;
  2404|2604) ;;
  *) echo "::error::bases must be both, 2404 or 2604, not '${bases}'" >&2; exit 1 ;;
esac

declare -A version revision tag url date body core
releases="$(gh api --paginate "repos/${repo}/releases" \
  --jq '.[] | [.tag_name, .html_url, (.published_at // .created_at)] | @tsv')"

for b in $bases; do
  snap="openvino-model-server-${b}"
  core[$b]="core${b:0:2}"
  read -r v r < <(curl -sf --retry 3 -H 'Snap-Device-Series: 16' \
      "${store_api}/v2/snaps/info/${snap}?fields=version,revision" \
    | jq -r '.["channel-map"][]
        | select(.channel.track == "latest" and .channel.risk == "stable"
                 and .channel.architecture == "amd64")
        | "\(.version) \(.revision)"') || true
  if [ -z "${r:-}" ]; then
    echo "::error::${snap} has no revision on latest/stable" >&2
    exit 1
  fi
  version[$b]="$v"; revision[$b]="$r"
  want="${v}-rev${r}-${b}"
  legacy="${v}-rev${r}"
  line="$(awk -F'\t' -v a="$want" -v l="$legacy" -v b="$b" \
    '$1 == a || (b == "2404" && $1 == l) {print; exit}' <<< "$releases")"
  if [ -z "$line" ]; then
    echo "::error::No GitHub release ${want} for ${snap} latest/stable revision ${r}" >&2
    exit 1
  fi
  IFS=$'\t' read -r tag[$b] url[$b] date[$b] <<< "$line"
  body[$b]="$(gh release view "${tag[$b]}" --repo "$repo" --json body --jq .body)"
  echo "${snap}: latest/stable ${v} rev ${r} -> ${tag[$b]}"
done

if [ "$bases" = "2404 2604" ] && [ "${version[2404]}" != "${version[2604]}" ]; then
  echo "::error::latest/stable versions differ: openvino-model-server-2404 ${version[2404]}, openvino-model-server-2604 ${version[2604]}. Promote the matching revision, or run with bases set to one base." >&2
  exit 1
fi

# The newest base listed is the primary release: its tag and notes give the
# upstream versions and it becomes GitHub's Latest release.
primary="${bases##* }"
ver="${version[$primary]}"

git fetch -q origin "refs/tags/${tag[$primary]}:refs/tags/${tag[$primary]}" 2>/dev/null || true
read -r arches ovms_tag < <(git show "${tag[$primary]}:snap/snapcraft.yaml" | python3 -c '
import sys, yaml
y = yaml.safe_load(sys.stdin)
print(",".join(sorted(y.get("platforms") or {})) or "amd64", y["parts"]["ovms"]["source-tag"])
')
arches="${arches//,/, }"
upstream_line="- :ocean: **Upstream:** [OVMS ${ovms_tag}](https://github.com/openvinotoolkit/model_server/releases/tag/${ovms_tag})"

# OpenVINO and GenAI come from the toolkit snap; take their versions from the
# release notes' component table, e.g.
# | OpenVINO runtime | `2026.4.1-22982-e213a147257` | ... |
component() {
  awk -F'|' -v name="$1" '$2 ~ "^ *" name " *$" {gsub(/[ `]/, "", $3); print $3; exit}' <<< "${body[$primary]}"
}
ov_version=$(component "OpenVINO runtime")
genai_version=$(component "OpenVINO GenAI")
if [ -n "$ov_version" ]; then
  ov_tag="${ov_version%%-*}"
  upstream_line+=" · [OpenVINO ${ov_tag}](https://github.com/openvinotoolkit/openvino/releases/tag/${ov_tag})"
else
  echo "::warning::No OpenVINO runtime version in the release notes"
fi
if [ -n "$genai_version" ]; then
  genai_url="https://github.com/openvinotoolkit/openvino.genai/releases/tag/${genai_version}"
  if ! gh api "repos/openvinotoolkit/openvino.genai/releases/tags/${genai_version}" --silent 2>/dev/null; then
    genai_url="https://github.com/openvinotoolkit/openvino.genai/tree/${genai_version}"
  fi
  upstream_line+=" · [GenAI ${genai_version}](${genai_url})"
else
  echo "::warning::No OpenVINO GenAI version in the release notes"
fi

days_line=""
if upstream_date=$(gh api "repos/openvinotoolkit/model_server/releases/tags/${ovms_tag}" --jq .published_at 2>/dev/null); then
  rel_date="${date[$primary]}"
  days=$(( ($(date -d "$rel_date" +%s) - $(date -d "$upstream_date" +%s)) / 86400 ))
  days_line="- :hourglass_flowing_sand: **Upstream → snap:** ${days} days ($(date -u -d "$upstream_date" +%F) → $(date -u -d "$rel_date" +%F))"
else
  echo "::warning::No upstream OVMS release found for ${ovms_tag}"
fi

# Test Observer artefact for a snap version, or the snaps dashboard.
to_link() {
  local snap="$1" json id
  if [ -n "${TEST_OBSERVER_API_KEY:-}" ] && json=$(curl -sf --retry 3 \
      -H "Authorization: Bearer ${TEST_OBSERVER_API_KEY}" \
      --get "${to_api}/v1/test-executions" \
      --data-urlencode families=snap \
      --data-urlencode "artefacts=${snap}" \
      --data-urlencode "artefact_versions=${ver}" \
      --data-urlencode artefact_tracks=latest \
      --data-urlencode limit=50); then
    id=$(jq -r '[.test_executions[].artefact.id] | unique | max // empty' <<< "$json")
    if [ -n "$id" ]; then echo "${to_url_base}/#/snaps/${id}"; return; fi
    echo "::warning::No Test Observer artefact found for ${snap} ${ver}" >&2
  else
    echo "::warning::Test Observer lookup failed for ${snap}, linking the snaps dashboard" >&2
  fi
  echo "${to_url_base}/#/snaps"
}

store_line="- :shopping_trolley: **Store (\`latest/stable\`):**"
release_line="- :package: **GitHub releases:**"
to_line="- :test_tube: **Test Observer:**"
changes_line="- :memo: **Changes:**"
changes=""
sep=""
for b in $bases; do
  snap="openvino-model-server-${b}"
  store_line+="${sep} [${snap}](https://snapcraft.io/${snap}) rev ${revision[$b]} (\`${core[$b]}\`)"
  release_line+="${sep} [${tag[$b]}](${url[$b]})"
  to_line+="${sep} [${core[$b]}]($(to_link "$snap"))"
  changelog=$(grep -oE 'https://github.com/[^ )]+/compare/[^ )[:space:]]+' <<< "${body[$b]}" | head -1 || true)
  if [ -n "$changelog" ]; then
    changes_line+="${sep} [${core[$b]} changelog](${changelog})"
    changes=1
  fi
  sep=" ·"
done

{
  echo "**New release:** OpenVINO Model Server snap ${ver}"
  echo "$upstream_line"
  [ -n "$days_line" ] && echo "$days_line"
  echo "$store_line"
  echo "- :bricks: **Arch:** ${arches}"
  echo "$release_line"
  echo "$to_line"
  [ -n "$changes" ] && echo "$changes_line"
} > "$out"

# The releases were created as pre-releases on edge; they are now on stable.
for b in $bases; do
  latest=false
  [ "$b" = "$primary" ] && latest=true
  if [ "${DRY_RUN:-}" = 1 ]; then
    echo "DRY_RUN: gh release edit ${tag[$b]} --prerelease=false --latest=${latest}"
  else
    gh release edit "${tag[$b]}" --repo "$repo" --prerelease=false --latest="$latest"
  fi
done
