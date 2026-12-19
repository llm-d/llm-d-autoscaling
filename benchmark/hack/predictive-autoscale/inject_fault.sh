#!/bin/bash
# inject_fault.sh -- inject reproducible autoscaling failure modes (C1-C5)
# against a running llm-d benchmark namespace.
#
# Usage:
#   inject_fault.sh -n <namespace> -m <mode> [-l <pod_label>] [-d <duration_s>]
#                   [-q <max_pods>] [-D <decode_deployment>] [-o <audit_json>]
#
# Modes:
#   pod-kill       (C1)  Delete one ready model-server pod mid-run.
#   gray-hang      (C2)  Pause vLLM worker process (SIGSTOP) for duration, then resume.
#   pd-coldstart   (C3)  Inject an initContainer sleep on the decode Deployment to delay readiness.
#   epp-restart    (C4a) Delete the EPP router pod to test state recovery and fallback.
#   metric-freeze  (C4b) Remove EPP metrics scrape label for duration, then restore.
#   quota-stockout (C5)  Create a temporary ResourceQuota capping pod count, then delete.

set -euo pipefail

NAMESPACE=""
MODE=""
LABEL="llm-d.ai/role=decode"
DURATION=180
MAX_PODS=2
DEPLOYMENT=""
AUDIT_FILE=""
AFFECTED_PODS=""

usage() {
  echo "Usage: $0 -n <namespace> -m <pod-kill|gray-hang|pd-coldstart|epp-restart|metric-freeze|quota-stockout> [-l <label>] [-d <duration_s>] [-q <max_pods>] [-D <deployment>] [-o <audit_json>]" >&2
}

while getopts "n:m:l:d:q:D:o:h" opt; do
  case "$opt" in
    n) NAMESPACE="$OPTARG" ;;
    m) MODE="$OPTARG" ;;
    l) LABEL="$OPTARG" ;;
    d) DURATION="$OPTARG" ;;
    q) MAX_PODS="$OPTARG" ;;
    D) DEPLOYMENT="$OPTARG" ;;
    o) AUDIT_FILE="$OPTARG" ;;
    h) usage; exit 0 ;;
    *) usage; exit 1 ;;
  esac
done

if [ -z "$NAMESPACE" ] || [ -z "$MODE" ]; then
  echo "Error: -n and -m are required" >&2
  usage
  exit 1
fi

KUBECTL=$(command -v kubectl || command -v oc || true)
if [ -z "$KUBECTL" ]; then
  echo "Error: kubectl or oc not found on PATH" >&2
  exit 1
fi

first_running_pod() {
  local selector="$1"
  "$KUBECTL" -n "$NAMESPACE" get pods -l "$selector" \
    --field-selector=status.phase=Running \
    -o jsonpath='{.items[0].metadata.name}' 2>/dev/null || true
}

discover_decode_deployment() {
  local dep
  dep=$("$KUBECTL" -n "$NAMESPACE" get deployments -l "llm-d.ai/role=decode" \
    -o jsonpath='{.items[0].metadata.name}' 2>/dev/null || true)
  if [ -z "$dep" ]; then
    dep=$("$KUBECTL" -n "$NAMESPACE" get deployments \
      -o jsonpath='{range .items[*]}{.metadata.name}{"\n"}{end}' 2>/dev/null \
      | grep -m1 'decode' || true)
  fi
  printf '%s' "$dep"
}

