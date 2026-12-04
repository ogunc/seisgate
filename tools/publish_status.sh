#!/usr/bin/env bash
# Publish a provider status file to the provider-status branch, and only that branch.
#
# Usage: tools/publish_status.sh <status file> [<branch, default provider-status>]
#
# Run from a clone whose `origin` may be pushed to (in GitHub Actions: the checkout made by
# actions/checkout, whose token is used by the worktree too). The branch is checked out into a
# separate worktree; when it does not exist yet it is created there as an orphan branch holding
# nothing but the status file and a README. One commit "status: <UTC date>" per run, then
# `git push origin HEAD:refs/heads/<branch>`. Never touches the current branch.
set -euo pipefail

status_file=$1
branch=${2:-provider-status}
case "$branch" in
  main|master) echo "refusing to publish to $branch" >&2; exit 2 ;;
esac
[ -f "$status_file" ] || { echo "no status file at $status_file" >&2; exit 2; }

workdir=$(mktemp -d)
cleanup() { git worktree remove --force "$workdir" >/dev/null 2>&1 || rm -rf "$workdir"; }
trap cleanup EXIT

if git fetch --quiet --depth=1 origin "refs/heads/$branch" 2>/dev/null; then
  git worktree add --quiet --detach "$workdir" FETCH_HEAD
else
  git worktree add --quiet --detach "$workdir" HEAD
  git -C "$workdir" checkout --quiet --orphan "$branch"
  git -C "$workdir" rm -r --quiet --force .
  cat > "$workdir/README.md" <<'EOF'
# provider-status

Written by the nightly provider health workflow (.github/workflows/provider-health.yml on
main): `providers.json` is the latest `seisgate doctor --live` result. Never merge this branch.
EOF
fi

cp "$status_file" "$workdir/providers.json"
git -C "$workdir" add providers.json README.md 2>/dev/null || git -C "$workdir" add providers.json
if git -C "$workdir" diff --cached --quiet; then
  echo "status unchanged, nothing to publish"
  exit 0
fi
git -C "$workdir" \
  -c user.name="seisgate provider health" \
  -c user.email="41898282+github-actions[bot]@users.noreply.github.com" \
  commit --quiet -m "status: $(date -u +%Y-%m-%d)"
git -C "$workdir" push --quiet origin "HEAD:refs/heads/$branch"
echo "published $status_file to $branch"
