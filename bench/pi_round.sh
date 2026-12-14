#!/bin/bash
# One ws job for a round of local-model runs on Qwen served by a llama.cpp server
# of the job's own, with multi-token prediction on: the GGUF carries its MTP
# head, and drafting pays only with one request at a time, so the server runs
# one slot. For Qwen the job holds ~24 GB of the card through the queue (more
# than fits beside the interactive pair, so the broker lends the card); a small
# model (BENCH_MODEL_FILE, BENCH_IMAGE) can run beside the pair.
#
# Each run gets a fresh server: a run cut off at its time limit left the server
# generating for a client that was gone, and every request of the next two runs
# timed out (2026-12-03).
#   ws submit --vram 24G ... -- bench/pi_round.sh <runs-out> <cache> <spec>...
# where each spec is "task:arm:statement:model-label[:agent]", agent pi (default)
# or codex (through bench/local_proxy.py). See pi_wrapper for the labels.
set -u
out=$1; cache=$2; shift 2
# a port of its own, so two rounds on the card at once do not collide
port=$(( 18110 + $$ % 800 )); name=bench-pi-qwen-$$
done_dir=$out/.pi-round-done; mkdir -p "$done_dir"
ctx=${BENCH_CTX:-131072}
model_file=${BENCH_MODEL_FILE:-Qwen3.8-27B-Q4_K_M.gguf}

# BENCH_NGL=auto: a model bigger than the card (Qwen4 35B-A3B at Q4_K_M is 37 GB)
# keeps some experts in system RAM. llama.cpp's --fit sizes that itself when the
# layer count is not given; an image without --fit gets --n-cpu-moe instead.
gpu_args="--n-gpu-layers 999"
if [ "${BENCH_NGL:-}" = auto ]; then
  if docker run --rm ${BENCH_IMAGE:-docker-llm:latest} --help 2>&1 | grep -q -- '--fit '; then
    gpu_args="--fit on --fit-target ${BENCH_FIT_TARGET:-1536}"
  else
    gpu_args="--n-gpu-layers 999 --n-cpu-moe ${BENCH_CPU_MOE:-20}"
  fi
  echo "gpu placement: $gpu_args"
fi

start_server() {
  docker run -d --rm --name $name --label "${WS_JOB_LABEL:-bench}" \
    --cpuset-cpus "${WS_JOB_CPUS:-0-3}" --memory "${WS_JOB_MEM_MIB:-8192}m" \
    --device /dev/kfd --device /dev/dri --group-add 44 --group-add 992 \
    -v /mnt/data/models:/models:ro -p 127.0.0.1:$port:8005 ${BENCH_IMAGE:-docker-llm:latest} \
    --host 0.0.0.0 --port 8005 --model /models/gguf/$model_file --device ROCm0 \
    --alias local --ctx-size $ctx $gpu_args --flash-attn on --parallel 1 --jinja \
    --cache-type-k q8_0 --cache-type-v q8_0 ${BENCH_SERVER_EXTRA:-} \
    ${BENCH_MTP:+--spec-type draft-mtp --spec-draft-n-max ${BENCH_MTP}} >/dev/null || return 1
  for _ in $(seq 120); do curl -sf localhost:$port/health >/dev/null && return 0; sleep 5; done
  docker logs --tail 30 $name; return 1
}
stop_server() {
  # the server's own log is kept beside the run records before the container goes
  [ -n "${1:-}" ] && docker logs $name > "$1" 2>&1
  # removal, not only stop: --rm removes in the background, and the next run's
  # server takes the same name a moment later
  docker rm -f $name >/dev/null 2>&1
  while docker inspect $name >/dev/null 2>&1; do sleep 1; done
}
trap 'stop_server' EXIT TERM INT

# Pi compacts inside the window it is told, so it is told a little less than the server holds.
export BENCH_PI_CONTEXT=$(( ctx - 11072 ))
total=$#; i=0
for spec in "$@"; do
  i=$((i+1)); echo "chunk $i/$total $spec"
  IFS=: read -r task arm statement model agent <<<"$spec"
  agent=${agent:-pi}
  # the run's controls are part of what makes it a different run
  tag=$(env | grep -E '^BENCH_(STEER_[A-Z]+|CODE_MAP|PI_MAX_TOKENS|REPEAT|MODEL_FILE|IMAGE|NGL|LEARN_GUARD|LEARN_SHARE|INTERVIEW_MOST)=' | grep -v STEER_WINDOW | sort | tr '\n=' '._' | tr -d ' ')
  marker="$done_dir/$model.$agent.mtp${BENCH_MTP:-0}.$task.$arm.$statement${tag:+.$tag}"
  [ -e "$marker" ] && continue
  # a server that does not come up is removed and started once more after a
  # pause: right after the last run's server, the card can still be freeing
  if ! start_server; then
    stop_server; sleep 60
    start_server || { echo "server did not come up for $spec"; stop_server; continue; }
  fi
  if [ "$agent" = codex ]; then
    BENCH_LOCAL_UPSTREAM=http://localhost:$port BENCH_STATEMENT=$statement python3 -m bench.run \
      --task "$task" --arm "$arm" --agent codex --local --model "$model" --timeout 10800 \
      --out "$out" --cache "$cache" > "$marker.log" 2>&1 && touch "$marker"
  else
    BENCH_PI_BASE=http://localhost:$port/v1 BENCH_STATEMENT=$statement python3 -m bench.run \
      --task "$task" --arm "$arm" --agent pi --model "$model" --timeout 10800 \
      --out "$out" --cache "$cache" > "$marker.log" 2>&1 && touch "$marker"
  fi
  stop_server "$marker.server.log"
done