write_audit_record() {
  [ -z "$AUDIT_FILE" ] && return 0
  local end_ts end_epoch
  end_ts=$(date -u +%Y-%m-%dT%H:%M:%SZ)
  end_epoch=$(date -u +%s)
  if command -v python3 >/dev/null 2>&1; then
    AUDIT_FILE="$AUDIT_FILE" \
    FAULT_MODE="$MODE" \
    FAULT_NS="$NAMESPACE" \
    START_TS="$START_TS" \
    END_TS="$end_ts" \
    START_EPOCH="$START_EPOCH" \
    END_EPOCH="$end_epoch" \
    DURATION="$DURATION" \
    AFFECTED_PODS="$AFFECTED_PODS" \
    python3 - <<'PYEOF'
import json
import os
from pathlib import Path

path = Path(os.environ["AUDIT_FILE"])
path.parent.mkdir(parents=True, exist_ok=True)
records = []
if path.exists():
    try:
        parsed = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(parsed, list):
            records = parsed
    except json.JSONDecodeError:
        records = []
pods = [p for p in os.environ.get("AFFECTED_PODS", "").split() if p]
records.append({
    "name": os.environ["FAULT_MODE"],
    "mode": os.environ["FAULT_MODE"],
    "namespace": os.environ["FAULT_NS"],
    "started_at": os.environ["START_TS"],
    "ended_at": os.environ["END_TS"],
    "executed_epoch": float(os.environ["START_EPOCH"]),
    "reverted_epoch": float(os.environ["END_EPOCH"]),
    "duration_s": int(os.environ["DURATION"]),
    "affected_pods": pods,
})
path.write_text(json.dumps(records, indent=2) + "\n", encoding="utf-8")
PYEOF
  else
    echo "Warning: python3 not found; skipping audit JSON write to ${AUDIT_FILE}" >&2
  fi
}

START_TS=$(date -u +%Y-%m-%dT%H:%M:%SZ)
START_EPOCH=$(date -u +%s)
echo "FAULT-START mode=${MODE} namespace=${NAMESPACE} ts=${START_TS}"

