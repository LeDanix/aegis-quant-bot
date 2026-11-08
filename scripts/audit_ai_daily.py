#!/usr/bin/env python3
"""
Auditoría Diaria Inteligente Post-Cierre (scripts/audit_ai_daily.py)
------------------------------------------------------------------
Se ejecuta automáticamente cada noche de mercado a las 21:56 CET (20:56 UTC),
justo tras finalizar el ciclo de escaneo y órdenes de las 21:55 CET.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.request
from datetime import datetime
from zoneinfo import ZoneInfo

# Asegurar path raíz del proyecto de forma absoluta
BASE_DIR = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from aegis_quant.live.config_store import BotConfigStore  # noqa: E402
from aegis_quant.live.notifier_service import MultiChannelNotifier  # noqa: E402


def get_madrid_now() -> datetime:
    try:
        return datetime.now(ZoneInfo("Europe/Madrid"))
    except Exception:
        return datetime.now()


def fetch_live_status(max_retries: int = 6, delay: float = 5.0) -> dict:
    url = "http://127.0.0.1:8085/api/live/status"
    for attempt in range(max_retries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Aegis-AI-Auditor/1.0"})
            with urllib.request.urlopen(req, timeout=8) as resp:
                if resp.status == 200:
                    return json.loads(resp.read().decode("utf-8"))
        except Exception:
            if attempt < max_retries - 1:
                time.sleep(delay)
    return {}


def fetch_recent_journal_logs(minutes: int = 15) -> str:
    try:
        res = subprocess.run(
            ["journalctl", "-u", "aegis-quant", f"--since={minutes} minutes ago", "--no-pager"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        lines = [line.strip() for line in res.stdout.splitlines() if line.strip()]
        # Filtrar solo líneas relevantes operativas para no saturar el prompt con peticiones HTTP GET
        relevant = [l for l in lines if "GET /" not in l and "static/" not in l and "favicon" not in l]
        return "\n".join(relevant[-40:]) if relevant else "Sin logs operativos registrados en los últimos 15 min."
    except Exception as exc:
        return f"No se pudo consultar journalctl: {exc}"


def query_antigravity_ai(telemetry_prompt: str) -> str:
    agy_bin = shutil.which("agy") or os.path.expanduser("~/.local/bin/agy")
    if not os.path.exists(agy_bin):
        return ""
    try:
        proc = subprocess.run(
            [agy_bin, "-p", telemetry_prompt],
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            return proc.stdout.strip()
    except Exception as exc:
        print(f"[WARN] Error al consultar agy CLI: {exc}", file=sys.stderr)
    return ""


def build_fallback_verdict(status_data: dict, logs_text: str) -> str:
    now_str = get_madrid_now().strftime("%Y-%m-%d %H:%M:%S")
    state = status_data.get("state", {})
    last_rejected = state.get("last_rejected_orders", [])
    orders = state.get("orders_history", [])
    positions = state.get("positions", [])
    acct = state.get("account", {})
    conn = status_data.get("broker_connection", {})
    tac = status_data.get("tactical", {})

    is_fail = bool(last_rejected)
    is_warn = not conn.get("ok", True) or "ERROR" in logs_text

    if is_fail:
        badge = "🔴 VEREDICTO: ANOMALÍA DETECTADA (FAIL)"
        rej = last_rejected[0]
        summary = (
            f"El motor {rej.get('motor')} generó orden de {rej.get('side')} en {rej.get('symbol')} "
            f"pero fue descartada por Interactive Brokers."
        )
        fix_section = (
            f"\n\n⚠️ CAUSA RAÍZ:\n{rej.get('error_message') or rej.get('reason')}\n"
            "🛠️ SOLUCIÓN PASO A PASO:\n"
            "1. Abre la web del bot (http://localhost:8085) y descarta la alerta en el banner.\n"
            "2. Verifica que IB Gateway esté en modo SMART y con permisos de cuenta activos."
        )
    elif is_warn:
        badge = "🟡 VEREDICTO: ATENCIÓN (WARN)"
        summary = f"Sistema operativo pero con avisos: {conn.get('message', 'Aviso en pasarela')}"
        fix_section = "\n\n🛠️ REVISIÓN RECOMENDADA: Consulta los logs del bot en journalctl."
    else:
        badge = "🟢 VEREDICTO: CORRECTO (PASS)"
        ords_cnt = len([o for o in orders if str(o.get("time", ""))[:10] == now_str[:10]])
        summary = f"Cierre ejecutado con éxito. {ords_cnt} órdenes hoy. {len(positions)} posiciones en custodia."
        fix_section = "\n\n✅ Cartera y pasarelas en sincronía 100%. Sistema en reposo para la próxima sesión."

    cash_eur = acct.get("cash_usd", 0.0)
    total_eq = acct.get("total_equity_usd", 0.0)

    return (
        f"📋 AUDITORÍA IA POST-CIERRE ({now_str})\n"
        f"{badge}\n\n"
        f"• Resumen: {summary}\n"
        f"• Custodia IBKR: {len(positions)} posiciones activas\n"
        f"• Efectivo: {cash_eur:,.2f} € / Patrimonio: {total_eq:,.2f} €\n"
        f"• Régimen: {tac.get('regime', 'NOMINAL')} (VTS: {tac.get('vts_ratio', 1.0):.2f})"
        f"{fix_section}"
    )


def run_audit(dry_run: bool = False, force_dispatch: bool = True) -> dict:
    now_madrid = get_madrid_now()
    now_str = now_madrid.strftime("%Y-%m-%d %H:%M:%S")
    print(f"[{now_str}] Iniciando Auditoría Diaria Post-Cierre de Aegis-Quant...")

    store = BotConfigStore(BASE_DIR)
    cfg = store.get_config()

    # 1. Obtener telemetría viva
    status = fetch_live_status()
    logs_text = fetch_recent_journal_logs(minutes=15)

    state = status.get("state", {})
    last_scan = state.get("last_scan_time", "Desconocido")
    positions = state.get("positions", [])
    orders = state.get("orders_history", [])[:10]
    last_rejected = state.get("last_rejected_orders", [])
    acct = state.get("account", {})
    tactical = status.get("tactical", {})
    conn = status.get("broker_connection", {})

    # 2. Construir prompt para la IA de Antigravity
    ai_prompt = f"""Eres el Auditor Cuantitativo y de Integridad de Aegis-Quant.
