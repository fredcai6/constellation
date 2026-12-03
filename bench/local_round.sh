#!/bin/bash
# One ws job for a round of local-model runs under the Codex harness, one run at
# a time against the shared llama.cpp server (through the broker's front door),
# so each run's wall clock is its own. A finished run leaves a marker, so a
# requeued job resumes where it stopped.
#   ws submit ... -- bench/local_round.sh <runs-out> <cache> <model> <spec>...
# where each spec is "task:arm:statement" (statement: issue | ask).
set -u
out=$1; cache=$2; model=$3; shift 3
done_dir=$out/.local-round-done; mkdir -p "$done_dir"
total=$#; i=0
for spec in "$@"; do
  i=$((i+1)); echo "chunk $i/$total $spec"
  IFS=: read -r task arm statement <<<"$spec"
  marker="$done_dir/$model.$task.$arm.$statement"
  [ -e "$marker" ] && continue
  BENCH_STATEMENT=$statement python3 -m bench.run --task "$task" --arm "$arm" --agent codex --local \
    --model "$model" --timeout 10800 --out "$out" --cache "$cache" > "$marker.log" 2>&1 && touch "$marker"
done
