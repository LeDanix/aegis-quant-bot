"""
Servidor Web y Centro de Mando REST Orientado a Objetos para Aegis-Quant Studio (web_app/server.py).
Escucha en 0.0.0.0:8085 (accesible en local http://localhost:8085 y por VPN Tailscale desde el móvil).
Endpoints:
  - GET  /api/summary        : Dataset completo de los 4 modos, 6 motores tácticos, robustez y cascada fiscal.
  - GET  /api/live/status    : Estado en tiempo real del Bot, cartera, 6 motores tácticos, órdenes y logs.
  - GET  /api/etf/history    : Serie diaria OHLCV, SMA(50/200), RSI(2) y catálogo de los 6 ETFs operativos.
  - GET  /api/tax/live-audit : Auditoría fiscal automática AEAT (FIFO, regla 2 meses, BCE EUR/USD, Modelo 720, Renta WEB F2).
  - GET  /api/tax/export.csv : Exportación CSV UTF-8 BOM para Excel y Renta WEB.
  - GET  /api/btc/study      : Simulación experimental de Bitcoin en M4 (2020–2026), métricas y velas.
  - POST /api/live/action    : Ejecuta acciones de mando (Iniciar/Parar, Escanear, Simular Motor M1-M6, Pánico, Test Móvil).
  - POST /api/live/config    : Actualiza parámetros del bot en caliente desde la web o móvil.
"""

import gzip
import ipaddress
import json
import os
import sys
import threading
import time
import urllib.parse
from datetime import datetime
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

# Asegurar que el paquete raíz `aegis_quant` esté en sys.path
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from aegis_quant import __version__
from aegis_quant.data.etf_chart_service import EtfChartService
from aegis_quant.live.bot_controller import LiveBotController
from aegis_quant.tax.spanish_tax_engine import SpanishTaxAuditor

TAILSCALE_NETWORK = ipaddress.ip_network("100.64.0.0/10")


def is_ip_allowed(client_ip_str: str) -> bool:
    """
    Valida si la IP del cliente pertenece a:
      - Loopback (127.0.0.1, ::1)
      - Red local privada RFC 1918 (192.168.0.0/16, 10.0.0.0/8, 172.16.0.0/12)
      - Rango CGNAT de Tailscale VPN (100.64.0.0/10)
    Bloquea cualquier acceso no autorizado procedente de la Internet pública.
    """
    try:
        ip = ipaddress.ip_address(client_ip_str)
        if ip.is_loopback or ip.is_private:
            return True
        if ip in TAILSCALE_NETWORK:
            return True
        return False
    except ValueError:
        return False


