import logging
import traceback
import time
from typing import Dict, Any, Callable

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("SelfHealingCore")

class SelfHealingCore:
    def __init__(self, max_retries: int = 3, backoff_factor: float = 1.5):
        self.max_retries = max_retries
        self.backoff_factor = backoff_factor
        logger.info("Initializing GeoLink AI SelfHealingCore...")

    def execute_with_healing(self, task_name: str, func: Callable, *args, **kwargs) -> Dict[str, Any]:
        attempt = 0
        delay = 1.0

        while attempt < self.max_retries:
            try:
                logger.info(f"Executing task '{task_name}' (Attempt {attempt + 1}/{self.max_retries})")
                result = func(*args, **kwargs)
                return {
                    "status": "success",
                    "task": task_name,
                    "attempt": attempt + 1,
                    "result": result
                }
            except Exception as e:
                attempt += 1
                error_msg = str(e)
                stack_trace = traceback.format_exc()
                logger.warning(f"Task '{task_name}' failed on attempt {attempt}: {error_msg}")
                
                if attempt >= self.max_retries:
                    logger.error(f"Task '{task_name}' exceeded maximum retries ({self.max_retries}). Triggering critical fallback protocol.")
                    return {
                        "status": "failed",
                        "task": task_name,
                        "error": error_msg,
                        "traceback": stack_trace,
                        "attempts": attempt,
                        "fallback_used": True
                    }
                
                time.sleep(delay)
                delay *= self.backoff_factor

        return {
            "status": "failed",
            "task": task_name,
            "error": "Unknown execution flow termination",
            "attempts": attempt,
            "fallback_used": True
        }

    def health_check(self) -> Dict[str, Any]:
        return {
            "status": "healthy",
            "service": "GeoLink AI SelfHealingCore",
            "timestamp": time.time()
        }

if __name__ == "__main__":
    core = SelfHealingCore()
    print(core.health_check())