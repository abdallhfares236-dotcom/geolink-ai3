import unittest
from unittest.mock import patch

from scripts import evaluate_ollama_runtime as evaluator


class OllamaRuntimeEvaluationTests(unittest.TestCase):
    def test_candidate_and_prompt_are_pinned(self):
        self.assertEqual(evaluator.MODEL, "smollm2:135m-instruct-q4_K_M")
        self.assertIn("local language model server", evaluator.PROMPT)

    def test_fresh_runtime_pulls_model_before_listing_or_inference(self):
        calls = []

        def ready(_base):
            calls.append("ready")
            return "0.40.26"

        def pull(_base):
            calls.append("pull")
            return {"status": "success"}

        def record(_base):
            calls.append("tags")
            return {"name": evaluator.MODEL, "digest": "sha256:test", "size": 123}

        def infer(_base):
            calls.append("inference")
            return {"completed": True, "response_sha256": "abc"}

        with (
            patch.object(evaluator, "wait_ready", side_effect=ready),
            patch.object(evaluator, "pull_model", side_effect=pull),
            patch.object(evaluator, "model_record", side_effect=record),
            patch.object(evaluator, "inference", side_effect=infer),
        ):
            report = evaluator.run("http://localhost:11434")

        self.assertEqual(calls, ["ready", "pull", "tags", "inference", "inference"])
        self.assertEqual(report["model_pull_status"], "success")
        self.assertFalse(report["activation_permitted"])

    def test_restart_verification_does_not_pull_again(self):
        calls = []
        with (
            patch.object(evaluator, "wait_ready", return_value="0.40.26"),
            patch.object(evaluator, "pull_model", side_effect=AssertionError("must not pull on restart")),
            patch.object(evaluator, "model_record", return_value={"name": evaluator.MODEL}),
            patch.object(evaluator, "inference", side_effect=lambda _base: calls.append("inference") or {"completed": True}),
        ):
            report = evaluator.run("http://localhost:11434", verify_only=True)

        self.assertEqual(calls, ["inference"])
        self.assertEqual(report["model_pull_status"], "verified_existing")


if __name__ == "__main__":
    unittest.main()
