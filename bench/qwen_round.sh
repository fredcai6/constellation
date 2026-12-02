#!/bin/bash
# One ws job for a round of local-model bench runs: start a dedicated llama.cpp
# server for Qwen on the card with a context large enough for Claude Code
# (the shared interactive server gives one request at most 64k), run the
# queued runs two at a time against it, stop the server. Each finished run
# leaves a marker, so a requeued job resumes where it stopped.
#   ws submit --vram 30G ... -- bench/qwen_round.sh <runs-out> <cache> <spec>...
# where each spec is "task:arm:statement".
set -u
out=$1; cache=$2; shift 2
port=18100; name=bench-qwen-$$
done_dir=$out/.qwen-round-done; mkdir -p "$done_dir"
docker run -d --rm --name $name --label "${WS_JOB_LABEL:-bench}" \
  --cpuset-cpus "${WS_JOB_CPUS:-0-3}" --memory 6g \
  --device /dev/kfd --device /dev/dri --group-add 44 --group-add 992 \
  -v /mnt/data/models:/models:ro -p 127.0.0.1:$port:8005 docker-llm:latest \
  --host 0.0.0.0 --port 8005 --model /models/gguf/Qwen3.8-27B-Q4_K_M.gguf --device ROCm0 \
  --alias local --ctx-size 262144 --n-gpu-layers 999 --flash-attn on --parallel 2 \
  --jinja --kv-unified --cache-type-k q8_0 --cache-type-v q8_0 --no-mmap >/dev/null
trap 'docker stop $name >/dev/null 2>&1' EXIT TERM INT
until curl -sf localhost:$port/health >/dev/null; do sleep 5; done
echo "server up"
export BENCH_LOCAL_UPSTREAM=http://localhost:$port BENCH_LOCAL_CONTEXT=120000
total=$#; i=0
run_one() {
  IFS=: read -r task arm statement <<<"$1"
  marker="$done_dir/$task.$arm.$statement"
  [ -e "$marker" ] && return
  BENCH_STATEMENT=$statement python3 -m bench.run --task "$task" --arm "$arm" --agent local \
    --timeout 10800 --out "$out" --cache "$cache" > "$done_dir/$task.$arm.$statement.log" 2>&1 \
    && touch "$marker"
}
for spec in "$@"; do
  run_one "$spec" &
  i=$((i+1)); echo "chunk $i/$total"
  while [ "$(jobs -rp | wc -l)" -ge 2 ]; do sleep 10; done
done
wait
