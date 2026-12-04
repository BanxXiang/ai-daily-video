import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from ai_daily.publish import challenge, login


class LoginTests(unittest.TestCase):
    def run_flow(self, statuses):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        (root / "data").mkdir()
        context = MagicMock()
        responses = []
        generated = 0
        for status in statuses:
            if status == "generate":
                generated += 1
                data = {"url": f"https://passport.bilibili.com/test?key={generated}", "qrcode_key": f"key{generated}"}
            else:
                data = {"code": status}
            response = MagicMock()
            response.json.return_value = {"code": 0, "data": data}
            responses.append(response)
        context.request.get.side_effect = responses
        with patch("ai_daily.publish.sync_playwright"), patch("ai_daily.publish.context_for", return_value=context), patch("ai_daily.publish.login_identity", side_effect=[None, "42"]), patch("ai_daily.publish.time.sleep"):
            login({"root": root, "category": "计算机技术"})
        self.assertEqual(json.loads((root / "data/account.json").read_text())["uid"], "42")
        self.assertEqual(len(list((root / "data/login").glob("qr-*.png"))), generated)
        context.new_page.assert_not_called()
        context.close.assert_called_once()
        return context

    def test_scanned_qr_is_not_refreshed_before_phone_confirmation(self):
        context = self.run_flow(["generate", 86090, 86090, 0])
        urls = [call.args[0] for call in context.request.get.call_args_list]
        self.assertEqual(sum(url.endswith("generate") for url in urls), 1)
        self.assertEqual(sum(url.endswith("poll") for url in urls), 3)

    def test_only_server_expiry_creates_a_new_qr(self):
        context = self.run_flow(["generate", 86038, "generate", 0])
        urls = [call.args[0] for call in context.request.get.call_args_list]
        self.assertEqual(sum(url.endswith("generate") for url in urls), 2)

    def test_sms_verification_is_detected(self):
        page = MagicMock()
        page.locator.side_effect = lambda selector: MagicMock(count=lambda: int(selector == ".base-verify"), first=MagicMock(is_visible=lambda: True))
        self.assertTrue(challenge(page))

    def test_debug_keeps_authenticated_session_open_until_user_finishes(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "data").mkdir()
            context = MagicMock()
            with patch("ai_daily.publish.sync_playwright"), patch("ai_daily.publish.context_for", return_value=context), patch("ai_daily.publish.login_identity", return_value="42"), patch("ai_daily.publish.challenge", return_value=False), patch("builtins.input") as confirm:
                login({"root": root, "category": "人工智能"}, debug=True)
            confirm.assert_called_once()
            context.pages[0].goto.assert_called_once()
            self.assertEqual(json.loads((root / "data/account.json").read_text())["uid"], "42")


if __name__ == "__main__":
    unittest.main()
