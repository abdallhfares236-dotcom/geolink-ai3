"""Process entrypoint for a deployment-provided GeoLink background application factory.

Set GEOLINK_BACKGROUND_FACTORY to a trusted Python import path in module:callable
form. The imported factory must return BackgroundApplication. Never derive this
setting from a goal, task payload, model response, or user-controlled runtime input.
"""
from __future__ import annotations

import importlib
import os
import signal
import threading
from typing import Any, Callable

from background_application import BackgroundApplication


def load_factory(specification: str) -> Callable[[], BackgroundApplication]:
    if not isinstance(specification, str) or specification.count(":") != 1:
        raise ValueError("GEOLINK_BACKGROUND_FACTORY must use module:callable form")
    module_name, attribute = (part.strip() for part in specification.split(":", 1))
    if (
        not module_name
        or not attribute
        or any(not part.isidentifier() for part in module_name.split("."))
        or not attribute.isidentifier()
    ):
        raise ValueError("background factory import path is invalid")
    module = importlib.import_module(module_name)
    factory: Any = getattr(module, attribute, None)
    if not callable(factory):
        raise TypeError("configured background factory is not callable")
    return factory


def main() -> int:
    # Install handlers before importing or constructing the application. A host
    # shutdown during slow adapter/database initialization must not kill the
    # process before it can release resources cleanly.
    stop_requested = threading.Event()

    def request_shutdown(_signum: int, _frame: Any) -> None:
        stop_requested.set()

    signal.signal(signal.SIGTERM, request_shutdown)
    signal.signal(signal.SIGINT, request_shutdown)

    specification = os.getenv("GEOLINK_BACKGROUND_FACTORY", "").strip()
    if not specification:
        raise RuntimeError("GEOLINK_BACKGROUND_FACTORY is required")
    factory = load_factory(specification)
    app = factory()
    if not isinstance(app, BackgroundApplication):
        raise TypeError("background factory must return BackgroundApplication")

    if stop_requested.is_set():
        close = getattr(app.worker_service, "close", None)
        if callable(close):
            close()
        print("GeoLink background application stopped during startup")
        return 0

    failures: list[BaseException] = []
    result: dict[str, Any] = {}

    def run() -> None:
        try:
            result.update(app.run_forever())
        except BaseException as exc:
            failures.append(exc)

    thread = threading.Thread(target=run, name="geolink-background-application", daemon=False)
    thread.start()
    while thread.is_alive():
        if stop_requested.is_set():
            status = app.health_snapshot().get("status")
            if status == "running":
                app.request_stop()
        thread.join(timeout=0.2)

    if failures:
        raise RuntimeError(
            "GeoLink background application exited with "
            + type(failures[0]).__name__
        ) from None
    status = result.get("status", "unknown")
    print(f"GeoLink background application stopped: status={status}")
    return 0 if status == "stopped" else 1


if __name__ == "__main__":
    raise SystemExit(main())
