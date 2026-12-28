import unittest
from scripts.evaluate_ollama_runtime import MODEL, PROMPT

class OllamaRuntimeEvaluationTests(unittest.TestCase):
    def test_candidate_and_prompt_are_pinned(self):
        self.assertEqual(MODEL, "smollm2:135m-instruct-q4_K_M")
        self.assertIn("local language model server", PROMPT)

if __name__ == "__main__":
    unittest.main()
