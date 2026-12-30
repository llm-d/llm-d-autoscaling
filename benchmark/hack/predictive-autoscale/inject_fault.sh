#!/bin/bash
# inject_fault.sh -- inject reproducible autoscaling failure modes (C1-C5)
# against a running llm-d benchmark namespace.
#
# Usage:
#   inject_fault.sh -n <namespace> -m <mode> [-l <pod_label>] [-d <duration_s>]
#                   [-S <startup_delay_s>] [-I <init_image>] [-P <proc_pattern>]
#                   [-e <epp_label>] [-K <auto|servicemonitor|podmonitor>]
#                   [-M <monitor_name>] [-q <max_pods>] [-G <max_gpus>]
#                   [-D <decode_deployment>] [-o <audit_json>]
#
# Modes:
#   pod-kill       (C1)  Delete one ready model-server pod mid-run.
#   gray-hang      (C2)  Pause non-PID-1 serving workers (SIGSTOP) for duration, then resume.
#   pd-coldstart   (C3)  Inject a startup-delay initContainer on the scaled Deployment.
#   epp-restart    (C4a) Delete the EPP router pod to test state recovery and fallback.
#   metric-freeze  (C4b) Freeze the EPP ServiceMonitor/PodMonitor scrape selector, then restore.
#   quota-stockout (C5)  Apply a temporary GPU or pod ResourceQuota to block scale-up, then delete.

set -euo pipefail

NAMESPACE=""
MODE=""
LABEL="llm-d.ai/role=decode"
EPP_LABEL=""
DURATION=180
STARTUP_DELAY=""
INIT_IMAGE=""
PROC_PATTERN="python|vllm|EngineCore"
MONITOR_KIND="auto"
MONITOR_NAME=""
MAX_PODS=""
MAX_GPUS=""
DEPLOYMENT=""
AUDIT_FILE=""
AFFECTED_PODS=""

# Cleanup state shared with EXIT/INT/TERM trap handler.
CLEANUP_MODE=""
CLEANUP_DONE=0
AUDIT_WRITTEN=0
SLEEP_PID=""
PAUSED_POD=""
PAUSED_PIDS=""
PATCHED_DEPLOYMENT=""
FROZEN_MONITOR_KIND=""
FROZEN_MONITOR_NAME=""
FROZEN_HAD_MATCH_LABELS=0
APPLIED_QUOTA=0

usage() {
  cat >&2 <<EOF
Usage: $0 -n <namespace> -m <pod-kill|gray-hang|pd-coldstart|epp-restart|metric-freeze|quota-stockout> [options]

Options:
  -n <namespace>     Target Kubernetes namespace (required)
  -m <mode>          Fault mode: pod-kill, gray-hang, pd-coldstart, epp-restart, metric-freeze, quota-stockout
  -l <label>         Serving pod label selector for C1/C2 (default: llm-d.ai/role=decode)
  -d <duration_s>    Fault hold duration in seconds for timed modes (default: 180)
  -S <delay_s>       C3 initContainer sleep duration in seconds (default: same as -d)
  -I <image>         C3 initContainer image (default: Deployment's primary container image; pass a shell image for distroless deployments like llm-d-inference-sim)
  -P <regex>         C2 worker command regex to SIGSTOP, excluding PID 1 (default: python|vllm|EngineCore)
  -e <label>         C4a EPP pod label selector override
  -K <kind>          C4b monitor kind: auto, servicemonitor, or podmonitor (default: auto)
  -M <name>          C4b explicit ServiceMonitor/PodMonitor name
  -q <max_pods>      C5 pod ResourceQuota ceiling (default: current active pod count in namespace)
  -G <max_gpus>      C5 GPU ResourceQuota ceiling (requests/limits nvidia.com/gpu; preferred on GPU clusters)
  -D <deployment>    C3 target Deployment name (default: auto-discovered decode Deployment)
  -o <audit_json>    Append fault metadata record (timestamps, mode, target) to JSON array file
  -h                 Show this help message
EOF
}

validate_nonneg_int() {
  local flag="$1"
  local val="$2"
  if ! [[ "$val" =~ ^[0-9]+$ ]]; then
    echo "Error: ${flag} must be a non-negative integer (got '${val}')" >&2
    exit 1
  fi
}

validate_pos_int() {
  local flag="$1"
  local val="$2"
  if ! [[ "$val" =~ ^[1-9][0-9]*$ ]]; then
    echo "Error: ${flag} must be a positive integer (got '${val}')" >&2
    exit 1
  fi
}

while getopts "n:m:l:d:S:I:P:e:K:M:q:G:D:o:h" opt; do
  case "$opt" in
    n) NAMESPACE="$OPTARG" ;;
    m) MODE="$OPTARG" ;;
    l) LABEL="$OPTARG" ;;
    d) DURATION="$OPTARG" ;;
    S) STARTUP_DELAY="$OPTARG" ;;
    I) INIT_IMAGE="$OPTARG" ;;
    P) PROC_PATTERN="$OPTARG" ;;
    e) EPP_LABEL="$OPTARG" ;;
    K) MONITOR_KIND="$OPTARG" ;;
    M) MONITOR_NAME="$OPTARG" ;;
    q) MAX_PODS="$OPTARG" ;;
    G) MAX_GPUS="$OPTARG" ;;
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

