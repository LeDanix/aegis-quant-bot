"""
Unit Tests for Multi-Threaded HTTP Server & Gzip Compression (tests/test_threaded_server.py).
Verifies Audit Fix #2:
  - Slow requests (e.g. Yahoo Finance latency) do NOT block concurrent fast requests (e.g. Kill-Switch / status).
  - Responses > 1 KB are gzip-compressed when client sends Accept-Encoding: gzip.
  - Directory traversal outside web_app/ is blocked.
"""

import gzip
import json
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

from web_app.server import AegisRequestHandler, is_ip_allowed


class _TestHandler(AegisRequestHandler):
    def do_GET(self):
        if self.path == "/test/slow":
            time.sleep(0.45)
            self._send_json({"slow": True})
            return
        if self.path == "/test/fast":
            self._send_json({"fast": True, "big": "x" * 2048})
            return
        return super().do_GET()

    def log_message(self, format, *args):
        pass


class TestThreadedServer(unittest.TestCase):
    def setUp(self):
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), _TestHandler)
        self.httpd.daemon_threads = True
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()

    def test_fast_request_not_blocked_by_slow_request(self):
        slow_done = threading.Event()

        def call_slow():
            urllib.request.urlopen(f"http://127.0.0.1:{self.port}/test/slow", timeout=3).read()
            slow_done.set()

        t_slow = threading.Thread(target=call_slow)
        t_slow.start()
        time.sleep(0.05)  # Ensure slow request is already inside handler

        t0 = time.monotonic()
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.port}/test/fast",
            headers={"Accept-Encoding": "gzip"},
        )
        with urllib.request.urlopen(req, timeout=2) as resp:
            encoding = resp.headers.get("Content-Encoding")
            raw = resp.read()
        elapsed = time.monotonic() - t0
        t_slow.join()

        # On a single-threaded server elapsed would be >= 0.40s; with ThreadingHTTPServer it completes immediately
        self.assertLess(elapsed, 0.25)
        self.assertEqual(encoding, "gzip")
        decoded = json.loads(gzip.decompress(raw).decode("utf-8"))
        self.assertTrue(decoded["fast"])

    def test_path_traversal_blocked(self):
        translated = _TestHandler.translate_path(_TestHandler, "/../../etc/passwd")
        self.assertTrue(translated.endswith("__forbidden__"))

    def test_icon_and_pwa_assets_served(self):
        assets = [
            ("/favicon.ico", "image/x-icon"),
            ("/apple-touch-icon.png", "image/png"),
            ("/apple-touch-icon-precomposed.png", "image/png"),
            ("/manifest.json", "application/manifest+json"),
            ("/static/icon-192.png", "image/png"),
            ("/static/icon-512.png", "image/png"),
            ("/static/icon-maskable-192.png", "image/png"),
            ("/static/icon-maskable-512.png", "image/png"),
            ("/static/favicon-32x32.png", "image/png"),
            ("/static/favicon-16x16.png", "image/png"),
            ("/static/icon.svg", "image/svg+xml"),
        ]
        for path, expected_mime in assets:
            req = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}")
            with urllib.request.urlopen(req, timeout=2) as resp:
                self.assertEqual(resp.status, 200, f"Failed for {path}")
                content_type = resp.headers.get("Content-Type", "")
                self.assertIn(expected_mime, content_type, f"Bad MIME for {path}: {content_type}")
                body = resp.read()
                self.assertGreater(len(body), 0, f"Empty body for {path}")

    def test_init_lock_is_reentrant(self):
        # Prevents regression where get_controller() holding _init_lock calls get_summary()
        with AegisRequestHandler._init_lock:
            acquired_inner = AegisRequestHandler._init_lock.acquire(blocking=False)
            self.assertTrue(acquired_inner)
            AegisRequestHandler._init_lock.release()

    def test_ip_whitelist_allows_local_and_tailscale_blocks_public(self):
        # Loopback
        self.assertTrue(is_ip_allowed("127.0.0.1"))
        self.assertTrue(is_ip_allowed("::1"))
        # Red LAN privada doméstica
        self.assertTrue(is_ip_allowed("192.168.1.105"))
        self.assertTrue(is_ip_allowed("10.0.0.2"))
        # Rango CGNAT Tailscale VPN
        self.assertTrue(is_ip_allowed("100.85.12.34"))
        self.assertTrue(is_ip_allowed("100.64.0.1"))
        # IPs públicas no autorizadas (Internet abierta)
        self.assertFalse(is_ip_allowed("93.184.216.34"))
        self.assertFalse(is_ip_allowed("8.8.8.8"))

    def test_anti_csrf_blocks_cross_site_requests(self):
        # Petición POST cross-site debe ser bloqueada con 403
        data = json.dumps({"action": "TOGGLE_BOT"}).encode("utf-8")
        req_attack = urllib.request.Request(
            f"http://127.0.0.1:{self.port}/api/live/action",
            data=data,
            headers={
                "Content-Type": "application/json",
                "Sec-Fetch-Site": "cross-site",
            },
            method="POST",
        )
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(req_attack, timeout=2)
        self.assertEqual(ctx.exception.code, 403)

    def test_api_live_config_env_switch_double_confirmation(self):
        from unittest.mock import patch

        ctrl = AegisRequestHandler.get_controller()
        orig_cfg = dict(ctrl.store.get_config())
        try:
            # Asegurar estado inicial en PAPER (IBKR_PAPER) para el test
            ctrl.store.update_config({"broker_provider": "IBKR_PAPER", "environment": "PAPER"})

            # Simular que los puertos IBKR no responden para evitar timeouts en tests unitarios
            with patch("aegis_quant.live.ibkr_adapter._tcp_port_open", return_value=False):
                # 1. Intentar conmutar a IBKR_LIVE sin confirm_phrase -> Debe responder HTTP 400 exigiendo confirmación
                payload_live_unconfirmed = json.dumps({"broker_provider": "IBKR_LIVE"}).encode("utf-8")
                req1 = urllib.request.Request(
                    f"http://127.0.0.1:{self.port}/api/live/config",
                    data=payload_live_unconfirmed,
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with self.assertRaises(urllib.error.HTTPError) as ctx1:
                    urllib.request.urlopen(req1, timeout=3)
                self.assertEqual(ctx1.exception.code, 400)
                resp_data1 = json.loads(ctx1.exception.read().decode("utf-8"))
                self.assertTrue(resp_data1["requires_confirmation"])
                self.assertEqual(resp_data1["switch_type"], "TO_LIVE")
                self.assertEqual(resp_data1["expected_phrase"], "ACTIVAR REAL")

                # 2. Conmutar a IBKR_LIVE con confirm_phrase="ACTIVAR REAL" -> Éxito, fija época de señales a hoy
                payload_live_confirmed = json.dumps(
                    {
                        "broker_provider": "IBKR_LIVE",
                        "confirm_phrase": "ACTIVAR REAL",
                    }
                ).encode("utf-8")
                req2 = urllib.request.Request(
                    f"http://127.0.0.1:{self.port}/api/live/config",
                    data=payload_live_confirmed,
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req2, timeout=3) as resp2:
                    self.assertEqual(resp2.status, 200)
                    resp_data2 = json.loads(resp2.read().decode("utf-8"))
                    self.assertTrue(resp_data2["ok"])
                    self.assertEqual(resp_data2["config"]["broker_provider"], "IBKR_LIVE")
                    self.assertEqual(resp_data2["config"]["environment"], "LIVE_REAL")
                    self.assertTrue(bool(resp_data2["config"]["env_epoch_date"]))

                # 3. Intentar volver a PAPER desde LIVE_REAL sin confirm_phrase
                with patch(
                    "aegis_quant.live.ibkr_adapter.IBKRBrokerAdapter.verify_account_flat",
                    return_value=(True, "Flat", 0, 0),
                ):
                    payload_paper_unconfirmed = json.dumps({"broker_provider": "IBKR_PAPER"}).encode("utf-8")
                    req3 = urllib.request.Request(
                        f"http://127.0.0.1:{self.port}/api/live/config",
                        data=payload_paper_unconfirmed,
                        headers={"Content-Type": "application/json"},
                        method="POST",
                    )
                    with self.assertRaises(urllib.error.HTTPError) as ctx3:
                        urllib.request.urlopen(req3, timeout=3)
                    self.assertEqual(ctx3.exception.code, 400)
                    resp_data3 = json.loads(ctx3.exception.read().decode("utf-8"))
                    self.assertTrue(resp_data3["requires_confirmation"])
                    self.assertEqual(resp_data3["switch_type"], "TO_PAPER")
                    self.assertEqual(resp_data3["expected_phrase"], "CAMBIAR A PAPER")

                    # 4. Volver a PAPER con confirm_phrase="CAMBIAR A PAPER" -> Éxito
                    payload_paper_confirmed = json.dumps(
                        {
                            "broker_provider": "IBKR_PAPER",
                            "confirm_phrase": "CAMBIAR A PAPER",
                        }
                    ).encode("utf-8")
                    req4 = urllib.request.Request(
                        f"http://127.0.0.1:{self.port}/api/live/config",
                        data=payload_paper_confirmed,
                        headers={"Content-Type": "application/json"},
                        method="POST",
                    )
                    with urllib.request.urlopen(req4, timeout=3) as resp4:
                        self.assertEqual(resp4.status, 200)
                        resp_data4 = json.loads(resp4.read().decode("utf-8"))
                        self.assertTrue(resp_data4["ok"])
                        self.assertEqual(resp_data4["config"]["broker_provider"], "IBKR_PAPER")
                        self.assertEqual(resp_data4["config"]["environment"], "PAPER")
        finally:
            # Restaurar exactamente la configuración que existía antes de ejecutar el test
            ctrl.store.update_config(orig_cfg)


if __name__ == "__main__":
    unittest.main()
