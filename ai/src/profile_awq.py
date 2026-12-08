"""The #113 offline AWQ decoder adapted to the existing profile HTTP service."""
from importlib.metadata import version
from os import environ
from pathlib import Path

import baseline
from inference import ContextLimitExceeded, Generated, Prepared, Request
from profile_model import CONTEXT, OUTPUT


class AwqProfileEngine:
    """Accept pretokenized, non-thinking profile prompts only."""

    context_limit = CONTEXT

    def __init__(self, snapshot: Path) -> None:
        baseline.check_environment()
        if any(environ.get(key) != "1" for key in (
            "HF_HUB_OFFLINE", "TRANSFORMERS_OFFLINE", "VLLM_NO_USAGE_STATS",
        )):
            raise RuntimeError("AWQ offline mode required")
        for name, expected in (("vllm", "0.10.1.1+cu118"), ("torch", "2.7.1+cu118"),
                               ("transformers", "4.57.1")):
            if version(name) != expected:
                raise RuntimeError(f"AWQ runtime pin mismatch: {name}")
        from torch import cuda
        from vllm import LLM, SamplingParams

        if not cuda.is_available() or cuda.get_device_capability(0) != (8, 6):
            raise RuntimeError("AWQ requires SM86 CUDA")
        path = str(snapshot.resolve(strict=True))
        self._engine = LLM(
            model=path, tokenizer=path, quantization="awq_marlin", dtype="float16",
            max_model_len=CONTEXT, max_num_seqs=1, tensor_parallel_size=1,
            cpu_offload_gb=0, swap_space=0, trust_remote_code=False,
            load_format="safetensors", model_impl="vllm", generation_config="auto",
            gpu_memory_utilization=0.9, enforce_eager=True,
            enable_prefix_caching=False, speculative_config=None,
        )
        self._sampling = SamplingParams(
            n=1, temperature=0.0, top_p=1.0, max_tokens=OUTPUT, ignore_eos=False,
            skip_special_tokens=True, spaces_between_special_tokens=False,
        )
        self.tokenizer = self._engine.get_tokenizer()

    def generate(self, request: Request, prepared: Prepared) -> Generated:
        """Send the exact IDs once and preserve native finish semantics."""
        if request.max_new_tokens != OUTPUT or request.output_prefix_ids:
            raise RuntimeError("Invalid AWQ generation options")
        if len(prepared.token_ids) + OUTPUT > CONTEXT:
            raise ContextLimitExceeded
        results = self._engine.generate(
            {"prompt_token_ids": list(prepared.token_ids)}, self._sampling, use_tqdm=False)
        if len(results) != 1 or len(results[0].outputs) != 1:
            raise RuntimeError("Invalid AWQ result count")
        output = results[0].outputs[0]
        count = len(output.token_ids)
        if output.finish_reason not in ("stop", "length") or count > OUTPUT:
            raise RuntimeError("Invalid AWQ completion")
        return Generated(output.text, output.finish_reason, count)
