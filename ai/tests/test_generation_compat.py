"""Offline real-generation checks with tiny CPU Qwen3 and a local tokenizer."""
from __future__ import annotations

import json
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

import baseline
import persona_contract
from inference import Inference, Request
from inference_service import Service
from persona_adapter import PersonaInference, PersonaPostprocessError
from profile_adapter import ProfileConfig
from server_test_support import call, serving
from startup_warmup import persona_fixture
from test_profile_contract import analyze, merge, profile


@pytest.fixture
def runtime(monkeypatch: pytest.MonkeyPatch):
    """Keep actual generation and tokenization; replace only GPU placement."""
    hint = os.environ.get("COMPAT_TOKENIZER")
    if not hint:
        pytest.skip("set COMPAT_TOKENIZER to the offline Qwen3 tokenizer fixture")
    directory = Path(hint)
    torch = pytest.importorskip("torch")
    import builtins
    import transformers

    with patch.object(torch.distributed.rpc, "is_available", return_value=False):
        from transformers import AutoTokenizer, GenerationConfig, Qwen3Config, Qwen3ForCausalLM

    torch.manual_seed(71153)
    config = json.loads((directory / "config.json").read_text(encoding="utf-8"))
    config.update(hidden_size=16, intermediate_size=32, num_attention_heads=2,
                  num_key_value_heads=1, head_dim=8, num_hidden_layers=1,
                  attn_implementation="eager")
    with torch.random.fork_rng(devices=[]):
        torch.manual_seed(71153)
        model = Qwen3ForCausalLM(Qwen3Config(**config)).eval()
    checkpoint = GenerationConfig.from_pretrained(directory, local_files_only=True)
    adversarial = os.environ.get("COMPAT_CHECKPOINT") == "adversarial"
    if adversarial:
        for key, value in {
            "max_new_tokens": 7, "min_new_tokens": 6, "min_length": 8,
            "do_sample": True, "repetition_penalty": 1.4, "length_penalty": 1.6,
            "no_repeat_ngram_size": 3, "encoder_repetition_penalty": 1.2,
            "use_cache": False, "stop_strings": ["synthetic"], "suppress_tokens": [25],
            "return_dict_in_generate": True, "eos_token_id": [151645, 151644],
            "bos_token_id": 151644, "pad_token_id": 25,
        }.items():
            setattr(checkpoint, key, value)
    model.generation_config = checkpoint
    tokenizer = AutoTokenizer.from_pretrained(
        directory, local_files_only=True, trust_remote_code=False)
    settings = baseline.read_settings(baseline.DEFAULT_CONFIG, "synthetic", str(directory))
    cpu = SimpleNamespace(
        tensor=lambda ids, *, device: torch.tensor(ids, device="cpu"),
        ones_like=torch.ones_like, inference_mode=torch.inference_mode, bfloat16=torch.float32,
        cuda=SimpleNamespace(synchronize=lambda _: None, is_available=lambda: True,
                             is_bf16_supported=lambda **_: True, set_device=lambda _: None))
    assert next(model.parameters()).device.type == "cpu"
    placement = tuple(SimpleNamespace(
        device=SimpleNamespace(type="cuda", index=0), dtype=torch.float32,
        is_floating_point=t.is_floating_point) for t in model.parameters())
    real_import = builtins.__import__

    def import_for_loader(name, *args, **kwargs):
        return cpu if name == "torch" else real_import(name, *args, **kwargs)

    with monkeypatch.context() as loader:
        loader.setattr(baseline, "check_environment", lambda: None)
        loader.setattr(transformers.AutoModelForCausalLM, "from_pretrained", lambda *_, **__: model)
        loader.setattr(AutoTokenizer, "from_pretrained", lambda *_, **__: tokenizer)
        loader.setattr(model, "parameters", lambda: iter(placement))
        loader.setattr(model, "buffers", lambda: iter(()))
        loader.setattr(builtins, "__import__", import_for_loader)
        engine = Inference(settings)
    return engine, model, torch, adversarial


@pytest.mark.parametrize(("evidence", "input_tokens"), [(0, 667), (3, 1149), (10, 2272)])
def test_real_generation_uses_request_policy(runtime, monkeypatch,
                                             evidence: int, input_tokens: int) -> None:
    engine, model, _, adversarial = runtime
    adapter = PersonaInference(engine, "Qwen/Qwen3-8B")
    request = persona_contract.parse_request(persona_fixture(evidence))
    prepared = adapter.prepare(request)
    assert len(prepared.token_ids) == input_tokens
    forwards = []
    model.register_forward_pre_hook(lambda *_: forwards.append(None))
    resolved = []
    real_prepare = model._prepare_generation_config

    def observe(*args, **kwargs):
        result = real_prepare(*args, **kwargs)
        resolved.append(result[0])
        return result

    monkeypatch.setattr(model, "_prepare_generation_config", observe)
    try:
        reply = adapter.generate(request, prepared)
    except PersonaPostprocessError as error:
        assert error.exception_type == "JSONDecodeError"  # Random weights, not a quality test.
    else:
        persona_contract.success_body(request, prepared, reply)
    fields = ("max_new_tokens", "min_new_tokens", "max_length", "min_length", "do_sample",
              "repetition_penalty", "encoder_repetition_penalty", "length_penalty",
              "no_repeat_ngram_size", "temperature", "top_k", "top_p",
              "eos_token_id", "pad_token_id", "bos_token_id", "use_cache",
              "cache_implementation", "stop_strings", "suppress_tokens", "return_dict_in_generate")
    checkpoint_token = 151644 if adversarial else 151643
    assert tuple(getattr(resolved[0], field) for field in fields) == (
        160, None, input_tokens + 160, 0, False, 1.0, 1.0, 1.0, 0, 1.0, 50, 1.0,
        [151645, checkpoint_token], 151645, checkpoint_token, True, None, None, None, False)
    assert len(forwards) == 160