class AegisRequestHandler(SimpleHTTPRequestHandler):
    base_dir = BASE_DIR
    web_dir = os.path.dirname(os.path.abspath(__file__))
    summary_cache = None
    summary_raw_bytes = None
    summary_gzip_bytes = None
    bot_controller: LiveBotController = None
    _init_lock = threading.RLock()

    @classmethod
    def get_summary(cls):
        if cls.summary_cache is None:
            with cls._init_lock:
                if cls.summary_cache is None:
                    summary_path = os.path.join(cls.base_dir, "data", "aegis_backtest_summary.json")
                    with open(summary_path, encoding="utf-8") as f:
                        cls.summary_cache = json.load(f)
                    cls.summary_raw_bytes = json.dumps(cls.summary_cache, ensure_ascii=False).encode("utf-8")
                    cls.summary_gzip_bytes = gzip.compress(cls.summary_raw_bytes, compresslevel=6)
        return cls.summary_cache

    @classmethod
    def get_controller(cls) -> LiveBotController:
        if cls.bot_controller is None:
            with cls._init_lock:
                if cls.bot_controller is None:
                    cls.bot_controller = LiveBotController(cls.base_dir, cls.get_summary())
        return cls.bot_controller

    def translate_path(self, path):
        parsed = urllib.parse.urlparse(path).path
        if parsed == "/" or parsed == "/index.html":
            return os.path.join(self.web_dir, "index.html")

        # Mapeo canónico directo para iconos y manifiesto consultados en raíz por navegadores móviles y PC
        root_static_aliases = {
            "/favicon.ico": "favicon.ico",
            "/apple-touch-icon.png": "apple-touch-icon.png",
            "/apple-touch-icon-precomposed.png": "apple-touch-icon-precomposed.png",
            "/manifest.json": "manifest.json",
            "/manifest.webmanifest": "manifest.json",
        }
        if parsed in root_static_aliases:
            return os.path.join(self.web_dir, "static", root_static_aliases[parsed])

        rel = os.path.normpath(parsed.lstrip("/").replace("/", os.sep))
        candidate = os.path.abspath(os.path.join(self.web_dir, rel))
        if os.path.commonpath([os.path.abspath(self.web_dir), candidate]) != os.path.abspath(self.web_dir):
            return os.path.join(self.web_dir, "__forbidden__")
        return candidate

    def _client_accepts_gzip(self) -> bool:
        """True si el navegador anuncia soporte gzip (todos los móviles modernos lo hacen)."""
        return "gzip" in self.headers.get("Accept-Encoding", "")

    def _send_bytes(self, payload: bytes, use_gzip: bool, status_code: int = 200):
        try:
            self.send_response(status_code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            if use_gzip:
                self.send_header("Content-Encoding", "gzip")
                self.send_header("Vary", "Accept-Encoding")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _send_json(self, data: dict, status_code: int = 200):
        """
        Envía una respuesta JSON. Si es grande (>1 KB) y el cliente lo admite, la comprime
        con gzip: el resumen de backtest pasa de ~4 MB a unos cientos de KB, clave en datos móviles.
        """
        payload = json.dumps(data, ensure_ascii=False).encode("utf-8")
        use_gzip = len(payload) > 1024 and self._client_accepts_gzip()
        if use_gzip:
            payload = gzip.compress(payload, compresslevel=6)
        self._send_bytes(payload, use_gzip=use_gzip, status_code=status_code)

    def _check_ip_allowed(self) -> bool:
        client_ip = self.client_address[0]
        if not is_ip_allowed(client_ip):
            self.send_error(
                403, f"Acceso prohibido: IP {client_ip} no autorizada (solo Localhost, LAN privada y Tailscale)"
            )
            return False
        return True

    def _is_csrf_attack(self) -> bool:
        """
        Protección Anti-CSRF para peticiones POST:
        1. Bloquea peticiones cross-site reportadas por navegadores modernos (Sec-Fetch-Site: cross-site).
        2. Si Sec-Fetch-Site no está presente, valida que Origin o Referer coincidan con el Host del servidor si existen.
        """
        sec_fetch = self.headers.get("Sec-Fetch-Site", "").lower()
        if sec_fetch == "cross-site":
            return True

        origin = self.headers.get("Origin", "")
        host = self.headers.get("Host", "")
        if origin and host:
            parsed_origin = urllib.parse.urlparse(origin).netloc
            if parsed_origin and parsed_origin.lower() != host.lower():
                return True
        return False

    def do_GET(self):
        if not self._check_ip_allowed():
            return
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path == "/api/summary":
            self.get_summary()
            if self._client_accepts_gzip() and self.summary_gzip_bytes is not None:
                self._send_bytes(self.summary_gzip_bytes, use_gzip=True, status_code=200)
            else:
                self._send_bytes(self.summary_raw_bytes, use_gzip=False, status_code=200)
            return

        if parsed.path == "/api/live/status":
            ctrl = self.get_controller()
            qs = urllib.parse.parse_qs(parsed.query)
            force_refresh = qs.get("refresh", ["false"])[0].lower() in ("true", "1", "yes")
            self._send_json(ctrl.get_full_status(force_pulse=force_refresh))
            return

        if parsed.path == "/api/etf/history":
            qs = urllib.parse.parse_qs(parsed.query)
            symbol = (qs.get("symbol", ["SPY"])[0] or "SPY").upper()
            timeframe = (qs.get("timeframe", ["1d"])[0] or "1d").lower()
            force_refresh = qs.get("refresh", ["false"])[0].lower() in ("true", "1", "yes")
            live_prices = dict(self.bot_controller.latest_prices) if self.bot_controller is not None else None
            svc = EtfChartService(self.base_dir)
            self._send_json(
                svc.get_etf_payload(
                    symbol=symbol,
                    live_prices=live_prices,
                    timeframe=timeframe,
                    force_refresh=force_refresh,
                )
            )
            return

        if parsed.path == "/api/btc/study":
            btc_study_path = os.path.join(self.base_dir, "data", "btc_simulation_study.json")
            if os.path.exists(btc_study_path):
                with open(btc_study_path, "rb") as f:
                    data_bytes = f.read()
                use_gzip = len(data_bytes) > 1024 and self._client_accepts_gzip()
                if use_gzip:
                    payload = gzip.compress(data_bytes, compresslevel=6)
                else:
                    payload = data_bytes
                self._send_bytes(payload, use_gzip=use_gzip, status_code=200)
            else:
                self._send_json({"ok": False, "error": "btc_simulation_study.json not found"}, status_code=404)
            return

        if parsed.path == "/api/tax/live-audit":
            qs = urllib.parse.parse_qs(parsed.query)
            env = (qs.get("env", ["PAPER"])[0] or "PAPER").upper()
            year = qs.get("year", ["ALL"])[0] or "ALL"
            prior_loss = 0.0
            try:
                prior_loss = max(0.0, float(qs.get("prior_loss", ["0"])[0]))
            except (TypeError, ValueError):
                prior_loss = 0.0
            auditor = SpanishTaxAuditor(self.base_dir, allow_network_fx=False)
            report = auditor.audit_environment(
                env=env,
                tax_year=year,
                prior_loss_carryforward_eur=prior_loss,
            )
            self._send_json(report)
            return

        if parsed.path == "/api/tax/export.csv":
            qs = urllib.parse.parse_qs(parsed.query)
            env = (qs.get("env", ["PAPER"])[0] or "PAPER").upper()
            year = qs.get("year", ["ALL"])[0] or "ALL"
            auditor = SpanishTaxAuditor(self.base_dir, allow_network_fx=False)
            csv_text = auditor.export_audit_csv(env=env, tax_year=year)
            csv_bytes = csv_text.encode("utf-8")
            filename = f"aegis_quant_aeat_irpf_{env.lower()}_{year.lower()}.csv"
            try:
                self.send_response(200)
                self.send_header("Content-Type", "text/csv; charset=utf-8")
                self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Content-Length", str(len(csv_bytes)))
                self.end_headers()
                self.wfile.write(csv_bytes)
            except (BrokenPipeError, ConnectionResetError):
                pass
            return

        # Servir activos estáticos locales (HTML, CSS compilado, JS, SVG, PNG, ICO, JSON) con MIME explícito
        local_file = self.translate_path(self.path)
        if os.path.isfile(local_file):
            ext = os.path.splitext(local_file)[1].lower()
            basename = os.path.basename(local_file).lower()
            mime_map = {
                ".html": "text/html; charset=utf-8",
                ".css": "text/css; charset=utf-8",
                ".js": "application/javascript; charset=utf-8",
                ".json": "application/manifest+json; charset=utf-8"
                if "manifest" in basename
                else "application/json; charset=utf-8",
                ".webmanifest": "application/manifest+json; charset=utf-8",
                ".svg": "image/svg+xml",
                ".png": "image/png",
                ".ico": "image/x-icon",
            }
            if ext in mime_map:
                try:
                    with open(local_file, "rb") as f:
                        payload = f.read()
                    # Comprimir texto/JSON/SVG; no recomprimir imágenes binarias ya comprimidas (.png, .ico)
                    is_text_or_svg = ext in (".html", ".css", ".js", ".json", ".webmanifest", ".svg")
                    use_gzip = is_text_or_svg and len(payload) > 1024 and self._client_accepts_gzip()
                    if use_gzip:
                        payload = gzip.compress(payload, compresslevel=6)
                    self.send_response(200)
                    self.send_header("Content-Type", mime_map[ext])
                    if ext in (".png", ".ico", ".svg"):
                        self.send_header("Cache-Control", "public, max-age=604800")
                    elif "echarts.min.js" in local_file:
                        self.send_header("Cache-Control", "public, max-age=86400")
                    else:
                        self.send_header("Cache-Control", "no-cache, must-revalidate")
                    if use_gzip:
                        self.send_header("Content-Encoding", "gzip")
                        self.send_header("Vary", "Accept-Encoding")
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)
                except (BrokenPipeError, ConnectionResetError):
                    pass
                return

        return super().do_GET()

    def do_POST(self):
        if not self._check_ip_allowed():
            return

        if self._is_csrf_attack():
            self._send_json(
                {"ok": False, "error": "Acceso denegado: Petición cross-origin o CSRF bloqueada"},
                status_code=403,
            )
            return

        parsed = urllib.parse.urlparse(self.path)
        length = int(self.headers.get("Content-Length", 0))
        raw_body = self.rfile.read(length).decode("utf-8") if length > 0 else "{}"
        try:
            body = json.loads(raw_body)
        except Exception:
            body = {}

        ctrl = self.get_controller()

        if parsed.path == "/api/live/action":
            res = ctrl.handle_action(body)
            self._send_json({"result": res, "status": ctrl.get_full_status()})
            return

        if parsed.path == "/api/live/config":
            cur_cfg = ctrl.store.get_config()
            cur_env = str(cur_cfg.get("environment", "PAPER")).upper()

            # Determinar nuevo entorno solicitado
            req_provider = str(body.get("broker_provider") or "").upper()
            if req_provider in ("LOCAL_PAPER", "ALPACA_PAPER", "ALPACA_LIVE"):
                req_provider = "IBKR_PAPER"
                body["broker_provider"] = "IBKR_PAPER"
            if req_provider:
                target_env = "LIVE_REAL" if req_provider == "IBKR_LIVE" else "PAPER"
            elif "environment" in body:
                target_env = str(body.get("environment") or "").upper()
            else:
                target_env = cur_env

            # Detección de conmutación de entorno (Paper <-> Live Real)
            env_switching = cur_env != target_env
            confirm_phrase = str(body.get("confirm_phrase") or "").strip()

            if env_switching:
                if target_env == "LIVE_REAL":
                    # Paper -> Live Real: Requiere confirmación explícita
                    if confirm_phrase != "ACTIVAR REAL":
                        self._send_json(
                            {
                                "ok": False,
                                "requires_confirmation": True,
                                "switch_type": "TO_LIVE",
                                "target_env": "LIVE_REAL",
                                "expected_phrase": "ACTIVAR REAL",
                                "error": "Confirmación requerida para activar operativa con DINERO REAL en Interactive Brokers. Debe escribir exactamente 'ACTIVAR REAL'.",
                            },
                            status_code=400,
                        )
                        return
                elif target_env == "PAPER":
                    # Live Real -> Paper: Condición previa obligatoria: la cuenta Real de IBKR DEBE estar 100% plana.
                    from aegis_quant.live.ibkr_adapter import IBKRBrokerAdapter

                    adapter = IBKRBrokerAdapter(ctrl.store, ctrl.latest_prices, mode="LIVE_REAL")
                    is_flat, flat_msg, pos_cnt, ord_cnt = adapter.verify_account_flat()
                    if not is_flat:
                        self._send_json(
                            {
                                "ok": False,
                                "requires_confirmation": False,
                                "error": f"Acción bloqueada por seguridad patrimonial: {flat_msg} Debe cerrar o liquidar primero todas las posiciones reales antes de abandonar el entorno Live.",
                            },
                            status_code=400,
                        )
                        return

                    if confirm_phrase != "CAMBIAR A PAPER":
                        self._send_json(
                            {
                                "ok": False,
                                "requires_confirmation": True,
                                "switch_type": "TO_PAPER",
                                "target_env": "PAPER",
                                "expected_phrase": "CAMBIAR A PAPER",
                                "error": "Confirmación requerida para volver a entorno Paper Simulado. Debe escribir exactamente 'CAMBIAR A PAPER'.",
                            },
                            status_code=400,
                        )
                        return

                # Si se confirma la conmutación, fijar época a la fecha actual para no arrastrar señales previas
                today_ny = datetime.now().strftime("%Y-%m-%d")
                body["env_epoch_date"] = today_ny

            updated = ctrl.store.update_config(body)

            if env_switching:
                ctrl.reset_tactical_cache_for_env_switch(target_env)
                ctrl.store.append_log(
                    f"Conmutación de entorno completada: {cur_env} -> {target_env} (Época de señales: {body.get('env_epoch_date')}).",
                    "SUCCESS",
                )

            ctrl.store.append_log(
                f"Parámetros actualizados en caliente desde la Web (Modo={updated.get('execution_mode')}, Bróker={updated.get('broker_provider')}, Capital=${updated.get('allocated_capital_usd'):,.0f}).",
                "INFO",
            )
            self._send_json({"ok": True, "config": ctrl.store.get_public_config(), "status": ctrl.get_full_status()})
            return

        self._send_json({"ok": False, "error": "Ruta POST no encontrada"}, 404)

    def log_message(self, format, *args):
        msg = format % args if args else format
        sys.stderr.write(f"[{self.log_date_time_string()}] {self.client_address[0]} - {msg}\n")
        sys.stderr.flush()


