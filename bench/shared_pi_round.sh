#!/bin/bash
# One ws job for a round of Pi runs on a model the shared interactive server
# already holds (Dory by default), one run at a time. No server is started and
# the card is not touched. A finished run leaves a marker, so a requeued job
# resumes where it stopped.
#   ws submit ... -- bench/shared_pi_round.sh <runs-out> <cache> <spec>...
# where each spec is "task:arm:statement:model-label".
set -u
out=$1; cache=$2; shift 2
done_dir=$out/.shared-pi-round-done; mkdir -p "$done_dir"
export BENCH_PI_BASE=${BENCH_PI_BASE:-http://localhost:8005/v1}
export BENCH_PI_CONTEXT=${BENCH_PI_CONTEXT:-28000} BENCH_PI_MAX_TOKENS=${BENCH_PI_MAX_TOKENS:-8192}
total=$#; i=0
for spec in "$@"; do
  i=$((i+1)); echo "chunk $i/$total $spec"
  IFS=: read -r task arm statement model <<<"$spec"
  marker="$done_dir/$model.$task.$arm.$statement"
  [ -e "$marker" ] && continue
  BENCH_STATEMENT=$statement python3 -m bench.run --task "$task" --arm "$arm" --agent pi \
    --model "$model" --timeout 10800 --out "$out" --cache "$cache" > "$marker.log" 2>&1 && touch "$marker"
done