def test_controlled_json_makes_persona_warmup_ready(runtime, monkeypatch) -> None:
    engine, model, _, _ = runtime
    completed = []
    forwards = []
    model.register_forward_pre_hook(lambda *_: forwards.append(None))
    real_generate = model.generate

    def controlled(**kwargs):
        prefix = kwargs["logits_processor"][0]
        length = prefix.input_length
        citations = "[]" if length == 667 else "[1]"
        suffix = f'"A synthetic reply.","evidence_used":{citations}}}'
        tokenizer = engine.tokenizer
        tail = (*tokenizer.encode(suffix, add_special_tokens=False), tokenizer.eos_token_id)
        start = length + len(prefix.token_ids)

        def force_tail(input_ids, scores):
            index = input_ids.shape[-1] - start
            if 0 <= index < len(tail):
                scores.fill_(float("-inf"))
                scores[:, tail[index]] = 0
            return scores

        kwargs["logits_processor"].append(force_tail)
        output = real_generate(**kwargs)
        completed.append(length)
        return output

    monkeypatch.setattr(model, "generate", controlled)
    service = Service()
    service.start_loading(lambda: engine, persona_model_name="Qwen/Qwen3-8B")
    service.loader.join(10)
    assert not service.loader.is_alive()
    assert forwards and service.ready.is_set(), (len(forwards), service.ready.is_set())
    assert completed == [667, 1149, 2272]


@pytest.mark.parametrize(("task", "payload"), [("analyze", analyze()), ("merge", merge())])
def test_profile_first_request_after_warmup_runs_real_generation(
    runtime, monkeypatch, task: str, payload: dict,
) -> None:
    engine, model, _, _ = runtime
    forwards = []
    model.register_forward_pre_hook(lambda *_: forwards.append(None))
    real_generate = model.generate
    tokenizer = engine.tokenizer
    response = profile()
    tail = (*tokenizer.encode(json.dumps(response, ensure_ascii=False), add_special_tokens=False),
            tokenizer.eos_token_id)

    def controlled(**kwargs):
        start = kwargs["input_ids"].shape[-1]

        def force_json(input_ids, scores):
            index = input_ids.shape[-1] - start
            if 0 <= index < len(tail):
                scores.fill_(float("-inf"))
                scores[:, tail[index]] = 0
            return scores

        return real_generate(**kwargs, logits_processor=[force_json])

    monkeypatch.setattr(model, "generate", controlled)
    service = Service(profile_config=ProfileConfig("Qwen/Qwen3-8B", 256))
    service.start_loading(lambda: engine)
    service.loader.join(10)
    assert not service.loader.is_alive()
    with serving(service) as port:
        assert call(port, method="GET", path="/readyz") == (200, {"ready": True})
        startup_forwards = len(forwards)
        status, body = call(port, payload, path=f"/v1/persona-profiles/{task}")
    assert status == 200 and len(forwards) > startup_forwards, (
        status, len(forwards) - startup_forwards)
    assert body["profile_content"] == response


def test_baseline_cli_generates_with_the_same_policy(runtime, monkeypatch) -> None:
    from transformers import BatchEncoding

    engine, model, _, _ = runtime
    settings = baseline.read_settings(
        baseline.DEFAULT_CONFIG, "synthetic", os.environ["COMPAT_TOKENIZER"], max_new_tokens=2)
    monkeypatch.setattr(
        baseline, "load_runtime",
        lambda _: (engine.torch, engine.generation_config, engine.tokenizer, model))
    real_to = BatchEncoding.to
    monkeypatch.setattr(BatchEncoding, "to", lambda batch, _: real_to(batch, "cpu"))
    forwards = []
    model.register_forward_pre_hook(lambda *_: forwards.append(None))

    assert isinstance(baseline.infer(settings), str)
    assert len(forwards) == 2


def test_baseline_http_prepare_returns_integer_ids_with_real_tokenizer(runtime) -> None:
    engine, _, _, _ = runtime
    prepared = engine.prepare(Request("00000000-0000-4000-8000-000000000004", "synthetic", (), 2))
    assert prepared.token_ids
    assert all(type(token) is int for token in prepared.token_ids)
