"""OpenRouter health probe tests: authenticated GET only, no inference."""
import json
from provider_health_service import ProviderHealthService

class Response:
    status = 200
    def read(self, size=-1):
        return json.dumps({"data": [{"id": "example/model:free"}]}).encode()
    def __enter__(self): return self
    def __exit__(self, *args): return False

def test_openrouter_health_probe_uses_bearer_get_and_does_not_infer():
    service = ProviderHealthService(environ={"OPENROUTER_API_KEY": "secret-test"}, timeout_seconds=1)
    seen = []
    def fake_open(request, timeout):
        seen.append(request)
        return Response()
    service._opener.open = fake_open
    state = service.probe("openrouter")
    assert state.state == "reachable"
    assert seen[0].get_method() == "GET"
    assert seen[0].full_url == "https://openrouter.ai/api/v1/models"
    assert seen[0].get_header("Authorization") == "Bearer secret-test"
    assert seen[0].data is None
