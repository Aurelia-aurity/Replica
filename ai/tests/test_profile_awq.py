"""Exercise AWQ preparation and output normalization without model weights."""
import json

import pytest

from profile_adapter import ProfileConfig, ProfileInference
from profile_contract import ProfileError, parse_request, profile_body
from profile_model import MODEL, OUTPUT
from profile_v2 import render_messages
from test_profile_contract import analyze, merge, profile
from test_profile_inference import Runtime


@pytest.mark.parametrize(("payload", "stage"), [(analyze, "analyze"), (merge, "merge")])
def test_awq_budget_and_generation_use_v2_and_normalize_output(payload, stage):
    runtime = Runtime()
    model = ProfileInference(runtime, ProfileConfig(MODEL, OUTPUT, awq_s3c=True))
    request = parse_request(payload(), stage)
    candidate = profile()
    candidate["speech_style"]["conversation_habits"] = candidate.pop("conversation_habits")
    candidate["speech_style"]["tone"] = ["차분함", "분명함", "차분함"]
    runtime.tokenizer.answer = f"```json\n{json.dumps(candidate)}\n```"
    prepared = model.prepare(request)
    actual = model.generate(request, prepared)
    expected = profile()
    expected["speech_style"]["tone"] = ["차분함", "분명함"]
    assert profile_body(actual.profile_content) == expected
    assert actual.model_name == MODEL
    assert runtime.tokenizer.calls[0][0] == render_messages(request)
    assert model.count_prompt_tokens(request) == len(prepared.token_ids)


def test_conflicting_relocation_does_not_overwrite_canonical_value():
    runtime = Runtime()
    model = ProfileInference(runtime, ProfileConfig(MODEL, OUTPUT, awq_s3c=True))
    request = parse_request(analyze(), "analyze")
    candidate = profile()
    candidate["speech_style"]["limitations"] = ["다른 값"]
    runtime.tokenizer.answer = json.dumps(candidate)
    with pytest.raises(ProfileError):
        model.generate(request, model.prepare(request))
