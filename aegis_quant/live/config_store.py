"""
Almacén Persistente de Configuración y Estado en Vivo del Bot (aegis_quant/live/config_store.py).
Guarda en disco (JSON con escritura atómica: fichero temporal + fsync + os.replace) todos los parámetros editables desde la web,
las posiciones abiertas en Paper Trading, el historial de órdenes y la consola de logs,
garantizando que si el Ubuntu Server se reinicia por un corte de luz, el bot recupere
exactamente su estado al arrancar.
"""

import json
import os
import tempfile
import threading
from datetime import datetime
from typing import Any

SENSITIVE_CONFIG_FIELDS: tuple[str, ...] = (
    "mobile_phone",
    "signal_apikey",
    "signal_recipient_phone",
    "signal_sender_phone",
    "telegram_bot_token",
    "telegram_chat_id",
)

SENSITIVE_KEY_SUFFIXES: tuple[str, ...] = (
    "_apikey",
    "_api_key",
    "_secret",
    "_secret_key",
    "_token",
    "_password",
)

SECRET_MASK_MARKER = "••"


def is_sensitive_config_key(key: str) -> bool:
    """Indica si una clave de configuración contiene credenciales o datos sensibles."""
    k_low = str(key).strip().lower()
    return k_low in SENSITIVE_CONFIG_FIELDS or k_low.endswith(SENSITIVE_KEY_SUFFIXES)


def is_masked_secret(value: Any) -> bool:
    """Devuelve True si el valor procede de una representación ya enmascarada ('••••')."""
    return isinstance(value, str) and SECRET_MASK_MARKER in value


def mask_secret_value(value: Any) -> str:
    """
    Enmascara credenciales para la API Web sin exponer el secreto en claro.
    Mantiene únicamente los últimos 2 caracteres en claves cortas (4–8) o 4 en largas (>8)
    para confirmar visualmente que la credencial está cargada.
    """
    if value is None:
        return ""
    s = str(value).strip()
    if not s:
        return ""
    if is_masked_secret(s):
        return s
    if len(s) <= 3:
        return "••••••••"
    if len(s) <= 8:
        return f"••••••{s[-2:]}"
    return f"••••••••{s[-4:]}"


def atomic_write_json(path: str, data: Any) -> None:
    """
    Escribe un JSON en disco de forma atómica (todo o nada).

    Por qué: escribir con ``open(path, "w")`` trunca primero el fichero a 0 bytes;
    si el proceso muere o se va la luz justo en ese instante, el estado del bot
    queda vacío/corrupto y el siguiente arranque falla con ``JSONDecodeError``.

    Cómo: se escribe en un fichero temporal del MISMO directorio, se fuerza a disco
    (``fsync``) y se sustituye el original con ``os.replace``, que en POSIX es una
    operación atómica: cualquier lector ve el fichero antiguo completo o el nuevo
    completo, nunca uno a medias.

    :param path: Ruta final del fichero JSON.
    :param data: Objeto serializable a JSON.
    """
    directory = os.path.dirname(os.path.abspath(path))
    fd, tmp_path = tempfile.mkstemp(prefix=".tmp_", suffix=".json", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as tmp:
            json.dump(data, tmp, indent=2, ensure_ascii=False)
            tmp.flush()
            os.fsync(tmp.fileno())
        os.replace(tmp_path, path)
        _fsync_directory(directory)
    except BaseException:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)
        raise


def _fsync_directory(directory: str) -> None:
    """Persiste la entrada de directorio tras el rename (best-effort, no disponible en Windows)."""
    try:
        dir_fd = os.open(directory, os.O_RDONLY)
    except (OSError, AttributeError):
        return
    try:
        os.fsync(dir_fd)
    except OSError:
        pass
    finally:
        os.close(dir_fd)


