import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from fastapi.responses import RedirectResponse

from utils.web_auth import login_redirect


class WebAuthTests(unittest.TestCase):
    def test_unauthenticated_request_gets_redirect_response(self):
        response = login_redirect({})
        self.assertIsInstance(response, RedirectResponse)
        self.assertEqual(response.headers["location"], "/login")

    def test_authenticated_request_passes_through(self):
        self.assertIsNone(login_redirect({"authenticated": True}))

    def test_false_or_missing_flag_is_treated_as_unauthenticated(self):
        self.assertIsInstance(login_redirect({"authenticated": False}), RedirectResponse)
        self.assertIsInstance(login_redirect({"other": 1}), RedirectResponse)


if __name__ == "__main__":
    unittest.main()