Acaba de concluir el ciclo diario de escaneo y órdenes de las 21:55 CET (15:55 NY).
Analiza la siguiente telemetría real del bot y del bróker:

---
TELEMETRÍA EN VIVO:
• Hora último escaneo: {last_scan}
• Régimen macro / VTS: {tactical.get("regime")} (Ratio VTS: {tactical.get("vts_ratio")}, Estado: {tactical.get("vts_state")})
• Señales tácticas hoy: {json.dumps(tactical.get("signals_today", []), ensure_ascii=False)}
• Órdenes recientes: {json.dumps(orders[:5], ensure_ascii=False)}
• Órdenes rechazadas activas: {json.dumps(last_rejected, ensure_ascii=False)}
• Custodia física en bróker (IBKR): {json.dumps(positions, ensure_ascii=False)}
• Balances cuenta: Total Equity: {acct.get("total_equity_usd")} €, Cash: {acct.get("cash_usd")} €
• Conexión IBKR: {conn.get("message")} (OK: {conn.get("ok")})

LOGS RECIENTES DE JOURNALCTL (Últimos 15 min):
{logs_text}
---

INSTRUCCIONES DE RESPUESTA:
Genera un veredicto estructurado para Signal Messenger (texto limpio, con emojis, sin bloques de código ``` que en Signal se ven toscos).
Estructura OBLIGATORIA:
1. Encabezado:
   📋 AUDITORÍA IA POST-CIERRE ({now_str[:16]} CET)
2. Veredicto:
   🟢 VEREDICTO: CORRECTO (PASS)  -> Si todo fue nominal y no hay anomalías.
   🟡 VEREDICTO: ATENCIÓN (WARN)   -> Si hubo avisos menores o falta de datos no críticos.
   🔴 VEREDICTO: ANOMALÍA DETECTADA (FAIL) -> Si hubo órdenes rechazadas por IBKR, discrepancia en custodia o caídas de pasarela.
3. Resumen Ejecutivo (máximo 2-3 líneas explicando qué decidió y ejecutó el bot).
4. Chequeo de Integridad:
   • Órdenes: (ejecutadas / rechazadas)
   • Custodia IBKR: (posiciones físicas)
   • Efectivo protegido: (saldo libre)
5. Si el veredicto es FAIL o WARN:
   • Causa Raíz del problema.
   • Solución Paso a Paso: qué debe hacer el usuario exactamente para arreglarlo.
"""

    print("Consultando modelo de IA de Antigravity (agy)...")
    verdict_text = query_antigravity_ai(ai_prompt)

    if not verdict_text:
        print("[INFO] Usando auditor determinista de contingencia...")
        verdict_text = build_fallback_verdict(status, logs_text)

    # 3. Guardar en log histórico de auditorías
    log_file = os.path.join(BASE_DIR, "data", "audit_ai.log")
    with open(log_file, "a", encoding="utf-8") as f:
        f.write(f"\n{'=' * 70}\n[{now_str}] INFORME DE AUDITORÍA POST-CIERRE\n{'=' * 70}\n")
        f.write(verdict_text + "\n")

    print("\n--- INFORME GENERADO ---")
    print(verdict_text)
    print("------------------------\n")

    # 4. Despacho a Signal
    dispatch_msg = "Omitido por modo dry-run"
    dispatch_ok = True
    if not dry_run and force_dispatch:
        notifier = MultiChannelNotifier(cfg)
        dispatch_ok, dispatch_msg = notifier.notify(verdict_text)
        print(f"Envío a Signal: {dispatch_msg} (OK: {dispatch_ok})")

    return {
        "ok": True,
        "time": now_str,
        "verdict": verdict_text,
        "signal_ok": dispatch_ok,
        "signal_msg": dispatch_msg,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Auditoría Diaria IA Post-Cierre de Aegis-Quant")
    parser.add_argument("--dry-run", action="store_true", help="No enviar mensaje a Signal, solo generar veredicto")
    args = parser.parse_args()

    res = run_audit(dry_run=args.dry_run)
    sys.exit(0 if res.get("ok") else 1)
