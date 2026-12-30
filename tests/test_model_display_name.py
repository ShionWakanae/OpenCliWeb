import os
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

os.environ.setdefault("STORAGE_SECRET", "test-secret")
os.environ.setdefault("LLM_API_BASE", "http://127.0.0.1:8080/v1")
os.environ.setdefault("LLM_API_KEY", "test-key")
os.environ.setdefault("LLM_MODEL", "test-model")

from opencli.IntelligentAgent import model_display_name


class ModelDisplayNameTests(unittest.TestCase):
    def test_strips_directory_and_gguf_suffix(self):
        self.assertEqual(
            model_display_name("/models/Qwen4-35B-A3B-UD-Q4_K_XL.gguf", "fallback"),
            "Qwen4-35B-A3B-UD-Q4_K_XL",
        )

    def test_handles_windows_separator(self):
        self.assertEqual(
            model_display_name(r"C:\models\Qwen4.gguf", "fallback"),
            "Qwen4",
        )

    def test_missing_chunk_model_falls_back_to_request_model(self):
        self.assertEqual(
            model_display_name(None, "Qwen4-35B-A3B.gguf"),
            "Qwen4-35B-A3B",
        )

    def test_empty_or_blank_chunk_model_falls_back(self):
        self.assertEqual(model_display_name("", "fallback-model"), "fallback-model")
        self.assertEqual(model_display_name("   ", "fallback-model"), "fallback-model")

    def test_both_missing_returns_empty_string(self):
        self.assertEqual(model_display_name(None, None), "")
        self.assertEqual(model_display_name(None, ""), "")


if __name__ == "__main__":
    unittest.main()
