"""Regression for baseline warmup with tokenizers returning a mapping by default."""
from unittest.mock import patch

from server_test_support import Engine
from startup_warmup import warmup


def test_baseline_warmup_passes_token_ids_not_encoding_keys_to_generation() -> None:
    engine = Engine()
    token_ids = [151644, 872, 151645]
    original_generate = engine.generate

    def tokenize(messages, *, return_dict=True, **kwargs):
        if return_dict:
            return {"input_ids": token_ids, "attention_mask": [1, 1, 1]}
        return token_ids

    def generate(request, prepared):
        assert prepared.token_ids == tuple(token_ids)
        return original_generate(request, prepared)

    with (patch.object(engine.tokenizer, "apply_chat_template", side_effect=tokenize),
          patch.object(engine, "generate", side_effect=generate)):
        warmup(engine, None)
    assert engine.calls == 3
