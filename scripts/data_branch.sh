#!/usr/bin/env bash
# Pull or push the slim live database (RADAR_DB) on the orphan `data` branch.
# The branch always holds a single commit with live.sqlite.gz; each push replaces it
# (force-push), so the repository doesn't grow with every run.
#   scripts/data_branch.sh pull
#   scripts/data_branch.sh push "<message>"
set -euo pipefail

DB="${RADAR_DB:-data/live.sqlite}"
PACKED="live.sqlite.gz"
TMP="${RUNNER_TEMP:-$(mktemp -d)}"

case "${1:-}" in
  pull)
    if ! git fetch --quiet --depth=1 origin data; then
      echo "No data branch yet. Seed it once: radar live export, then scripts/data_branch.sh push (see docs/STATUS.md)." >&2
      exit 1
    fi
    git show "FETCH_HEAD:${PACKED}" > "${TMP}/${PACKED}"
    uv run radar live unpack --src "${TMP}/${PACKED}"
    ;;
  push)
    test -f "${DB}" || { echo "no database at ${DB}; nothing to push" >&2; exit 1; }
    uv run radar live pack --out "${TMP}/${PACKED}"
    remote="$(git remote get-url origin)"
    if [ -n "${GITHUB_TOKEN:-}" ] && [ -n "${GITHUB_REPOSITORY:-}" ]; then
      remote="https://x-access-token:${GITHUB_TOKEN}@github.com/${GITHUB_REPOSITORY}.git"
    fi
    work="$(mktemp -d)"
    cp "${TMP}/${PACKED}" "${work}/${PACKED}"
    cat > "${work}/README.md" <<'TXT'
# Insider Radar live data

`live.sqlite.gz` is the slim live database written by the GitHub Actions workflows:
about the last 12 months of SEC Form 4 filings, buy events and alert state.
It holds public SEC data only, no market prices. This branch is replaced on every run.
TXT
    (
      cd "${work}"
      git init --quiet
      git checkout --quiet --orphan data
      git add "${PACKED}" README.md
      git -c user.name="github-actions[bot]" \
          -c user.email="41898282+github-actions[bot]@users.noreply.github.com" \
          commit --quiet -m "live data: ${2:-update} $(date -u +%Y-%m-%dT%H:%M:%SZ)"
      git push --quiet --force "${remote}" data
    )
    rm -rf "${work}"
    echo "pushed ${PACKED} to the data branch"
    ;;
  *)
    echo "usage: $0 pull | push <message>" >&2
    exit 2
    ;;
esac
