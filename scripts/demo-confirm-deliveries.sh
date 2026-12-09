#!/usr/bin/env bash
set -euo pipefail

# Demo helper acting as a field agency to confirm in-kind deliveries via HTTP.
# Dry-run by default; pass --apply to record confirmations.
# Never prints or logs BRIDGE_AGENCY_DEMO_TOKEN or any personal data.

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"

CYCLE=""
COUNT_ARG=""
APPLY=0
BRIDGE_URL="${BRIDGE_PARTNER_API_URL:-http://127.0.0.1:8395}"

usage() {
  cat <<'EOF'
Usage: bash scripts/demo-confirm-deliveries.sh --cycle <N> --count <K|all> [--apply] [--url <URL>]

Options:
  --cycle <N>       In-kind disbursement cycle number (e.g. 7)
  --count <K|all>   Number of kits to confirm in this run, or 'all'
  --apply           Record confirmations (default is dry-run; changes nothing)
  --url <URL>       Bridge Partner API base URL (default: http://127.0.0.1:8395)
  -h, --help        Show this help
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --cycle)
      CYCLE="${2:-}"
      shift 2
      ;;
    --count)
      COUNT_ARG="${2:-}"
      shift 2
      ;;
    --apply)
      APPLY=1
      shift
      ;;
    --url)
      BRIDGE_URL="${2:-}"
      shift 2
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "Unknown option: $1" >&2
      usage >&2
      exit 2
      ;;
  esac
done

if [[ -z "${CYCLE}" || ! "${CYCLE}" =~ ^[0-9]+$ ]]; then
  echo "Error: --cycle <N> must be a positive integer." >&2
  exit 2
fi

if [[ -z "${COUNT_ARG}" ]]; then
  echo "Error: --count <K|all> is required." >&2
  exit 2
fi

ALL_FLAG="false"
COUNT_JSON="null"
if [[ "${COUNT_ARG}" == "all" ]]; then
  ALL_FLAG="true"
elif [[ "${COUNT_ARG}" =~ ^[0-9]+$ && "${COUNT_ARG}" -gt 0 ]]; then
  COUNT_JSON="${COUNT_ARG}"
else
  echo "Error: --count must be a positive integer or 'all'." >&2
  exit 2
fi

DRY_RUN="true"
if [[ "${APPLY}" -eq 1 ]]; then
  DRY_RUN="false"
fi

# Load BRIDGE_AGENCY_DEMO_TOKEN from environment or .env without printing it
TOKEN="${BRIDGE_AGENCY_DEMO_TOKEN:-}"
if [[ -z "${TOKEN}" && -f "${REPO_DIR}/.env" ]]; then
  TOKEN="$(grep -E '^BRIDGE_AGENCY_DEMO_TOKEN=' "${REPO_DIR}/.env" 2>/dev/null | head -n1 | cut -d= -f2- | tr -d '\r' | sed -E 's/^["'\'']|["'\'']$//g' || true)"
fi

if [[ -z "${TOKEN}" ]]; then
  echo "Error: BRIDGE_AGENCY_DEMO_TOKEN is not set in environment or .env." >&2
  exit 1
fi

PAYLOAD="{\"cycle_number\": ${CYCLE}, \"count\": ${COUNT_JSON}, \"all\": ${ALL_FLAG}, \"dry_run\": ${DRY_RUN}, \"proof_prefix\": \"DEMO-POD\"}"

TMP_RESP="$(mktemp)"
trap 'rm -f "${TMP_RESP}"' EXIT

HTTP_CODE="$(
  env -u http_proxy -u https_proxy -u HTTP_PROXY -u HTTPS_PROXY \
    curl -sS -o "${TMP_RESP}" -w "%{http_code}" \
    -X POST "${BRIDGE_URL%/}/confirm_delivery" \
    -H "Content-Type: application/json" \
    -H "X-Agency-Token: ${TOKEN}" \
    -d "${PAYLOAD}"
)"

if [[ "${HTTP_CODE}" -lt 200 || "${HTTP_CODE}" -ge 300 ]]; then
  echo "Request failed with HTTP ${HTTP_CODE}:" >&2
  python3 -c '
import json, sys
try:
    data = json.load(open(sys.argv[1]))
    print(data.get("detail") or data)
except Exception:
    print(open(sys.argv[1]).read())
' "${TMP_RESP}" >&2
  exit 1
fi

python3 -c '
import json, sys
d = json.load(open(sys.argv[1]))
mode = "DRY RUN (no changes made)" if d.get("dry_run") else "APPLIED"
planned = int(d.get("planned_total") or 0)
before = int(d.get("confirmed_before") or 0)
this_run = int(d.get("confirmed_this_run") or 0)
would = int(d.get("would_confirm") or 0)
total = int(d.get("confirmed_total") or 0)
remaining = int(d.get("remaining") or 0)
pct = float(d.get("percent_confirmed") or 0.0)
ts = d.get("timestamp_ist") or ""

cyc = d.get("cycle_code_mnemonic") or ""
ben = d.get("benefit_code_mnemonic") or ""

print(f"[{mode}] {cyc} ({ben})")
if d.get("dry_run"):
    after_pct = round((before + would) / planned * 100.0, 1) if planned else 0.0
    print(f"  Confirmed so far:     {before} of {planned} kits")
    print(f"  Would confirm now:    {would} kits")
    print(f"  Total after apply:    {before + would} of {planned} kits ({after_pct:.1f} percent)")
    print(f"  Remaining after:      {max(planned - (before + would), 0)} kits")
    print("  Note: re-run with --apply to record these confirmations.")
else:
    print(f"  Confirmed this run:   {this_run} kits")
    print(f"  Confirmed in total:   {total} of {planned} kits ({pct:.1f} percent)")
    print(f"  Remaining:            {remaining} kits")
print(f"  Timestamp:            {ts}")
print("  Screens that update on refresh:")
print("    - PBMS > Disbursement Cycle > Monitoring tab (click Refresh: Step 7 & End Report)")
print("    - PBMS > Disbursement Cycle > Final Report (View report / Download PDF)")
' "${TMP_RESP}"
