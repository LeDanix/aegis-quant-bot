"""
Unit Tests for MultiChannelNotifier and TelegramNotifier (tests/test_notifier_service.py).
Verifies:
  - TelegramNotifier payload generation (chat_id, message_thread_id, parse_mode HTML).
  - TelegramNotifier error handling and configuration checks.
  - SignalRestNotifier HTML stripping and fallback behavior.
  - MultiChannelNotifier active channel switching (SIGNAL vs TELEGRAM).
"""

import json
import unittest
import urllib.error
from unittest.mock import MagicMock, patch

from aegis_quant.live.notifier_service import MultiChannelNotifier, SignalRestNotifier, TelegramNotifier


class TestNotifierService(unittest.TestCase):
    def test_telegram_unconfigured(self):
        notifier = TelegramNotifier(bot_token="", chat_id="")
        self.assertFalse(notifier.is_configured())
        ok, msg = notifier.send_message("Test")
        self.assertFalse(ok)
        self.assertIn("no configurado", msg)

    @patch("urllib.request.urlopen")
    def test_telegram_send_success_with_thread(self, mock_urlopen):
        mock_response = MagicMock()
        mock_response.read.return_value = json.dumps({"ok": True, "result": {"message_id": 123}}).encode("utf-8")
        mock_response.status = 200
        mock_urlopen.return_value.__enter__.return_value = mock_response

        notifier = TelegramNotifier(bot_token="123456:ABC-DEF", chat_id="-1001234567890", thread_id="4")
        self.assertTrue(notifier.is_configured())

        ok, msg = notifier.send_message("<b>Aegis-Quant</b>: Alert")
        self.assertTrue(ok)
        self.assertIn("con éxito", msg)

        # Verify request parameters
        self.assertEqual(mock_urlopen.call_count, 1)
        req = mock_urlopen.call_args[0][0]
        self.assertEqual(req.full_url, "https://api.telegram.org/bot123456:ABC-DEF/sendMessage")
        self.assertEqual(req.headers.get("Content-type"), "application/json")

        payload = json.loads(req.data.decode("utf-8"))
        self.assertEqual(payload["chat_id"], "-1001234567890")
        self.assertEqual(payload["message_thread_id"], 4)
        self.assertEqual(payload["parse_mode"], "HTML")
        self.assertEqual(payload["text"], "<b>Aegis-Quant</b>: Alert")

    @patch("urllib.request.urlopen")
    def test_telegram_http_error(self, mock_urlopen):
        error_body = json.dumps({"ok": False, "error_code": 400, "description": "Bad Request: chat not found"}).encode(
            "utf-8"
        )
        mock_err = urllib.error.HTTPError(
            url="https://api.telegram.org",
            code=400,
            msg="Bad Request",
            hdrs={},
            fp=MagicMock(read=MagicMock(return_value=error_body)),
        )
        mock_urlopen.side_effect = mock_err

        notifier = TelegramNotifier(bot_token="123456:ABC-DEF", chat_id="invalid_chat")
        ok, msg = notifier.send_message("Test")
        self.assertFalse(ok)
        self.assertIn("chat not found", msg)

    def test_signal_html_tag_stripping(self):
        notifier = SignalRestNotifier(
            api_url="https://api.callmebot.com/signal/send.php", phone="+34600000000", apikey="123"
        )
        self.assertTrue(notifier.is_configured())

        raw_text = "<b>Header</b>: <code>CODE</code> and <i>Italic</i> with <pre>Block</pre>"
        with patch("urllib.request.urlopen") as mock_urlopen:
            mock_resp = MagicMock()
            mock_resp.read.return_value = b"OK"
            mock_resp.status = 200
            mock_urlopen.return_value.__enter__.return_value = mock_resp

            ok, _ = notifier.send_message(raw_text)
            self.assertTrue(ok)
            req = mock_urlopen.call_args[0][0]
            # Verify no HTML tags in encoded URL
            self.assertNotIn("%3Cb%3E", req.full_url)
            self.assertNotIn("%3Ccode%3E", req.full_url)
            self.assertNotIn("%3Ci%3E", req.full_url)
            self.assertIn("Header%3A%20CODE%20and%20Italic%20with%20Block", req.full_url)

    def test_multi_channel_switching(self):
        config_signal = {
            "notify_channel": "SIGNAL",
            "mobile_phone": "+34600000000",
            "signal_apikey": "123456",
            "telegram_bot_token": "tg_token",
            "telegram_chat_id": "tg_chat",
        }
        multi_sig = MultiChannelNotifier(config_signal)
        self.assertEqual(multi_sig.active_channel, "SIGNAL")

        config_tg = {
            "notify_channel": "TELEGRAM",
            "mobile_phone": "+34600000000",
            "signal_apikey": "123456",
            "telegram_bot_token": "tg_token",
            "telegram_chat_id": "tg_chat",
            "telegram_thread_id": "4",
        }
        multi_tg = MultiChannelNotifier(config_tg)
        self.assertEqual(multi_tg.active_channel, "TELEGRAM")

        # When active channel is not configured, notify() returns True gracefully without failing
        empty_multi = MultiChannelNotifier({"notify_channel": "TELEGRAM"})
        ok, msg = empty_multi.notify("Hello")
        self.assertTrue(ok)
        self.assertIn("no configurado", msg)


if __name__ == "__main__":
    unittest.main()