validate_pos_int "-d" "$DURATION"
if [ -n "$STARTUP_DELAY" ]; then
  validate_pos_int "-S" "$STARTUP_DELAY"
else
  STARTUP_DELAY="$DURATION"
fi
if [ -n "$MAX_PODS" ]; then
  validate_nonneg_int "-q" "$MAX_PODS"
fi
if [ -n "$MAX_GPUS" ]; then
  validate_nonneg_int "-G" "$MAX_GPUS"
fi
if [ -n "$MAX_PODS" ] && [ -n "$MAX_GPUS" ]; then
  echo "Error: -q and -G are mutually exclusive; pass either pod or GPU quota ceiling" >&2
  exit 1
fi
case "$MONITOR_KIND" in
  auto|servicemonitor|podmonitor) ;;
  *)
    echo "Error: -K must be one of auto, servicemonitor, podmonitor (got '${MONITOR_KIND}')" >&2
    exit 1
    ;;
esac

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

discover_epp_monitor_of_kind() {
  local kind="$1"
  local names
  names=$("$KUBECTL" -n "$NAMESPACE" get "$kind" \
    -o jsonpath='{range .items[*]}{.metadata.name}{"\n"}{end}' 2>/dev/null || true)
  [ -z "$names" ] && return 1

  local matched=""
  local count=0
  local name
  while IFS= read -r name; do
    [ -z "$name" ] && continue
    if printf '%s\n' "$name" | grep -Eiq '(^|[-_])(epp|router|gateway)([-_]|$)'; then
      matched="${matched:+${matched}$'\n'}${name}"
      count=$((count + 1))
    fi
  done <<< "$names"

  if [ "$count" -eq 1 ]; then
    printf '%s' "$matched"
    return 0
  fi
  if [ "$count" -gt 1 ]; then
    echo "Error: multiple EPP-like ${kind} objects found in ${NAMESPACE}; pass -M <name>:" >&2
    printf '%s\n' "$matched" >&2
    return 2
  fi
  return 1
}

restore_gray_hang() {
  if [ -n "$PAUSED_POD" ] && [ -n "$PAUSED_PIDS" ]; then
    local -a pid_args=()
    read -r -a pid_args <<< "$PAUSED_PIDS"
    echo "Resuming worker PIDs (${PAUSED_PIDS}) in ${PAUSED_POD}"
    "$KUBECTL" -n "$NAMESPACE" exec "$PAUSED_POD" -- \
      sh -c 'for p in "$@"; do kill -CONT "$p" 2>/dev/null || true; done' _ "${pid_args[@]}" || true
  fi
}

restore_pd_coldstart() {
  if [ -n "$PATCHED_DEPLOYMENT" ]; then
    echo "Removing startup-delay initContainer from Deployment ${PATCHED_DEPLOYMENT}"
    "$KUBECTL" -n "$NAMESPACE" patch deployment "$PATCHED_DEPLOYMENT" --type=strategic \
      -p '{"spec":{"template":{"spec":{"initContainers":[{"name":"autoscale-startup-delay","$patch":"delete"}]}}}}' || true
  fi
}

