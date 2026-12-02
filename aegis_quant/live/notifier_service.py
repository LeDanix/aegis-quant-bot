"""
Object-Oriented Mobile Notification Service (aegis_quant/live/notifier_service.py).
Supports dual notification channels (Signal Messenger & Telegram Bot API):
  - Signal: Direct HTTP via CallMeBot Gateway or local signal-cli container.
  - Telegram: Official Bot API with native HTML formatting and Supergroup Topics (message_thread_id).
"""

import html
import json
import re
import urllib.error
import urllib.parse
import urllib.request
from abc import ABC, abstractmethod
from typing import Any

_TELEGRAM_ALLOWED_TAG_RE = re.compile(r"</?(?:b|i|u|s|code|pre)>", re.IGNORECASE)


class BaseNotifier(ABC):
    """Base interface for mobile notification channels."""

    @abstractmethod
    def send_message(self, text: str) -> tuple[bool, str]:
        pass


class SignalRestNotifier(BaseNotifier):
    """
    Client for Signal Messenger:
      - CallMeBot Gateway (free personal Signal API: api.callmebot.com/signal/send.php)
      - Or local signal-cli-rest-api container on Ubuntu Server.
    """

    def __init__(self, api_url: str, phone: str, apikey: str = ""):
        self.api_url = (api_url or "").strip()
        self.phone = (phone or "").strip()
        self.apikey = (apikey or "").strip()

    def is_configured(self) -> bool:
        return bool(self.phone and (self.api_url or self.apikey))

    def send_message(self, text: str) -> tuple[bool, str]:
        if not self.is_configured():
            return False, "Signal no configurado (falta número de teléfono o apikey/URL de pasarela)."

        # Strip basic HTML tags for plain Signal formatting
        clean_text = (
            text.replace("<b>", "")
            .replace("</b>", "")
            .replace("<code>", "")
            .replace("</code>", "")
            .replace("<i>", "")
            .replace("</i>", "")
            .replace("<pre>", "")
            .replace("</pre>", "")
        )

        try:
            target_url = self.api_url or "https://api.callmebot.com/signal/send.php"

            # 1. CallMeBot endpoint handling
            if "callmebot.com" in target_url:
                encoded_msg = urllib.parse.quote(clean_text)
                encoded_phone = urllib.parse.quote(self.phone)
                encoded_key = urllib.parse.quote(self.apikey)
                full_url = f"{target_url}?phone={encoded_phone}&apikey={encoded_key}&text={encoded_msg}"
                req = urllib.request.Request(full_url, headers={"User-Agent": "AegisQuant/1.0"})
                with urllib.request.urlopen(req, timeout=10) as resp:
                    raw_body = resp.read().decode("utf-8", errors="replace")
                    if "ERROR" in raw_body or "Error Num" in raw_body:
                        import re

                        m = re.search(r"Error Text:</u>\s*([^<]+)", raw_body)
                        err_txt = m.group(1).strip() if m else raw_body[:80].strip()
                        return False, f"CallMeBot error: {err_txt} (Verifica si debes usar tu UUID en vez del número)"
                    return (resp.status == 200), "CallMeBot Signal: Mensaje entregado con éxito."

            # 2. Local Docker signal-cli-rest-api
            payload = json.dumps(
                {
                    "message": clean_text,
                    "number": self.phone,
                    "recipients": [self.phone],
                }
            ).encode("utf-8")
            req = urllib.request.Request(
                target_url,
                data=payload,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=10) as resp:
                return (resp.status in (200, 201)), f"Signal REST HTTP {resp.status}"
        except Exception as exc:
            return False, f"Signal gateway error: {exc}"


