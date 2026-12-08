#!/bin/bash
#SBATCH --job-name=replica96-generation
#SBATCH --partition=p02
#SBATCH --gres=gpu:1
#SBATCH --cpus-per-task=4
#SBATCH --time=01:00:00
#SBATCH --output=replica96-generation-%j.slurm.out
# 제출할 때 GPU 노드를 지정하세요: sbatch --nodelist=<GPU 노드> ...
set -euo pipefail

fail() {
    printf 'CHECK_FAIL: %s\n' "$1" >&2
    exit 1
}

[[ -n ${SLURM_SUBMIT_DIR:-} ]] || fail "SLURM_SUBMIT_DIR is missing"
cd "$SLURM_SUBMIT_DIR" 2>/dev/null || fail "cannot enter SLURM_SUBMIT_DIR"
[[ $# == 2 ]] || fail "expected two arguments: SHA256SUMS and output parent"
[[ "$1" = /* ]] || fail "SHA256SUMS path must be absolute"
[[ "$2" = /* && -d "$2" ]] || fail "output parent must be an existing absolute directory"
[[ ${SLURM_JOB_PARTITION:-} == p02 ]] || fail "SLURM_JOB_PARTITION must be p02"
[[ -n ${SLURM_JOB_ID:-} ]] || fail "SLURM_JOB_ID is missing"
out="$(mktemp -d "$2/issue96-generation-${SLURM_JOB_ID}-XXXXXXXX" 2>/dev/null)" \
    || fail "cannot create output directory"
printf 'output=%s\n' "$out"
exec >"$out/job.log" 2>&1
cp -- "$1" "$out/SHA256SUMS" 2>/dev/null || fail "cannot copy SHA256SUMS"
sha256sum --strict -c "$out/SHA256SUMS" || fail "frozen file hash verification failed"
base=cb4f5a22c65b96d2faeb3d27ce1d9bbec8bdab0b
head="$(git rev-parse HEAD 2>/dev/null)" || fail "cannot read Git HEAD"
[[ "$head" == "$base" ]] || fail "Git HEAD does not match the frozen base"
ai_status="$(git status --porcelain --untracked-files=all -- ai 2>/dev/null)" \
    || fail "cannot check the ai/ worktree"
[[ -z "$ai_status" ]] || fail "ai/ worktree has local changes"
printf 'base=%s\n' "$base"

export REPLICA_MODEL_ID=Qwen/Qwen3-8B
export REPLICA_MODEL_REVISION=b968826d9c46dd6066d109eabc6255188de91218
[[ -n ${ISSUE96_MODEL_PATH:-} ]] || fail "ISSUE96_MODEL_PATH is missing"
[[ -n ${ISSUE96_PYTHON:-} ]] || fail "ISSUE96_PYTHON is missing"
export REPLICA_MODEL_PATH="$ISSUE96_MODEL_PATH"
PYTHON="$ISSUE96_PYTHON"
[[ "$PYTHON" = /*/replica-llm-venv/bin/python ]] || fail "ISSUE96_PYTHON must point to replica-llm-venv/bin/python by absolute path"
[[ -x "$PYTHON" ]] || fail "ISSUE96_PYTHON is not executable on this node"
[[ "$REPLICA_MODEL_PATH" = /*/replica-models/Qwen3-8B ]] || fail "ISSUE96_MODEL_PATH must point to replica-models/Qwen3-8B by absolute path"
[[ -d "$REPLICA_MODEL_PATH" ]] || fail "ISSUE96_MODEL_PATH is not a directory on this node"
export HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1
export HF_HUB_DISABLE_PROGRESS_BARS=1 TQDM_DISABLE=1
export PYTHONDONTWRITEBYTECODE=1 TOKENIZERS_PARALLELISM=false
export HF_HOME="$out/hf-cache"
unset PYTHONPATH PYTHONHOME
"$PYTHON" -B -u experiments/warmup_timing/verify_gpu.py --generation >"$out/preflight.json" 2>/dev/null
exec "$PYTHON" -B -u experiments/warmup_timing/generation_latency.py --output-dir "$out/results"