restore_metric_freeze() {
  if [ -n "$FROZEN_MONITOR_KIND" ] && [ -n "$FROZEN_MONITOR_NAME" ]; then
    echo "Restoring ${FROZEN_MONITOR_KIND}/${FROZEN_MONITOR_NAME}"
    if [ "$FROZEN_HAD_MATCH_LABELS" -eq 1 ]; then
      "$KUBECTL" -n "$NAMESPACE" patch "$FROZEN_MONITOR_KIND" "$FROZEN_MONITOR_NAME" --type=json \
        -p '[{"op":"remove","path":"/spec/selector/matchLabels/autoscale-chaos-freeze"}]' || true
    else
      "$KUBECTL" -n "$NAMESPACE" patch "$FROZEN_MONITOR_KIND" "$FROZEN_MONITOR_NAME" --type=json \
        -p '[{"op":"remove","path":"/spec/selector/matchLabels"}]' || true
    fi
  fi
}

restore_quota_stockout() {
  if [ "$APPLIED_QUOTA" -eq 1 ]; then
    echo "Removing temporary ResourceQuota autoscale-chaos-stockout"
    "$KUBECTL" -n "$NAMESPACE" delete resourcequota autoscale-chaos-stockout --ignore-not-found || true
  fi
}

write_audit_record() {
  [ -z "$AUDIT_FILE" ] && return 0
  [ "$AUDIT_WRITTEN" -eq 1 ] && return 0
  AUDIT_WRITTEN=1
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

interruptible_sleep() {
  sleep "$1" &
  SLEEP_PID=$!
  wait "$SLEEP_PID"
  SLEEP_PID=""
}

cleanup() {
  local rc=$?
  if [ -n "$SLEEP_PID" ]; then
    kill "$SLEEP_PID" 2>/dev/null || true
    SLEEP_PID=""
  fi
  if [ "$CLEANUP_DONE" -eq 0 ] && [ -n "$CLEANUP_MODE" ]; then
    CLEANUP_DONE=1
    case "$CLEANUP_MODE" in
      gray-hang)      restore_gray_hang ;;
      pd-coldstart)   restore_pd_coldstart ;;
      metric-freeze)  restore_metric_freeze ;;
      quota-stockout) restore_quota_stockout ;;
    esac
    write_audit_record
  fi
  return "$rc"
}

on_signal() {
  if [ -n "$SLEEP_PID" ]; then
    kill "$SLEEP_PID" 2>/dev/null || true
    SLEEP_PID=""
  fi
  exit 130
}

trap on_signal INT TERM
trap cleanup EXIT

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
    echo "Discovering non-PID-1 worker PIDs matching '${PROC_PATTERN}' in ${POD}"
    # Discover worker PIDs directly from /proc (no pidof/ps/awk dependency) and
    # refuse PID 1 because Linux kernels silently ignore SIGSTOP on PID 1.
    # Passing via sh -c avoids requiring kubectl exec -i stdin forwarding.
    # shellcheck disable=SC2016
    GRAY_HANG_SCRIPT='
set -eu
pattern="$1"
ancestors=" $$ "
cur="$$"
while [ -n "$cur" ] && [ "$cur" != "0" ] && [ "$cur" != "1" ]; do
  [ -r "/proc/$cur/stat" ] || break
  IFS= read -r stat_line < "/proc/$cur/stat" || break
  rest="${stat_line##*) }"
  set -- $rest
  parent="${2:-}"
  [ -n "$parent" ] || break
  case "$ancestors" in
    *" $parent "*) break ;;
  esac
  ancestors="${ancestors}${parent} "
  cur="$parent"
done

pids=""
pid1_matched=0
if printf "x\n" | grep -Eal "x" >/dev/null 2>&1; then
  candidates=$(grep -Eal "$pattern" /proc/[0-9]*/cmdline 2>/dev/null || true)
else
  candidates=""
  for d in /proc/[0-9]*; do
    [ -r "$d/cmdline" ] || continue
    cmd=$(tr "\0" " " < "$d/cmdline" 2>/dev/null || true)
    [ -n "$cmd" ] || continue
    if printf "%s\n" "$cmd" | grep -Eq "$pattern"; then
      candidates="${candidates:+${candidates} }${d}/cmdline"
    fi
  done
