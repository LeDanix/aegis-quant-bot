"""
Formateadores de Alertas y Notificaciones Enriquecidas para Signal, Telegram y Web.
(aegis_quant/live/alert_formatters.py)

Garantiza:
1. Formato monetario seguro contra expansión de variables de entorno de shell en pasarelas móviles ($8 -> 8.00 $).
2. Secciones ejecutivas estructuradas con HTML semántico ligero (b, i, listas con viñetas).
3. Resúmenes de cierre de operaciones con tarjetas financieras detalladas y emojis de estado (🟢 beneficio / 🔴 pérdida).
"""

from datetime import datetime
from typing import Any

from aegis_quant.tax.spanish_tax_engine import map_to_ucits_metadata


def _format_currency_signal(amount: float, is_pnl: bool = False, currency: str = "$") -> str:
    """
    Formatea importes monetarios para notificaciones de Signal y pasarelas móviles:
      - Sin separador de miles (cifra continua sin espacios ni comas, ej: '8495.12').
      - Separador decimal: punto '.' estricto con 2 decimales.
      - Símbolo de moneda: ubicado al final con espacio ('8495.12 $').
        Evita que pasarelas como CallMeBot/signal-cli evalúen '$8' o '$1' como
        variables de entorno de shell y borren el dígito del millar antes de la coma.
    """
    formatted = f"{abs(amount):.2f}"
    if is_pnl:
        sign = "+" if amount > 0 else ("-" if amount < 0 else "")
        return f"{sign}{formatted} {currency}".strip()
    sign = "-" if amount < 0 else ""
    return f"{sign}{formatted} {currency}".strip()


def format_pulse_section(pulse: dict[str, Any]) -> list[str]:
    """Construye las líneas de texto del pulso de mercado en vivo."""
    lines = ["", "📊 <b>PULSO DEL MERCADO HOY:</b>"]
    for sym in ["SPY", "QQQ"]:
        if sym in pulse:
            p = pulse[sym]
            chg = p.get("change_pct", 0.0)
            sign = "+" if chg >= 0 else ""
            lines.append(f"• <b>{sym}</b>: {_format_currency_signal(float(p['price']))} ({sign}{chg:.2f}%)")

    vix = pulse.get("VIX", {}).get("price")
    vix3m = pulse.get("VIX3M", {}).get("price")
    if vix and vix3m:
        vts_ratio = round(vix / vix3m, 3)
        vts_state = "Contango (Alcista)" if vts_ratio < 1.0 else "Backwardation (Pánico/Cobertura)"
        lines.append(f"• <b>VIX</b>: {vix:.2f} | <b>VIX3M</b>: {vix3m:.2f} | Ratio: {vts_ratio:.3f} ({vts_state})")
    return lines


def format_positions_section(positions: list[dict[str, Any]]) -> list[str]:
    """Construye las líneas de texto del estado de posiciones activas."""
    lines = ["", "🎯 <b>POSICIONES ACTIVAS:</b>"]
    if positions:
        for pos in positions:
            sym = pos.get("broker_symbol", pos.get("internal_symbol"))
            w = float(pos.get("weight_pct", 0.0))
            mkt_val = float(pos.get("market_value_usd", 0.0))
            pnl = float(pos.get("unrealized_pnl_usd", 0.0))
            lines.append(
                f"• {sym} ({w:.1f}%): {_format_currency_signal(mkt_val)} (P&L: {_format_currency_signal(pnl, is_pnl=True)})"
            )
    else:
        lines.append("• 100% en Efectivo / Sin posiciones abiertas.")
    return lines


def format_orders_section(orders: list[dict[str, Any]], direct_reason: str | None = None) -> list[str]:
    """Construye las líneas de texto de las órdenes ejecutadas o la razón de no operar."""
    lines = []
    if orders:
        lines.append(f"⚡ <b>ÓRDENES EJECUTADAS HOY ({len(orders)}):</b>")
        for o in orders:
            notional = float(o.get("notional_usd", 0.0))
            lines.append(
                f"- <b>{o['side']} {o['symbol']}</b>: {_format_currency_signal(notional)} ({o.get('motor', 'CORE')})"
            )
    else:
        reason_txt = direct_reason or "Sin rotación necesaria. Cartera alineada al régimen."
        lines.append(f"⚡ <b>OPERATIVA HOY:</b> {reason_txt}")
    return lines


def build_closed_trade_notification(
    order: dict[str, Any],
    total_equity: float,
    fx_rate: float,
) -> str:
    """Construye una notificación enriquecida con emoji 🟢/🔴 al cerrar una operación."""
    pnl_usd = float(order.get("realized_pnl_usd", 0.0))
    pnl_pct = float(order.get("realized_pnl_pct", 0.0))
    is_profit = pnl_usd >= 0.0
    emoji = "🟢" if is_profit else "🔴"
    status_header = "OPERACIÓN CERRADA EN BENEFICIO" if is_profit else "OPERACIÓN CERRADA CON STOP LOSS / PÉRDIDA"

    sym = order.get("symbol", "SPY")
    ucits_meta = map_to_ucits_metadata(sym)
    ucits_ticker = ucits_meta.get("primary_ucits", sym)
    isin = ucits_meta.get("isin", "")

    motor = order.get("motor", "TACTICAL")
    entry_px = float(order.get("entry_price", order.get("price", 0.0)))
    exit_px = float(order.get("exit_price", order.get("price", 0.0)))
    opened_at = str(order.get("opened_at", "N/D"))
    closed_at = str(order.get("closed_at", order.get("time", "N/D")))

    duration_days = 1
    try:
        d1 = datetime.strptime(opened_at[:10], "%Y-%m-%d")
        d2 = datetime.strptime(closed_at[:10], "%Y-%m-%d")
        duration_days = max(1, (d2 - d1).days)
    except Exception:
        pass

    pnl_eur = pnl_usd / fx_rate if fx_rate > 0 else pnl_usd
    pnl_str = f"+${pnl_usd:,.2f}" if pnl_usd >= 0 else f"-${abs(pnl_usd):,.2f}"
    pnl_eur_str = f"+{pnl_eur:,.2f} €" if pnl_eur >= 0 else f"-{abs(pnl_eur):,.2f} €"
    sign = "+" if pnl_usd >= 0 else ""
    reason = order.get("reason", "Cierre de posición por objetivo / rotación")

    lines = [
        f"{emoji} <b>{status_header}</b>",
        "━━━━━━━━━━━━━━━━━━━━",
        f"• <b>Motor:</b> {motor}",
        f"• <b>Activo:</b> {sym} [{ucits_ticker} · {isin}]",
        f"• <b>Apertura:</b> {opened_at[:10]} @ ${entry_px:,.2f}",
        f"• <b>Cierre:</b>   {closed_at[:10]} @ ${exit_px:,.2f} ({duration_days} días de operativa)",
        "",
        "📊 <b>RESULTADO FINANCIERO:</b>",
        f"• <b>Rentabilidad:</b> {sign}{pnl_pct:.2f}%",
        f"• <b>Impacto Neto:</b> {pnl_str} ({pnl_eur_str} al cambio BCE)",
        f"• <b>Motivo de Salida:</b> {reason}",
        "",
        "💼 <b>ESTADO DE CARTERA:</b>",
        f"• Capital Total: {_format_currency_signal(total_equity)}",
        "• Destino: Capital liberado y reintegrado al balance",
    ]
    return "\n".join(lines)