case "$MODE" in
  pod-kill)
    POD=$(first_running_pod "$LABEL")
    if [ -z "$POD" ]; then
      echo "Error: no running pod found for label ${LABEL}" >&2
      exit 1
    fi
    AFFECTED_PODS="$POD"
    echo "Deleting pod ${POD}"
    "$KUBECTL" -n "$NAMESPACE" delete pod "$POD" --grace-period=0 --force
    ;;

  gray-hang)
    POD=$(first_running_pod "$LABEL")
    if [ -z "$POD" ]; then
      echo "Error: no running pod found for label ${LABEL}" >&2
      exit 1
    fi
    AFFECTED_PODS="$POD"
    echo "Sending SIGSTOP to python workers in ${POD} for ${DURATION}s"
    "$KUBECTL" -n "$NAMESPACE" exec "$POD" -- sh -c 'kill -STOP $(pidof python3 python 2>/dev/null || echo 1)'
    trap '"$KUBECTL" -n "$NAMESPACE" exec "$POD" -- sh -c "kill -CONT \$(pidof python3 python 2>/dev/null || echo 1)" || true' EXIT
    sleep "$DURATION"
    echo "Resuming python workers in ${POD}"
    "$KUBECTL" -n "$NAMESPACE" exec "$POD" -- sh -c 'kill -CONT $(pidof python3 python 2>/dev/null || echo 1)'
    trap - EXIT
    ;;

  pd-coldstart)
    if [ -z "$DEPLOYMENT" ]; then
      DEPLOYMENT=$(discover_decode_deployment)
    fi
    if [ -z "$DEPLOYMENT" ]; then
      echo "Error: no decode Deployment found in ${NAMESPACE} (pass -D <deployment>)" >&2
      exit 1
    fi
    AFFECTED_PODS="$DEPLOYMENT"
    echo "Injecting ${DURATION}s startup-delay initContainer into Deployment ${DEPLOYMENT}"
    "$KUBECTL" -n "$NAMESPACE" patch deployment "$DEPLOYMENT" --type=strategic \
      -p "{\"spec\":{\"template\":{\"spec\":{\"initContainers\":[{\"name\":\"autoscale-startup-delay\",\"image\":\"busybox:1.36\",\"command\":[\"sh\",\"-c\",\"sleep ${DURATION}\"]}]}}}}"
    trap '"$KUBECTL" -n "$NAMESPACE" patch deployment "$DEPLOYMENT" --type=strategic -p "{\"spec\":{\"template\":{\"spec\":{\"initContainers\":[{\"name\":\"autoscale-startup-delay\",\"\$patch\":\"delete\"}]}}}}" || true' EXIT
    sleep "$DURATION"
    echo "Removing startup-delay initContainer from Deployment ${DEPLOYMENT}"
    "$KUBECTL" -n "$NAMESPACE" patch deployment "$DEPLOYMENT" --type=strategic \
      -p '{"spec":{"template":{"spec":{"initContainers":[{"name":"autoscale-startup-delay","$patch":"delete"}]}}}}'
    trap - EXIT
    ;;

  epp-restart)
    EPP_POD=$(first_running_pod "app.kubernetes.io/component=epp")
    if [ -z "$EPP_POD" ]; then
      EPP_POD=$(first_running_pod "app=epp")
    fi
    if [ -z "$EPP_POD" ]; then
      EPP_POD=$(first_running_pod "llm-d.ai/igw-mode=llm-d-router-gateway")
    fi
    if [ -z "$EPP_POD" ]; then
      EPP_POD=$("$KUBECTL" -n "$NAMESPACE" get pods --field-selector=status.phase=Running \
        -o jsonpath='{range .items[*]}{.metadata.name}{"\n"}{end}' | grep -E '(^|-)epp(-|$)' | head -n 1 || true)
    fi
    if [ -z "$EPP_POD" ]; then
      echo "Error: no running EPP pod found in ${NAMESPACE}" >&2
      exit 1
    fi
    AFFECTED_PODS="$EPP_POD"
    echo "Restarting EPP pod ${EPP_POD}"
    "$KUBECTL" -n "$NAMESPACE" delete pod "$EPP_POD" --grace-period=0 --force
    ;;

  metric-freeze)
    SM=$("$KUBECTL" -n "$NAMESPACE" get servicemonitor -o jsonpath='{.items[0].metadata.name}' 2>/dev/null || true)
    if [ -z "$SM" ]; then
      echo "Error: no ServiceMonitor found in ${NAMESPACE}" >&2
      exit 1
    fi
    AFFECTED_PODS="$SM"
    echo "Pausing ServiceMonitor ${SM} scrape selector for ${DURATION}s"
    "$KUBECTL" -n "$NAMESPACE" patch servicemonitor "$SM" --type=merge \
      -p '{"spec":{"selector":{"matchLabels":{"autoscale-chaos-freeze":"true"}}}}'
    trap '"$KUBECTL" -n "$NAMESPACE" patch servicemonitor "$SM" --type=json -p "[{\"op\":\"remove\",\"path\":\"/spec/selector/matchLabels/autoscale-chaos-freeze\"}]" || true' EXIT
    sleep "$DURATION"
    echo "Restoring ServiceMonitor ${SM}"
    "$KUBECTL" -n "$NAMESPACE" patch servicemonitor "$SM" --type=json \
      -p '[{"op":"remove","path":"/spec/selector/matchLabels/autoscale-chaos-freeze"}]'
    trap - EXIT
    ;;

  quota-stockout)
    echo "Applying temporary pod ResourceQuota (pods=${MAX_PODS}) for ${DURATION}s"
    cat <<EOF | "$KUBECTL" -n "$NAMESPACE" apply -f -
apiVersion: v1
kind: ResourceQuota
metadata:
  name: autoscale-chaos-stockout
spec:
  hard:
    pods: "${MAX_PODS}"
EOF
    trap '"$KUBECTL" -n "$NAMESPACE" delete resourcequota autoscale-chaos-stockout --ignore-not-found || true' EXIT
    sleep "$DURATION"
    echo "Removing temporary ResourceQuota"
    "$KUBECTL" -n "$NAMESPACE" delete resourcequota autoscale-chaos-stockout --ignore-not-found
    trap - EXIT
    ;;

  *)
    echo "Error: unknown mode '${MODE}'" >&2
    usage
    exit 1
    ;;
esac

write_audit_record
echo "FAULT-END mode=${MODE} namespace=${NAMESPACE} ts=$(date -u +%Y-%m-%dT%H:%M:%SZ)"