fi
for f in $candidates; do
  d="${f%/cmdline}"
  [ -r "$d/stat" ] || continue
  pid="${d#/proc/}"
  case "$ancestors" in
    *" $pid "*) continue ;;
  esac
  IFS= read -r stat_line < "$d/stat" || continue
  rest="${stat_line##*) }"
  set -- $rest
  ppid="${2:-}"
  [ "$ppid" = "$$" ] && continue
  if [ "$pid" = "1" ]; then
    pid1_matched=1
  else
    pids="${pids:+${pids} }${pid}"
  fi
done
if [ -z "$pids" ]; then
  if [ "$pid1_matched" -eq 1 ]; then
    echo "Error: only PID 1 matched '\''${pattern}'\''; Linux kernels silently ignore SIGSTOP on container PID 1. Use a multi-process worker (e.g., vLLM EngineCore) or pod-kill mode." >&2
  else
    echo "Error: no non-PID-1 worker process matching '\''${pattern}'\'' found in container." >&2
  fi
  exit 1
fi
stopped_pids=""
for p in $pids; do
  if kill -STOP "$p" 2>/dev/null; then
    stopped_pids="${stopped_pids:+${stopped_pids} }${p}"
  fi
done
if [ -z "$stopped_pids" ]; then
  echo "Error: failed to send SIGSTOP to any target PID (${pids})." >&2
  exit 1
fi
stopped=0
tries=0
while [ "$tries" -lt 10 ] && [ "$stopped" -ne 1 ]; do
  for p in $stopped_pids; do
    [ -r "/proc/$p/stat" ] || continue
    IFS= read -r stat_line < "/proc/$p/stat" || continue
    rest="${stat_line##*) }"
    set -- $rest
    state="${1:-}"
    if [ "$state" = "T" ] || [ "$state" = "t" ]; then
      stopped=1
      break
    fi
  done
  if [ "$stopped" -ne 1 ]; then
    sleep 0.1 2>/dev/null || sleep 1
    tries=$((tries + 1))
  fi
done
if [ "$stopped" -ne 1 ]; then
  for p in $stopped_pids; do
    kill -CONT "$p" 2>/dev/null || true
  done
  echo "Error: SIGSTOP did not stop any target PID (${stopped_pids})." >&2
  exit 1
