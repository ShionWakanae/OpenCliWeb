import os
import sys
import unittest
from collections import defaultdict
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

os.environ.setdefault("STORAGE_SECRET", "test-secret")
os.environ.setdefault("LLM_API_BASE", "http://127.0.0.1:8080/v1")
os.environ.setdefault("LLM_API_KEY", "test-key")
os.environ.setdefault("LLM_MODEL", "test-model")

from opencli.OpenCLITool import CommandResult, OpenCLITool, _first_token


def make_tool(sites=("bilibili", "12306")):
    """绕过 opencli 子进程，只构造注册了 cmd_exec 的轻量实例。"""
    tool = OpenCLITool.__new__(OpenCLITool)
    tool._sites = list(sites)
    tool._functions = {}
    tool._schemas = {}
    tool.tools_success = defaultdict(int)
    tool.verbose = False
    tool._register_all_tools()
    return tool


class FirstTokenTests(unittest.TestCase):
    def test_plain_command(self):
        self.assertEqual(_first_token("bilibili hot --limit 5"), "bilibili")

    def test_quoted_site_name(self):
        self.assertEqual(_first_token('"bilibili" hot'), "bilibili")

    def test_empty_command(self):
        self.assertEqual(_first_token("   "), "")


class CmdExecSiteGuardTests(unittest.TestCase):
    def test_rejects_opencli_subcommands_outside_site_list(self):
        tool = make_tool()
        for cmd in (
            "browser eval 1+1",
            "profile use work",
            "daemon stop",
            "adapter list",
            "opencli doctor",
            "--version",
        ):
            with self.subTest(cmd=cmd):
                with mock.patch.object(
                    OpenCLITool, "_execute_opencli_command"
                ) as execute_mock:
                    out = tool._functions["cmd_exec"](cmd)
                execute_mock.assert_not_called()
                self.assertTrue(str(out).startswith("error:"))
                self.assertIn("站点", str(out))

    def test_rejects_empty_command(self):
        tool = make_tool()
        with mock.patch.object(OpenCLITool, "_execute_opencli_command") as execute_mock:
            out = tool._functions["cmd_exec"]("   ")
        execute_mock.assert_not_called()
        self.assertTrue(out.startswith("error:"))

    def test_allows_site_command(self):
        tool = make_tool()
        fake = CommandResult(
            success=True,
            data={"items": [1, 2]},
            data_format="yaml",
            command="cmd /c opencli bilibili hot",
        )
        with mock.patch.object(
            OpenCLITool, "_execute_opencli_command", return_value=fake
        ) as execute_mock:
            out = tool._functions["cmd_exec"]("bilibili hot --limit 2")
        execute_mock.assert_called_once()
        self.assertEqual(out, {"items": [1, 2]})

    def test_strips_opencli_prefix_before_checking_site(self):
        tool = make_tool()
        fake = CommandResult(success=True, data=[1], data_format="yaml", command="x")
        with mock.patch.object(
            OpenCLITool, "_execute_opencli_command", return_value=fake
        ) as execute_mock:
            out = tool._functions["cmd_exec"]("opencli 12306 trains --limit 1")
        execute_mock.assert_called_once()
        self.assertEqual(execute_mock.call_args.args[0], "12306 trains --limit 1")
        self.assertEqual(out, [1])


if __name__ == "__main__":
    unittest.main()
