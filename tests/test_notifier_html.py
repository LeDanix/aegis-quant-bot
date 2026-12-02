"""Regression tests for Telegram HTML sanitization and plain-text fallback."""

from unittest.mock import patch

from aegis_quant.live.notifier_service import TelegramNotifier


def test_telegram_html_sanitizer_escapes_strategy_math_operators():
    """Math operators like Close<SMA200 and P&L must be escaped while preserving valid <b>/<i> tags."""
    raw = (
        "<b>M3_BEAR_SHORT</b> en QQQ (SHORT, 36.5%): "
        "Bear Rally Exhaustion: Close<SMA200 + SMA20<SMA50 + RSI(2)=81.8 & P&L > 0"
    )
    sanitized = TelegramNotifier._sanitize_telegram_html(raw)
    assert "<b>M3_BEAR_SHORT</b>" in sanitized
    assert "Close&lt;SMA200" in sanitized
    assert "SMA20&lt;SMA50" in sanitized
    assert "P&amp;L &gt; 0" in sanitized


def test_telegram_fallback_to_plain_text_on_http_400_parse_entities():
    """If Telegram ever returns HTTP 400 parse entities, notifier must retry in plain text."""
    notifier = TelegramNotifier(bot_token="123:ABC", chat_id="-100999", thread_id="4")
    seen_payloads = []

    def _fake_post(_url, payload):
        seen_payloads.append(dict(payload))
        if len(seen_payloads) == 1:
            return False, "Telegram HTTP 400: Bad Request: can't parse entities: Unclosed tag", 400
        return True, "Telegram: Mensaje entregado con éxito.", 200

    with patch.object(notifier, "_post_payload", side_effect=_fake_post):
        ok, msg = notifier.send_message("<b>Unclosed tag test Close<SMA200")

    assert ok is True
    assert "éxito" in msg
    assert len(seen_payloads) == 2
    assert seen_payloads[0]["parse_mode"] == "HTML"
    assert "parse_mode" not in seen_payloads[1]
    assert "<b>" not in seen_payloads[1]["text"]
