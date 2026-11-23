#!/bin/sh
# POSIX sh, runs in the aquasec/trivy job image (busybox ash) after
# python3 was added to it.
#
# Build-time Trivy check: scan every image build-images.sh just pushed,
# straight from the registry (no container daemon), and keep the JSON
# reports as artifacts. Report only by default.
#
# Usage: trivy-check.sh [built_images.env]
# Env:
#   TRIVY_SEVERITY   severities to report (default HIGH,CRITICAL)
#   TRIVY_FAIL_ON    e.g. CRITICAL or CRITICAL,HIGH: exit 1 if any image has
#                    a finding at one of these severities. Unset = report only.
#   TRIVY            binary to run (tests point this at a stub)
#   TRIVY_CACHE_DIR, TRIVY_INSECURE, TRIVY_DB_REPOSITORY are read by Trivy.
# Writes: trivy-reports/<image>.json
set -eu

list="${1:-built_images.env}"
trivy="${TRIVY:-trivy}"
severity="${TRIVY_SEVERITY:-HIGH,CRITICAL}"
here="$(dirname "$0")"

if [ ! -s "$list" ]; then
  echo "no images were built this run - nothing to scan."
  exit 0
fi

# Credentials only, the same resolution the build used. Two steps so a
# failure of the resolver is not swallowed by eval.
reg_env="$(python3 "$here/registry.py" --export)" || exit 1
eval "$reg_env"
export TRIVY_USERNAME="$REGISTRY_USER" TRIVY_PASSWORD="$REGISTRY_PASSWORD"

mkdir -p trivy-reports
: > trivy-reports/.list
failed_scan=0
while IFS= read -r line; do
  case "$line" in *_IMAGE=*) ;; *) continue ;; esac
  name="${line%%_IMAGE=*}"
  ref="${line#*=}"
  out="trivy-reports/$name.json"
  echo "== $name: $ref"
  if "$trivy" image --quiet --no-progress --image-src remote --scanners vuln \
       --severity "$severity" --format json --timeout 10m --output "$out" "$ref"; then
    echo "$out" >> trivy-reports/.list
  else
    echo "  ! trivy could not scan $ref" >&2
    failed_scan=1
  fi
done < "$list"

[ -s trivy-reports/.list ] || { echo "no report was produced." >&2; exit 1; }

# shellcheck disable=SC2046
python3 "$here/trivy_findings.py" ${TRIVY_FAIL_ON:+--fail-on "$TRIVY_FAIL_ON"} \
  $(cat trivy-reports/.list) && status=0 || status=$?
rm -f trivy-reports/.list

# A scan that could not run is not a pass. Exit 1 either way: with
# TRIVY_FAIL_ON set that fails the pipeline, without it the job is
# allow_failure and shows as a warning.
if [ "$failed_scan" -eq 1 ]; then
  echo "at least one image could not be scanned." >&2
  status=1
fi
exit "$status"