def _get_tailscale_ip() -> str:
    try:
        import subprocess

        res = subprocess.run(["tailscale", "ip", "-4"], capture_output=True, text=True, timeout=2)
        if res.returncode == 0 and res.stdout.strip():
            return res.stdout.strip()
    except Exception:
        pass
    return ""


def _start_etf_hourly_updater(base_dir: str):
    """Hilo demonio en segundo plano que mantiene templada la caché horaria de ETFs cada 60 minutos."""

    def _loop():
        time.sleep(10)  # Espera inicial para dar prioridad al arranque del servidor
        svc = EtfChartService(base_dir)
        while True:
            try:
                svc.refresh_all_hourly(force=False)
            except Exception:
                pass
            time.sleep(300)

    t = threading.Thread(target=_loop, daemon=True, name="EtfHourlyUpdaterThread")
    t.start()


def run_server(port: int = 8085):
    # Inicializar el controlador en vivo al arrancar el servidor
    AegisRequestHandler.get_controller()
    # Iniciar actualizador horario en segundo plano para las gráficas de ETFs
    _start_etf_hourly_updater(BASE_DIR)
    # Escuchar en 0.0.0.0 para permitir acceso desde localhost y desde Tailscale VPN en el móvil.
    # ThreadingHTTPServer atiende cada petición en su propio hilo: una consulta lenta a Yahoo
    # Finance (escaneo) ya no congela la web ni deja en cola el botón de pánico.
    server_address = ("0.0.0.0", port)
    ThreadingHTTPServer.daemon_threads = True
    ThreadingHTTPServer.allow_reuse_address = True
    httpd = ThreadingHTTPServer(server_address, AegisRequestHandler)
    ts_ip = _get_tailscale_ip()
    print("=" * 78)
    print(f"AEGIS-QUANT v{__version__} WEB STUDIO & PAPER TRADING CONTROL CENTER ACTIVO")
    print(f"  -> Acceso Local PC      : http://localhost:{port}")
    if ts_ip:
        print(f"  -> Acceso Móvil Tailscale: http://{ts_ip}:{port}")
    else:
        print(f"  -> Acceso Móvil Tailscale: http://<IP-TAILSCALE-SERVIDOR>:{port}")
    print("=" * 78)
    sys.stdout.flush()
    httpd.serve_forever()


def main():
    port = 8085
    if len(sys.argv) > 1:
        try:
            port = int(sys.argv[1])
        except ValueError:
            pass
    elif "PORT" in os.environ:
        try:
            port = int(os.environ["PORT"])
        except ValueError:
            pass
    elif "AEGIS_PORT" in os.environ:
        try:
            port = int(os.environ["AEGIS_PORT"])
        except ValueError:
            pass
    run_server(port)


if __name__ == "__main__":
    main()
