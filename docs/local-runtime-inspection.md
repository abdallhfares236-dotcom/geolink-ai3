# Local Runtime Inspection

`LocalRuntimeManager` provides a read-only snapshot of the host resources that
may be available to GeoLink:

- Logical CPU count.
- Physical and currently available RAM where the operating system exposes it.
- Total and free disk space at the nearest existing directory for the configured data path.
- Optional Ollama availability and the names of installed local models.

## Example

```python
from local_runtime_manager import LocalRuntimeManager
from ollama_gateway import OllamaGateway

report = LocalRuntimeManager(
    data_path="data",
    ollama_gateway=OllamaGateway(),
).inspect()
```

Without an Ollama gateway, its status is `checked: false`. With one, the
inspection reads only `GET /api/tags` from the gateway's validated loopback
endpoint. It does not install Ollama, download weights, start services, or
connect to a remote host.

Unavailable metrics are `null`, not guessed. This is an observational report,
not a hardware benchmark or a guarantee that a model will fit in memory.
Resource values can change immediately after inspection. On platforms without
portable RAM counters, the RAM fields remain null.