class TelegramNotifier(BaseNotifier):
    """
    Client for Telegram Bot API:
      - Direct official API: https://api.telegram.org/bot<token>/sendMessage
      - Full native HTML support (<b>, <i>, <code>, <pre>, emojis).
      - Supports Supergroup Topics / Forum Hilos via `message_thread_id`.
    """

    def __init__(self, bot_token: str, chat_id: str, thread_id: str = ""):
        self.bot_token = (bot_token or "").strip()
        self.chat_id = (chat_id or "").strip()
        self.thread_id = (str(thread_id) if thread_id is not None else "").strip()

    def is_configured(self) -> bool:
        return bool(self.bot_token and self.chat_id)

    @staticmethod
    def _sanitize_telegram_html(text: str) -> str:
        """Escapa '<', '>' y '&' preservando únicamente etiquetas HTML válidas soportadas por Telegram."""
        placeholders: list[str] = []

        def _stash(match: re.Match[str]) -> str:
            idx = len(placeholders)
            placeholders.append(match.group(0).lower())
            return f"\x00TG_TAG_{idx}\x00"

        stashed = _TELEGRAM_ALLOWED_TAG_RE.sub(_stash, text)
        escaped = html.escape(stashed, quote=False)
        for idx, tag in enumerate(placeholders):
            escaped = escaped.replace(f"\x00TG_TAG_{idx}\x00", tag)
        return escaped

    @staticmethod
    def _strip_html_tags(text: str) -> str:
        return _TELEGRAM_ALLOWED_TAG_RE.sub("", text)

    def _post_payload(self, url: str, payload: dict[str, Any]) -> tuple[bool, str, int]:
        data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=data,
            headers={
                "Content-Type": "application/json",
                "User-Agent": "AegisQuant/1.0",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                resp_data = json.loads(resp.read().decode("utf-8"))
                if resp_data.get("ok"):
                    return True, "Telegram: Mensaje entregado con éxito.", resp.status
                desc = resp_data.get("description", "Error desconocido")
                return False, f"Telegram API error: {desc}", resp.status
        except urllib.error.HTTPError as http_err:
            try:
                err_body = json.loads(http_err.read().decode("utf-8"))
                desc = err_body.get("description", str(http_err))
                return False, f"Telegram HTTP {http_err.code}: {desc}", http_err.code
            except Exception:
                return False, f"Telegram HTTP {http_err.code}: {http_err.reason}", http_err.code
        except Exception as exc:
            return False, f"Fallo al enviar a Telegram: {exc}", 0

    def send_message(self, text: str) -> tuple[bool, str]:
        if not self.is_configured():
            return False, "Telegram no configurado (falta bot_token o chat_id)."

        url = f"https://api.telegram.org/bot{self.bot_token}/sendMessage"
        safe_html = self._sanitize_telegram_html(text)
        payload: dict[str, Any] = {
            "chat_id": self.chat_id,
            "text": safe_html,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        }
        if self.thread_id:
            try:
                payload["message_thread_id"] = int(self.thread_id)
            except (ValueError, TypeError):
                pass

        ok, msg, status_code = self._post_payload(url, payload)
        if not ok and status_code == 400 and "parse entities" in msg.lower():
            # Fallback garantizado a texto plano si existiese alguna etiqueta HTML mal cerrada
            plain_payload = dict(payload)
            plain_payload.pop("parse_mode", None)
            plain_payload["text"] = self._strip_html_tags(text)
            ok2, msg2, _ = self._post_payload(url, plain_payload)
            return ok2, msg2
        return ok, msg


class MultiChannelNotifier:
    """Dispatches notifications across configured active channels (Signal or Telegram)."""

    def __init__(self, config: dict[str, Any]):
        self.config = config or {}
        phone = self.config.get("mobile_phone") or self.config.get("signal_recipient_phone", "")
        self.signal = SignalRestNotifier(
            api_url=self.config.get("signal_api_url", "https://api.callmebot.com/signal/send.php"),
            phone=phone,
            apikey=self.config.get("signal_apikey", ""),
        )
        self.telegram = TelegramNotifier(
            bot_token=self.config.get("telegram_bot_token", ""),
            chat_id=self.config.get("telegram_chat_id", ""),
            thread_id=str(self.config.get("telegram_thread_id", "")),
        )
        raw_ch = str(self.config.get("notify_channel") or self.config.get("notification_channel") or "SIGNAL").upper()
        self.active_channel = "TELEGRAM" if "TELEGRAM" in raw_ch else "SIGNAL"

    def notify(self, text: str) -> tuple[bool, str]:
        if self.active_channel == "TELEGRAM":
            if not self.telegram.is_configured():
                return True, "Canal de notificaciones Telegram no configurado."
            ok, msg = self.telegram.send_message(text)
            return ok, f"Telegram: {msg}"
        else:
            if not self.signal.is_configured():
                return True, "Canal de notificaciones Signal no configurado."
            ok, msg = self.signal.send_message(text)
            return ok, f"Signal: {msg}"
