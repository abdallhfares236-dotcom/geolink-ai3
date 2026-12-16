from model_gateway import ModelGateway


def test_extracts_openai_usage():
    assert ModelGateway._extract_usage("openai", {
        "usage": {"prompt_tokens": 11, "completion_tokens": 7, "total_tokens": 18}
    }) == {"input_tokens": 11, "output_tokens": 7, "total_tokens": 18}


def test_extracts_gemini_usage_and_computes_total():
    assert ModelGateway._extract_usage("gemini", {
        "usageMetadata": {"promptTokenCount": 9, "candidatesTokenCount": 4}
    }) == {"input_tokens": 9, "output_tokens": 4, "total_tokens": 13}


def test_missing_usage_is_not_guessed():
    assert ModelGateway._extract_usage("deepseek", {"choices": []}) == {}


def test_invalid_usage_counters_are_ignored():
    assert ModelGateway._extract_usage("groq", {
        "usage": {"prompt_tokens": True, "completion_tokens": -1, "total_tokens": "5"}
    }) == {}