class BotConfigStore:
    """Gestiona la configuración viva del bot y el estado persistente en disco."""

    # RLock: permite que un método protegido llame a otro protegido sin bloquearse a sí mismo.
    _lock = threading.RLock()

    def __init__(self, base_dir: str):
        self.base_dir = base_dir
        self.data_dir = os.path.join(base_dir, "data")
        os.makedirs(self.data_dir, exist_ok=True)
        self.config_path = os.path.join(self.data_dir, "bot_live_config.json")
        self.state_path = os.path.join(self.data_dir, "bot_live_state.json")

        self._ensure_defaults()

    def get_state_path(self, env: str | None = None) -> str:
        """Devuelve la ruta del fichero de estado según el entorno (PAPER vs LIVE_REAL)."""
        if env is None:
            try:
                if os.path.exists(self.config_path):
                    with open(self.config_path, encoding="utf-8") as f:
                        cfg = json.load(f)
                        env = cfg.get("environment", "PAPER")
                else:
                    env = "PAPER"
            except Exception:
                env = "PAPER"

        if env == "LIVE_REAL":
            return os.path.join(self.data_dir, "bot_live_state_real.json")
        else:
            # Para Paper Trading mantenemos compatibilidad con bot_live_state.json existente
            return self.state_path

    def get_ledger_path(self, env: str | None = None) -> str:
        """Devuelve el fichero de auditoría contable inmutable JSONL según el entorno."""
        if env is None:
            try:
                if os.path.exists(self.config_path):
                    with open(self.config_path, encoding="utf-8") as f:
                        cfg = json.load(f)
                        env = cfg.get("environment", "PAPER")
                else:
                    env = "PAPER"
            except Exception:
                env = "PAPER"

        if env == "LIVE_REAL":
            return os.path.join(self.data_dir, "ledger_real_trades.jsonl")
        else:
            return os.path.join(self.data_dir, "ledger_paper_trades.jsonl")

    def append_trade_ledger(self, order_entry: dict[str, Any]) -> None:
        """Escribe una entrada inmutable en el libro contable de operaciones (JSONL) para auditoría e IRPF."""
        with self._lock:
            ledger_path = self.get_ledger_path()
            with open(ledger_path, "a", encoding="utf-8") as f:
                f.write(json.dumps(order_entry, ensure_ascii=False) + "\n")

    def _default_config(self) -> dict[str, Any]:
        return {
            # Entorno de operativa: "PAPER" (Simulado / Sandbox) | "LIVE_REAL" (Dinero Real en Mercado)
            "environment": "PAPER",
            # Modo de operación: "AUTO_100" (Por defecto 100% automático) | "COPILOT_CONFIRM"
            "execution_mode": "AUTO_100",
            # Estado del demonio: True = Bot encendido vigilando horario | False = Bot parado
            "bot_running": True,
            # Proveedor de bróker: "LOCAL_PAPER" | "IBKR_PAPER" | "IBKR_LIVE"
            "broker_provider": "LOCAL_PAPER",
            # Parámetros de capital y riesgo editables en caliente desde la web
            "allocated_capital_usd": 10000.0,
            "risk_per_trade_pct": 2.5,
            "max_fast_slot_pct": 55.0,
            "max_cta_slot_pct": 40.0,
            "daily_kill_switch_dd_pct": -8.0,
            "soft_guard_dd_pct": -6.0,
            "schedule_time_cet": "21:55",
            "schedule_time_ny": "15:55",
            # Arquitectura Doble Contador (Reloj 2: Centinela Silencioso de Stops Intradía)
            "intraday_sentinel_enabled": True,
            "sentinel_interval_minutes": 15,
            "sentinel_start_ny": "09:45",
            "sentinel_end_ny": "15:40",
            "use_soyb_etf_for_zs": True,
            # Interruptores individuales de los 6 motores
            "enabled_motors": {
                "M1_PULLBACK": True,
                "M2_VIX_DIV": True,
                "M3_BEAR_SHORT": True,
                "M4_CTA_TREND": True,
                "M5_VOL_CRUSH": True,
                "M6_TOTM": True,
            },
            # Parámetros locales de IB Gateway (credenciales aisladas en deploy/ib-gateway/.env.ibgateway)
            "ibkr_host": "127.0.0.1",
            "ibkr_paper_port": 4002,
            "ibkr_live_port": 4001,
            "ibkr_client_id": 10,
            "ibkr_exchange": "GETTEX2",
            "ibkr_limit_collar_bps": 8.0,
            # Fecha de inicio o época del entorno (YYYY-MM-DD); evita perseguir señales previas al reinicio/cambio
            "env_epoch_date": "",
            # Mobile Alert Channels (Signal & Telegram)
            "notify_channel": "SIGNAL",
            "mobile_phone": "",
            "signal_api_url": "https://api.callmebot.com/signal/send.php",
            "signal_apikey": "",
            "signal_recipient_phone": "",
            "telegram_bot_token": "",
            "telegram_chat_id": "",
            "telegram_thread_id": "4",
            "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        }

    def _default_state(self) -> dict[str, Any]:
        return {
            "account": {
                "initial_capital": 10000.0,
                "cash_usd": 10000.0,
                "positions_value_usd": 0.0,
                "total_equity_usd": 10000.0,
                "peak_equity_usd": 10000.0,
                "current_dd_pct": 0.0,
                "unrealized_pnl_usd": 0.0,
                "realized_pnl_usd": 0.0,
                "total_return_pct": 0.0,
                "kill_switch_triggered": False,
            },
            "positions": [],
            "pending_confirmations": [],
            "orders_history": [],
            "intraday_stops_triggered": [],
            "sentinel_last_check": {},
            "logs": [
                {
                    "time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                    "level": "INFO",
                    "msg": "Sistema Aegis-Quant Paper Trading inicializado en modo 100% Automático (Capital inicial: $10,000).",
                }
            ],
            "last_scan_time": "Nunca (Pulsa 'Escanear y Sincronizar Ahora')",
        }

    def _ensure_defaults(self) -> None:
        with self._lock:
            if not os.path.exists(self.config_path):
                atomic_write_json(self.config_path, self._default_config())
            # Asegurar estado por defecto si no existe
            cur_state_path = self.get_state_path()
            if not os.path.exists(cur_state_path):
                atomic_write_json(cur_state_path, self._default_state())

    def get_config(self) -> dict[str, Any]:
        with self._lock:
            with open(self.config_path, encoding="utf-8") as f:
                cfg = json.load(f)
            defaults = self._default_config()
            for k in list(cfg.keys()):
                if k.startswith("alpaca_"):
                    cfg.pop(k, None)
            if str(cfg.get("broker_provider", "")).upper() in ("ALPACA_PAPER", "ALPACA_LIVE"):
                cfg["broker_provider"] = "IBKR_PAPER"
            for k, v in defaults.items():
                if k not in cfg:
                    cfg[k] = v
            if isinstance(cfg.get("enabled_motors"), dict):
                for mk, mv in defaults["enabled_motors"].items():
                    cfg["enabled_motors"].setdefault(mk, mv)
            return cfg

    def get_public_config(self) -> dict[str, Any]:
        """Devuelve una copia de la configuración con todas las credenciales enmascaradas para HTTP/UI."""
        cfg = dict(self.get_config())
        for k, v in list(cfg.items()):
            if is_sensitive_config_key(k):
                cfg[k] = mask_secret_value(v)
        return cfg

    def update_config(self, updates: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            with open(self.config_path, encoding="utf-8") as f:
                cfg = json.load(f)
            valid_keys = set(self._default_config().keys()) | {"environment", "updated_at"}
            for k, v in updates.items():
                if k not in valid_keys and not is_sensitive_config_key(k):
                    continue
                if k == "enabled_motors" and isinstance(v, dict):
                    cfg.setdefault("enabled_motors", {}).update(v)
                elif is_sensitive_config_key(k) and is_masked_secret(v):
                    # No sobrescribir el secreto real en disco si la UI reenvía la máscara '••••'
                    continue
                elif k == "signal_api_url":
                    # Solo permitir esquemas seguros HTTPS para evitar SSRF local
                    val_str = str(v).strip()
                    if val_str and not val_str.lower().startswith("https://"):
                        continue
                    cfg[k] = val_str
                else:
                    cfg[k] = v
            for k in list(cfg.keys()):
                if k.startswith("alpaca_"):
                    cfg.pop(k, None)
            if str(cfg.get("broker_provider", "")).upper() in ("ALPACA_PAPER", "ALPACA_LIVE"):
                cfg["broker_provider"] = "IBKR_PAPER"
            if "broker_provider" in updates and "environment" not in updates:
                prov = str(cfg.get("broker_provider", "IBKR_PAPER")).upper()
                cfg["environment"] = "LIVE_REAL" if prov == "IBKR_LIVE" else "PAPER"
            cfg["updated_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            atomic_write_json(self.config_path, cfg)

            # Si el entorno cambió, asegurar que existe el fichero de estado de ese entorno
            target_state_path = self.get_state_path(cfg.get("environment", "PAPER"))
            if not os.path.exists(target_state_path):
                atomic_write_json(target_state_path, self._default_state())

            return cfg

    def get_state(self) -> dict[str, Any]:
        with self._lock:
            p = self.get_state_path()
            if not os.path.exists(p):
                atomic_write_json(p, self._default_state())
            with open(p, encoding="utf-8") as f:
                return json.load(f)

    def save_state(self, state: dict[str, Any]) -> None:
        with self._lock:
            p = self.get_state_path()
            atomic_write_json(p, state)

    def append_log(self, msg: str, level: str = "INFO") -> None:
        with self._lock:
            p = self.get_state_path()
            if not os.path.exists(p):
                atomic_write_json(p, self._default_state())
            with open(p, encoding="utf-8") as f:
                state = json.load(f)
            entry = {
                "time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "level": level,
                "msg": msg,
            }
            logs: list[dict[str, str]] = state.get("logs", [])
            logs.insert(0, entry)
            state["logs"] = logs[:120]  # Mantener los últimos 120 eventos
            atomic_write_json(p, state)
