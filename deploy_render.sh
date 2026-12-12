#!/usr/bin/env bash
set -euo pipefail

: "${RENDER_API_KEY:?Set RENDER_API_KEY}"
: "${REPO_URL:?Set REPO_URL to a pushed Git repository URL}"

API="https://api.render.com/v1"
AUTH="Authorization: Bearer ${RENDER_API_KEY}"
SERVICE_NAME="${SERVICE_NAME:-levelup-gates}"
BRANCH="${BRANCH:-main}"
REGION="${REGION:-frankfurt}"
PLAN="${PLAN:-free}"
PYTHON_VERSION="${PYTHON_VERSION:-3.12.8}"
MIN_RAID_SECONDS="${MIN_RAID_SECONDS:-300}"
ROOT_DIR="${ROOT_DIR:-}"

export SERVICE_NAME BRANCH REGION PLAN PYTHON_VERSION MIN_RAID_SECONDS ROOT_DIR REPO_URL

json() {
  python3 -c "$1"
}

if [ -z "${RENDER_OWNER_ID:-}" ]; then
  owners="$(curl -fsS -H "${AUTH}" "${API}/owners?limit=1")"
  RENDER_OWNER_ID="$(printf '%s' "${owners}" | json 'import json,sys; d=json.load(sys.stdin); print((d[0].get("owner") or d[0])["id"])')"
fi
export RENDER_OWNER_ID

payload="$(python3 - <<'PY'
import json
import os

root_dir = os.environ.get("ROOT_DIR", "")
payload = {
    "type": "web_service",
    "name": os.environ["SERVICE_NAME"],
    "ownerId": os.environ["RENDER_OWNER_ID"],
    "repo": os.environ["REPO_URL"],
    "branch": os.environ.get("BRANCH", "main"),
    "autoDeployTrigger": "commit",
    "envVars": [
        {"key": "PYTHON_VERSION", "value": os.environ.get("PYTHON_VERSION", "3.12.8")},
        {"key": "MIN_RAID_SECONDS", "value": os.environ.get("MIN_RAID_SECONDS", "300")},
    ],
    "serviceDetails": {
        "runtime": "python",
        "region": os.environ.get("REGION", "frankfurt"),
        "plan": os.environ.get("PLAN", "free"),
        "numInstances": 1,
        "healthCheckPath": "/healthz",
        "envSpecificDetails": {
            "buildCommand": "pip install -r requirements.txt",
            "startCommand": "python server.py",
        },
    },
}
if root_dir:
    payload["rootDir"] = root_dir
print(json.dumps(payload))
PY
)"

response="$(curl -fsS -X POST "${API}/services" \
  -H "${AUTH}" \
  -H 'Content-Type: application/json' \
  -d "${payload}")"

printf '%s' "${response}" | python3 -m json.tool
