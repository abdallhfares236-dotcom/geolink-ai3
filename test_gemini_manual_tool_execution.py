from model_gateway import GeminiGateway


def test_gemini_gateway_disables_sdk_automatic_function_execution():
    gateway = GeminiGateway.__new__(GeminiGateway)

    def model_visible_tool(value: str):
        raise AssertionError("tool schema construction must not execute the callable")

    config = gateway.build_config(tools=[model_visible_tool])

    assert config.automatic_function_calling is not None
    assert config.automatic_function_calling.disable is True
    assert config.tools