fi
printf "%s" "$stopped_pids"
'
    PAUSED_PIDS=$("$KUBECTL" -n "$NAMESPACE" exec "$POD" -- sh -c "$GRAY_HANG_SCRIPT" _ "$PROC_PATTERN")
    PAUSED_POD="$POD"
    CLEANUP_MODE="gray-hang"
    echo "Paused worker PIDs (${PAUSED_PIDS}) in ${POD} for ${DURATION}s"
    interruptible_sleep "$DURATION"
    CLEANUP_DONE=1
    restore_gray_hang
    ;;

  pd-coldstart)
    if [ -z "$DEPLOYMENT" ]; then
      DEPLOYMENT=$(discover_decode_deployment)
    fi
    if [ -z "$DEPLOYMENT" ]; then
      echo "Error: no decode Deployment found in ${NAMESPACE} (pass -D <deployment>)" >&2
      exit 1
    fi
    if [ -z "$INIT_IMAGE" ]; then
      INIT_IMAGE=$("$KUBECTL" -n "$NAMESPACE" get deployment "$DEPLOYMENT" \
        -o jsonpath='{.spec.template.spec.containers[0].image}' 2>/dev/null || true)
    fi
    if [ -z "$INIT_IMAGE" ]; then
      echo "Error: could not determine container image for Deployment ${DEPLOYMENT} (pass -I <image>)" >&2
      exit 1
    fi
    CURRENT_REPLICAS=$("$KUBECTL" -n "$NAMESPACE" get deployment "$DEPLOYMENT" \
      -o jsonpath='{.spec.replicas}' 2>/dev/null || echo "0")
    if [ "${CURRENT_REPLICAS:-0}" -gt 0 ]; then
      echo "Warning: Deployment ${DEPLOYMENT} currently has ${CURRENT_REPLICAS} replica(s); patching spec.template.spec.initContainers triggers a rolling update. Arm pd-coldstart before scaling up or ensure maxUnavailable=0." >&2
    fi
    AFFECTED_PODS="$DEPLOYMENT"
    ADD_PATCH=$(printf '{"spec":{"template":{"spec":{"initContainers":[{"name":"autoscale-startup-delay","image":"%s","command":["sh","-c","sleep %s"]}]}}}}' "$INIT_IMAGE" "$STARTUP_DELAY")
    echo "Injecting ${STARTUP_DELAY}s startup-delay initContainer (image=${INIT_IMAGE}) into Deployment ${DEPLOYMENT} for ${DURATION}s"
    PATCHED_DEPLOYMENT="$DEPLOYMENT"
    CLEANUP_MODE="pd-coldstart"
    "$KUBECTL" -n "$NAMESPACE" patch deployment "$DEPLOYMENT" --type=strategic -p "$ADD_PATCH"
    interruptible_sleep "$DURATION"
    CLEANUP_DONE=1
    restore_pd_coldstart
    ;;

  epp-restart)
    EPP_POD=""
    if [ -n "$EPP_LABEL" ]; then
      EPP_POD=$(first_running_pod "$EPP_LABEL")
    else
      EPP_POD=$(first_running_pod "app.kubernetes.io/component=epp")
      if [ -z "$EPP_POD" ]; then
        EPP_POD=$(first_running_pod "app=epp")
      fi
      if [ -z "$EPP_POD" ]; then
        EPP_POD=$(first_running_pod "llm-d.ai/igw-mode=llm-d-router-gateway")
      fi
      if [ -z "$EPP_POD" ]; then
        EPP_POD=$("$KUBECTL" -n "$NAMESPACE" get pods --field-selector=status.phase=Running \
          -o jsonpath='{range .items[*]}{.metadata.name}{"\n"}{end}' \
          | grep -E '(^|-)epp(-|$)' | head -n 1 || true)
      fi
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
    RESOLVED_KIND=""
    RESOLVED_NAME=""
    if [ -n "$MONITOR_NAME" ]; then
      if [ "$MONITOR_KIND" = "auto" ]; then
        if "$KUBECTL" -n "$NAMESPACE" get servicemonitor "$MONITOR_NAME" >/dev/null 2>&1; then
          RESOLVED_KIND="servicemonitor"
        elif "$KUBECTL" -n "$NAMESPACE" get podmonitor "$MONITOR_NAME" >/dev/null 2>&1; then
          RESOLVED_KIND="podmonitor"
        else
          echo "Error: monitor '${MONITOR_NAME}' not found as ServiceMonitor or PodMonitor in ${NAMESPACE}" >&2
          exit 1
        fi
      else
        if ! "$KUBECTL" -n "$NAMESPACE" get "$MONITOR_KIND" "$MONITOR_NAME" >/dev/null 2>&1; then
          echo "Error: ${MONITOR_KIND}/${MONITOR_NAME} not found in ${NAMESPACE}" >&2
          exit 1
        fi
        RESOLVED_KIND="$MONITOR_KIND"
      fi
      RESOLVED_NAME="$MONITOR_NAME"
    else
      if [ "$MONITOR_KIND" = "auto" ] || [ "$MONITOR_KIND" = "servicemonitor" ]; then
        rc=0
        RESOLVED_NAME=$(discover_epp_monitor_of_kind "servicemonitor") || rc=$?
        if [ "$rc" -eq 0 ] && [ -n "$RESOLVED_NAME" ]; then
          RESOLVED_KIND="servicemonitor"
        elif [ "$rc" -eq 2 ]; then
          exit 1
        fi
      fi
      if [ -z "$RESOLVED_NAME" ] && { [ "$MONITOR_KIND" = "auto" ] || [ "$MONITOR_KIND" = "podmonitor" ]; }; then
        rc=0
        RESOLVED_NAME=$(discover_epp_monitor_of_kind "podmonitor") || rc=$?
        if [ "$rc" -eq 0 ] && [ -n "$RESOLVED_NAME" ]; then
          RESOLVED_KIND="podmonitor"
        elif [ "$rc" -eq 2 ]; then
          exit 1
        fi
      fi
      if [ -z "$RESOLVED_NAME" ]; then
        echo "Error: no EPP ServiceMonitor or PodMonitor auto-discovered in ${NAMESPACE} (pass -M <name> and optionally -K servicemonitor|podmonitor)." >&2
        echo "Available ServiceMonitors:" >&2
        "$KUBECTL" -n "$NAMESPACE" get servicemonitor -o name 2>/dev/null >&2 || true
        echo "Available PodMonitors:" >&2
        "$KUBECTL" -n "$NAMESPACE" get podmonitor -o name 2>/dev/null >&2 || true
        exit 1
      fi
    fi

    EXISTING_MATCH_LABELS=$("$KUBECTL" -n "$NAMESPACE" get "$RESOLVED_KIND" "$RESOLVED_NAME" \
      -o jsonpath='{.spec.selector.matchLabels}' 2>/dev/null || true)
    if [ -n "$EXISTING_MATCH_LABELS" ] && [ "$EXISTING_MATCH_LABELS" != "map[]" ] && [ "$EXISTING_MATCH_LABELS" != "{}" ]; then
      FROZEN_HAD_MATCH_LABELS=1
    else
      FROZEN_HAD_MATCH_LABELS=0
    fi

    AFFECTED_PODS="${RESOLVED_KIND}/${RESOLVED_NAME}"
    echo "Pausing ${RESOLVED_KIND}/${RESOLVED_NAME} scrape selector for ${DURATION}s"
    FROZEN_MONITOR_KIND="$RESOLVED_KIND"
    FROZEN_MONITOR_NAME="$RESOLVED_NAME"
    CLEANUP_MODE="metric-freeze"
    "$KUBECTL" -n "$NAMESPACE" patch "$RESOLVED_KIND" "$RESOLVED_NAME" --type=merge \
      -p '{"spec":{"selector":{"matchLabels":{"autoscale-chaos-freeze":"true"}}}}'
    interruptible_sleep "$DURATION"
    CLEANUP_DONE=1
    restore_metric_freeze
    ;;

  quota-stockout)
    AFFECTED_PODS="resourcequota/autoscale-chaos-stockout"
    APPLIED_QUOTA=1
    CLEANUP_MODE="quota-stockout"
    if [ -n "$MAX_GPUS" ]; then
      echo "Applying temporary GPU ResourceQuota (requests/limits nvidia.com/gpu=${MAX_GPUS}) for ${DURATION}s"
      cat <<EOF | "$KUBECTL" -n "$NAMESPACE" apply -f -
