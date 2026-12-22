#!/bin/bash
# Copies the five public sample folders exactly as published, at pinned commits.
# The healthcare folder is fetched for local use only and is git-ignored.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
CACHE="${SAMPLES_CACHE:-$(mktemp -d)}"
fetch() { # sample-id  repo  commit  path  license  license-file
  local id="$1" repo="$2" sha="$3" path="$4" license="$5" license_file="$6"
  local dest="$ROOT/samples/$id" clone="$CACHE/${repo//\//__}"
  if [ -e "$dest/folder" ]; then echo "$id: already present, left alone"; return; fi
  if [ ! -d "$clone/.git" ]; then
    mkdir -p "$clone"; git -C "$clone" init -q
    git -C "$clone" remote add origin "https://github.com/$repo"
    git -C "$clone" fetch -q --depth 1 origin "$sha"; git -C "$clone" checkout -q FETCH_HEAD
  fi
  mkdir -p "$dest"; cp -R "$clone/$path" "$dest/folder"
  if [ -n "$license_file" ]; then cp "$clone/$license_file" "$dest/LICENSE.upstream"; fi
  cat > "$dest/SOURCE.md" <<EOF
# Source

- Repo: https://github.com/$repo
- Path: \`$path\`
- Commit: \`$sha\`
- License: $license

\`folder/\` is an exact, unmodified copy. Everything else here is ours, and all test data is made up.
EOF
  echo "$id: copied from $repo @ ${sha:0:12}"
}
fetch dbt-model dbt-labs/dbt-agent-skills b8facde20b7a92c40ce3e6b86b71c4b92aa44040 skills/dbt/skills/using-dbt-for-analytics-engineering "Apache-2.0" LICENSE
fetch gl-reconciler anthropics/financial-services 18162e3e891fc005e5e44523e392e73a1a202da8 plugins/agent-plugins/gl-reconciler "Apache-2.0" LICENSE
fetch kyc-screener anthropics/financial-services 18162e3e891fc005e5e44523e392e73a1a202da8 plugins/agent-plugins/kyc-screener "Apache-2.0" LICENSE
fetch prior-auth anthropics/healthcare d881d932bb4d0a9d6709ee0dde4e04094f0ea3c0 plugins/healthcare/skills/prior-auth "Provided under Anthropic's terms of service (not an open license). Local use only: never commit folder/" ""
fetch review-contract anthropics/knowledge-work-plugins cda82fc853026cda5cfac488ea6d931cf5c89859 legal/skills/review-contract "Apache-2.0" legal/LICENSE
