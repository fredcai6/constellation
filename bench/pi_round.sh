#!/bin/bash
# One ws job for a round of Pi runs on Qwen served by a llama.cpp server of the
# job's own, with multi-token prediction on: the GGUF carries its MTP head, and
# drafting pays only with one request at a time, so the server runs one slot.
# The job holds ~21 GB of the card through the queue (more than fits beside the
# interactive pair, so the broker lends the card), runs its specs one at a time,
# and stops the server on exit.
#   ws submit --vram 22G ... -- bench/pi_round.sh <runs-out> <cache> <spec>...
# where each spec is "task:arm:statement:model-label" (see pi_wrapper for labels).
set -u
out=$1; cache=$2; shift 2
port=18110; name=bench-pi-qwen-$$
done_dir=$out/.pi-round-done; mkdir -p "$done_dir"
docker run -d --rm --name $name --label "${WS_JOB_LABEL:-bench}" \
  --cpuset-cpus "${WS_JOB_CPUS:-0-3}" --memory "${WS_JOB_MEM_MIB:-8192}m" \
  --device /dev/kfd --device /dev/dri --group-add 44 --group-add 992 \
  -v /mnt/data/models:/models:ro -p 127.0.0.1:$port:8005 docker-llm:latest \
  --host 0.0.0.0 --port 8005 --model /models/gguf/Qwen3.8-27B-Q4_K_M.gguf --device ROCm0 \
  --alias local --ctx-size ${BENCH_CTX:-131072} --n-gpu-layers 999 --flash-attn on --parallel 1 --jinja \
  --cache-type-k q8_0 --cache-type-v q8_0 --ctx-checkpoints 64 --checkpoint-min-step 0 \
  ${BENCH_MTP:+--spec-type draft-mtp --spec-draft-n-max ${BENCH_MTP}} >/dev/null || exit 1
trap 'docker stop $name >/dev/null 2>&1' EXIT TERM INT
for _ in $(seq 120); do curl -sf localhost:$port/health >/dev/null && break; sleep 5; done
curl -sf localhost:$port/health >/dev/null || { echo "server did not come up"; docker logs --tail 30 $name; exit 1; }
echo "server up (mtp=${BENCH_MTP:-off})"
# one fixed generation, so the log says what decode rate this server gives
curl -s -m 600 localhost:$port/completion -H 'content-type: application/json' \
  -d '{"prompt":"Write a Python function that parses ISO 8601 durations, with docstring and tests.\n","n_predict":512,"temperature":0}' \
  | python3 -c "import sys,json; t=json.load(sys.stdin).get('timings',{}); print('probe: decode', round(t.get('predicted_per_second',0),1), 'tok/s;', 'drafted', t.get('draft_n'), 'accepted', t.get('draft_n_accepted'))"
export BENCH_PI_BASE=http://localhost:$port/v1
# Pi compacts inside the window it is told, so it is told a little less than the server holds:
# at 64k a long task filled its window mid-turn, the turn was cut and Pi ended the session.
export BENCH_PI_CONTEXT=$(( ${BENCH_CTX:-131072} - 11072 ))
total=$#; i=0
for spec in "$@"; do
  i=$((i+1)); echo "chunk $i/$total $spec"
  IFS=: read -r task arm statement model <<<"$spec"
  marker="$done_dir/$model.mtp${BENCH_MTP:-0}.$task.$arm.$statement"
  [ -e "$marker" ] && continue
  BENCH_STATEMENT=$statement python3 -m bench.run --task "$task" --arm "$arm" --agent pi \
    --model "$model" --timeout 10800 --out "$out" --cache "$cache" > "$marker.log" 2>&1 && touch "$marker"
done
