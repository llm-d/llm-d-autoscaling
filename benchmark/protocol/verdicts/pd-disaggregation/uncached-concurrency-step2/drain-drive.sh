#!/bin/bash
# Pin decode with KEDA paused-replicas, run the load in drain-runner, and step decode down.
#   drive.sh CONTEXT NS DECODE_SO OUTDIR STAGES MIXES "T:N T:N ..."
set -u
CTX=$1; NS=$2; SO=$3; OUT=$4; STAGES=$5; MIXES=$6; STEPS=$7
K="kubectl --context=$CTX -n $NS"
ev(){ echo "$(date +%s),$*" | tee -a $OUT/events.csv; }
ev "load start: stages $STAGES mixes $MIXES"
T0=$(date +%s)
for s in $STEPS; do
  t=${s%%:*}; n=${s##*:}
  while [ $(( $(date +%s) - T0 )) -lt $t ]; do sleep 1; done
  $K annotate scaledobject $SO autoscaling.keda.sh/paused-replicas="$n" --overwrite >/dev/null && ev "decode paused-replicas -> $n"
done
ev "steps done"
