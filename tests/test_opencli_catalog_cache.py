import os
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

os.environ.setdefault("STORAGE_SECRET", "test-secret")
os.environ.setdefault("LLM_API_BASE", "http://127.0.0.1:8080/v1")
os.environ.setdefault("LLM_API_KEY", "test-key")
os.environ.setdefault("LLM_MODEL", "test-model")

from opencli.OpenCLITool import OpenCLITool


class CatalogCacheTests(unittest.TestCase):
    def setUp(self):
        self._saved_catalog = OpenCLITool._catalog
        OpenCLITool._catalog = None

    def tearDown(self):
        OpenCLITool._catalog = self._saved_catalog

    @mock.patch.object(
        OpenCLITool,
        "_load_sites_metadata",
        return_value={"bilibili": {"desc": "B站"}, "douyin": {"desc": "抖音"}},
    )
    @mock.patch.object(
        OpenCLITool, "_sites_list", return_value=["bilibili", "douyin", "github"]
    )
    def test_catalog_is_built_once_and_shared_between_instances(
        self, sites_list, load_metadata
    ):
        first = OpenCLITool()
        second = OpenCLITool()

        self.assertEqual(sites_list.call_count, 1)
        self.assertEqual(load_metadata.call_count, 1)
        self.assertEqual(first._sites, ["bilibili", "douyin", "github"])
        self.assertEqual(first.prompt, second.prompt)
        self.assertIn("- bilibili (B站)", first.prompt)
        self.assertIn("- douyin (抖音)", first.prompt)
        self.assertIn("- github\n", first.prompt)

    @mock.patch.object(OpenCLITool, "_load_sites_metadata", return_value={})
    @mock.patch.object(
        OpenCLITool, "_sites_list", side_effect=[ValueError("boom"), ["bilibili"]]
    )
    def test_failed_catalog_build_is_not_cached(self, sites_list, load_metadata):
        with self.assertRaises(ValueError):
            OpenCLITool()

        tool = OpenCLITool()
        self.assertEqual(sites_list.call_count, 2)
        self.assertEqual(tool._sites, ["bilibili"])
        self.assertEqual(tool.prompt, "- bilibili\n")


if __name__ == "__main__":
    unittest.main()