apiVersion: v1
kind: ResourceQuota
metadata:
  name: autoscale-chaos-stockout
spec:
  hard:
    requests.nvidia.com/gpu: "${MAX_GPUS}"
    limits.nvidia.com/gpu: "${MAX_GPUS}"
EOF
    else
      EXISTING_PODS=$("$KUBECTL" -n "$NAMESPACE" get pods \
        --field-selector=status.phase!=Succeeded,status.phase!=Failed \
        -o jsonpath='{range .items[*]}{.metadata.name}{"\n"}{end}' 2>/dev/null \
        | grep -c '.' || true)
      if [ -z "$MAX_PODS" ]; then
        MAX_PODS="$EXISTING_PODS"
        echo "Computed pod quota ceiling from current active pods in ${NAMESPACE}: pods=${MAX_PODS} (preserves EPP/Envoy/harness while blocking scale-up)"
      elif [ "$MAX_PODS" -lt "$EXISTING_PODS" ]; then
        echo "Warning: -q ${MAX_PODS} is below the ${EXISTING_PODS} active pod(s) in ${NAMESPACE}; pass -G <max_gpus> on GPU clusters to cap only GPU serving pods." >&2
      fi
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
    fi
    interruptible_sleep "$DURATION"
    CLEANUP_DONE=1
    restore_quota_stockout
    ;;

  *)
    echo "Error: unknown mode '${MODE}'" >&2
    usage
    exit 1
    ;;
esac

write_audit_record
echo "FAULT-END mode=${MODE} namespace=${NAMESPACE} ts=$(date -u +%Y-%m-%dT%H:%M:%SZ)"
