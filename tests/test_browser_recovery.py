import asyncio
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from services.opencli_service import OpenCLIService
from utils import browser_control
from utils.opencli_doctor import DoctorEvaluation


class FatalStreamTests(unittest.TestCase):
    def test_fatal_stream_ends_with_error_status_without_raising(self):
        svc = OpenCLIService.__new__(OpenCLIService)
        svc.fatal_error = "环境自检未通过（Extension, Connectivity）"

        async def collect():
            return [event async for event in svc.stream_answer("任意问题")]

        events = asyncio.run(collect())

        self.assertEqual([e["type"] for e in events], ["trace", "token", "status"])
        self.assertEqual(events[0]["stage"], "环境自检失败")
        self.assertIn("环境自检未通过", events[1]["text"])
        self.assertEqual(events[2], {"type": "status", "got_answer": False, "source": "error"})


class BrowserDetectionTests(unittest.TestCase):
    @staticmethod
    def _check(checks):
        return OpenCLIService._extension_looks_disconnected(
            DoctorEvaluation(checks=checks)
        )

    def test_daemon_ok_extension_failed_is_browser_issue(self):
        self.assertTrue(
            self._check({"Daemon": True, "Extension": False, "Connectivity": False})
        )

    def test_daemon_failed_is_not_browser_issue(self):
        self.assertFalse(
            self._check({"Daemon": False, "Extension": False, "Connectivity": False})
        )

    def test_all_ok_is_not_browser_issue(self):
        self.assertFalse(
            self._check({"Daemon": True, "Extension": True, "Connectivity": True})
        )

    @mock.patch.object(browser_control, "_is_windows", return_value=True)
    @mock.patch.object(browser_control.subprocess, "run")
    def test_windows_detection_finds_msedge(self, run, _is_win):
        run.return_value = mock.Mock(stdout='"msedge.exe","1234"\n', stderr="")
        self.assertTrue(browser_control.is_browser_running())
        self.assertEqual(run.call_args.args[0][0], "tasklist")

    @mock.patch.object(browser_control, "_is_windows", return_value=True)
    @mock.patch.object(browser_control.subprocess, "run")
    def test_windows_detection_absent(self, run, _is_win):
        run.return_value = mock.Mock(stdout="", stderr="")
        self.assertFalse(browser_control.is_browser_running())

    @mock.patch.object(browser_control, "_is_windows", return_value=True)
    @mock.patch.object(browser_control.subprocess, "Popen")
    def test_windows_launch_uses_minimized_start(self, popen, _is_win):
        self.assertTrue(browser_control.launch_edge_minimized())
        args = popen.call_args.args[0]
        self.assertEqual(args[:2], ["cmd", "/c"])
        self.assertIn("/min", args)
        self.assertIn("msedge", args)
        self.assertTrue(
            popen.call_args.kwargs["creationflags"]
            & browser_control._DETACHED_PROCESS
        )


if __name__ == "__main__":
    unittest.main()
