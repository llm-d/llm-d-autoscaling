#!/usr/bin/env bash
# Put the plant in a run's starting state (benchmark/protocol/5-gpu-evaluation.md §5.2).
#
#   arm.sh <namespace> <scaledobject> pin <replicas>    pause autoscaling at <replicas>, wait Ready
#   arm.sh <namespace> <scaledobject> active [<window>] pin at minReplicaCount, wait <window> s
#                                                       (default 90) for rate windows to empty,
#                                                       then resume autoscaling
#   arm.sh <namespace> <scaledobject> zero [<window>]   pin at 0, wait, resume (minReplicaCount 0)
#   arm.sh <namespace> <scaledobject> status            print spec, Ready and the pause annotation
#
# Uses KEDA's autoscaling.keda.sh/paused-replicas annotation; while it is set KEDA
# holds the target at the given count and the HPA computes nothing.
# A DisaggregatedSetRoleScaler target has no .status.readyReplicas: its Ready
# count is the Ready, non-terminating pods matching its .status.selector (one
# leader pod per replica), and its .status.replicas must also reach the count.
# KUBECTL may carry --context, e.g. KUBECTL="kubectl --context foo".
set -euo pipefail

NS=${1:?usage: arm.sh <namespace> <scaledobject> pin|active|zero|status [arg]}
SO=${2:?scaledobject name}
CMD=${3:?pin|active|zero|status}
ARG=${4:-}
K=${KUBECTL:-kubectl}
PAUSE=autoscaling.keda.sh/paused-replicas

target() {
  $K -n "$NS" get scaledobject "$SO" \
    -o jsonpath='{.spec.scaleTargetRef.kind}/{.spec.scaleTargetRef.name}'
}

field() { $K -n "$NS" get "$(target)" -o jsonpath="$1"; }

ready_count() {
  if [[ "$(target)" != DisaggregatedSetRoleScaler/* ]]; then
    field '{.status.readyReplicas}'
    return
  fi
  local sel
  sel=$(field '{.status.selector}')
  [[ -n "$sel" ]] || { echo 0; return; }
  $K -n "$NS" get pods -l "$sel" -o jsonpath='{range .items[*]}{.metadata.deletionTimestamp}{"|"}{range .status.conditions[?(@.type=="Ready")]}{.status}{end}{"\n"}{end}' \
    | awk -F'|' '$1 == "" && $2 == "True"' | wc -l | tr -d ' '
}

wait_ready() {  # <replicas>
  local want=$1 ready spec observed
  for _ in $(seq 1 180); do
    ready=$(ready_count)
    spec=$(field '{.spec.replicas}')
    observed=$want
    if [[ "$(target)" == DisaggregatedSetRoleScaler/* ]]; then
      observed=$(field '{.status.replicas}')
    fi
    if [[ "${ready:-0}" == "$want" && "$spec" == "$want" && "${observed:-0}" == "$want" ]]; then
      echo "$(target): $want Ready"
      return 0
    fi
    sleep 10
  done
  local extra=""
  [[ "$(target)" == DisaggregatedSetRoleScaler/* ]] && extra=", status.replicas ${observed:-0}"
  echo "timed out waiting for $want Ready (spec ${spec:-?}, Ready ${ready:-0}$extra)" >&2
  return 1
}

pin() {  # <replicas>
  $K -n "$NS" annotate scaledobject "$SO" --overwrite "$PAUSE=$1" >/dev/null
  wait_ready "$1"
}

resume() {
  $K -n "$NS" annotate scaledobject "$SO" "$PAUSE-" >/dev/null
  echo "$SO: autoscaling resumed"
}

case $CMD in
  pin) pin "${ARG:?replicas}" ;;
  active)
    pin "$($K -n "$NS" get scaledobject "$SO" -o jsonpath='{.spec.minReplicaCount}')"
    sleep "${ARG:-90}"
    resume ;;
  zero)
    pin 0
    sleep "${ARG:-90}"
    resume ;;
  status)
    echo "target $(target): spec $(field '{.spec.replicas}'), Ready $(ready_count)"
    echo "paused-replicas: $($K -n "$NS" get scaledobject "$SO" \
      -o jsonpath="{.metadata.annotations.autoscaling\.keda\.sh/paused-replicas}")" ;;
  *) echo "unknown command $CMD" >&2; exit 2 ;;
esac
