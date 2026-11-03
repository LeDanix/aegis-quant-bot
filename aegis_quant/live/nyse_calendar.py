"""
Calendario Oficial de Festivos y Horarios de Mercado de la Bolsa de Nueva York (NYSE / Nasdaq).
(aegis_quant/live/nyse_calendar.py)

Proporciona:
1. Cálculo determinista de festivos oficiales de Wall Street (incluyendo regla de observación y Viernes Santo astronómico).
2. Detección de sesiones de mercado abiertas vs cerradas (pre-market, regular, after-hours, festivos, fines de semana).
3. Verificación de ventanas del Centinela Intradía (filtrando el ruido de los primeros 15 min de apertura).
4. Conversión y sincronización horaria precisa España (CET/CEST) vs Wall Street (EST/EDT) con resolución de desfase DST.
"""

from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo


def _calc_easter(year: int) -> date:
    """Calcula el Domingo de Pascua mediante el algoritmo canónico de Butcher / Meeus."""
    a = year % 19
    b = year // 100
    c = year % 100
    d = b // 4
    e = b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i = c // 4
    k = c % 4
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l) // 451
    month = (h + l - 7 * m + 114) // 31
    day = ((h + l - 7 * m + 114) % 31) + 1
    return date(year, month, day)


def get_nyse_holidays(year: int) -> dict[date, str]:
    """Calcula los festivos oficiales de la Bolsa de Nueva York (NYSE/Nasdaq) para un año dado."""
    holidays: dict[date, str] = {}

    def add_observed(d: date, name: str) -> None:
        if d.weekday() == 5:  # Sábado -> se observa el viernes anterior
            holidays[d - timedelta(days=1)] = f"{name} (Observado)"
        elif d.weekday() == 6:  # Domingo -> se observa el lunes siguiente
            holidays[d + timedelta(days=1)] = f"{name} (Observado)"
        else:
            holidays[d] = name

    # 1. Año Nuevo
    nyd = date(year, 1, 1)
    if nyd.weekday() == 6:
        holidays[date(year, 1, 2)] = "Año Nuevo (Observado)"
    elif nyd.weekday() < 5:
        holidays[nyd] = "Año Nuevo"

    # 2. Martin Luther King Jr. (3er lunes de enero)
    first_mon_jan = 1 + (7 - date(year, 1, 1).weekday()) % 7
    if date(year, 1, 1).weekday() == 0:
        first_mon_jan = 1
    holidays[date(year, 1, first_mon_jan + 14)] = "Martin Luther King Jr. Day"

    # 3. Presidents' Day / Washington (3er lunes de febrero)
    first_mon_feb = 1 + (7 - date(year, 2, 1).weekday()) % 7
    if date(year, 2, 1).weekday() == 0:
        first_mon_feb = 1
    holidays[date(year, 2, first_mon_feb + 14)] = "Presidents' Day (Washington)"

    # 4. Viernes Santo (Good Friday: 2 días antes de Pascua)
    easter = _calc_easter(year)
    holidays[easter - timedelta(days=2)] = "Viernes Santo (Good Friday)"

    # 5. Memorial Day (último lunes de mayo)
    last_day_may = date(year, 5, 31)
    last_mon_may = 31 - (last_day_may.weekday() % 7)
    holidays[date(year, 5, last_mon_may)] = "Memorial Day"

    # 6. Juneteenth (19 de junio)
    add_observed(date(year, 6, 19), "Juneteenth")

    # 7. Día de la Independencia (4 de julio)
    add_observed(date(year, 7, 4), "Día de la Independencia (4 de Julio)")

    # 8. Labor Day (primer lunes de septiembre)
    first_mon_sep = 1 + (7 - date(year, 9, 1).weekday()) % 7
    if date(year, 9, 1).weekday() == 0:
        first_mon_sep = 1
    holidays[date(year, 9, first_mon_sep)] = "Labor Day"

    # 9. Acción de Gracias (4º jueves de noviembre)
    first_thu_nov = 1 + (3 - date(year, 11, 1).weekday()) % 7
    holidays[date(year, 11, first_thu_nov + 21)] = "Acción de Gracias (Thanksgiving)"

    # 10. Navidad (25 de diciembre)
    add_observed(date(year, 12, 25), "Navidad")

    return holidays


def is_nyse_holiday(d: date) -> tuple[bool, str]:
    """Devuelve (True, nombre_festivo) si el día indicado es festivo oficial de la bolsa estadounidense."""
    holidays = get_nyse_holidays(d.year)
    if d in holidays:
        return True, holidays[d]
    return False, ""


def get_market_session_status(now_ny: datetime | None = None) -> tuple[bool, str]:
    """
    Devuelve (is_closed: bool, reason: str).
    Determina si el mercado estadounidense (NYSE/Nasdaq) está cerrado hoy
    por fin de semana (sábado/domingo) o festivo oficial en Wall Street.
    """
    if now_ny is None:
        try:
            now_ny = datetime.now(ZoneInfo("America/New_York"))
        except Exception:
            now_ny = datetime.now()

    today_date = now_ny.date() if isinstance(now_ny, datetime) else now_ny
    weekday = today_date.weekday()

    if weekday == 5:
        return True, "Mercado cerrado: Fin de semana (Sábado). Wall Street inactivo."
    if weekday == 6:
        return True, "Mercado cerrado: Fin de semana (Domingo). Wall Street inactivo."

    holidays = get_nyse_holidays(today_date.year)
    if today_date in holidays:
        return True, f"Mercado cerrado: Festivo oficial en Wall Street ({holidays[today_date]})."

    return False, "Mercado abierto: Sesión de negociación activa."


def is_market_open_now(now_ny: datetime | None = None) -> tuple[bool, str]:
    """
    Determina si la Bolsa de Nueva York está abierta en este instante exacto (09:30–16:00 America/New_York).
    Detecta fines de semana y festivos oficiales.
    """
    if now_ny is None:
        try:
            now_ny = datetime.now(ZoneInfo("America/New_York"))
        except Exception:
            now_ny = datetime.now()

    today_date = now_ny.date() if isinstance(now_ny, datetime) else now_ny
    weekday = today_date.weekday()

    if weekday == 5:
        return False, "Mercado cerrado: Fin de semana (Sábado). Wall Street inactivo."
    if weekday == 6:
        return False, "Mercado cerrado: Fin de semana (Domingo). Wall Street inactivo."

    is_hol, hol_name = is_nyse_holiday(today_date)
    if is_hol:
        return False, f"Mercado cerrado: Festivo oficial en Wall Street ({hol_name})."

    if isinstance(now_ny, datetime):
        hhmm = now_ny.hour * 60 + now_ny.minute
        open_mm = 9 * 60 + 30  # 09:30 ET
        close_mm = 16 * 60  # 16:00 ET
        if hhmm < open_mm:
            return False, "Mercado cerrado: Pre-apertura (abre a las 09:30 NY)."
        if hhmm >= close_mm:
            return False, "Mercado cerrado: Fuera de sesión regular (cerró a las 16:00 NY)."

    return True, "Mercado abierto: Sesión regular activa en Wall Street."


def _parse_hhmm_minutes(hhmm_str: str, default_mm: int) -> int:
    """Convierte 'HH:MM' a minutos desde medianoche con fallback seguro."""
    try:
        h, m = map(int, hhmm_str.strip().split(":"))
        return h * 60 + m
    except Exception:
        return default_mm


def is_sentinel_window_now(
    now_ny: datetime | None = None,
    start_ny: str = "09:45",
    end_ny: str = "15:40",
) -> tuple[bool, str]:
    """
    Indica si estamos dentro de la ventana de vigilancia activa del Centinela Intradía.
    Por diseño institucional, ignora los primeros 15 min de apertura (09:30–09:44)
    para filtrar la volatilidad de apertura y el ensanchamiento transitorio de horquillas.
    """
    if now_ny is None:
        try:
            now_ny = datetime.now(ZoneInfo("America/New_York"))
        except Exception:
            now_ny = datetime.now()

    is_closed, closed_reason = get_market_session_status(now_ny)
    if is_closed:
        return False, closed_reason

    if not isinstance(now_ny, datetime):
        return False, "Fecha sin marca horaria para evaluación intradía."

    curr_mm = now_ny.hour * 60 + now_ny.minute
    start_mm = _parse_hhmm_minutes(start_ny, 9 * 60 + 45)
    end_mm = _parse_hhmm_minutes(end_ny, 15 * 60 + 40)

    if curr_mm < 9 * 60 + 30:
        return False, "Pre-apertura NY: Centinela en espera de sesión regular."
    if curr_mm < start_mm:
        return False, f"Filtro ruido de apertura activo (inicia a las {start_ny} NY)."
    if curr_mm > end_mm:
        if curr_mm < 16 * 60:
            return False, "Ventana cedida al Reloj Principal de Alfa (15:55 NY)."
        return False, "Sesión regular cerrada (>16:00 NY)."

    return True, f"Guardia intradía activa ({start_ny}–{end_ny} NY)."


def get_time_info(target_ny_time: str = "15:55") -> dict[str, Any]:
    """
    Calcula metadatos horarios sincronizados entre Wall Street (New York) y España (Madrid).
    Detecta y solventa automáticamente los desfases estacionales de cambio de hora (DST).
    """
    try:
        now_ny = datetime.now(ZoneInfo("America/New_York"))
        now_madrid = datetime.now(ZoneInfo("Europe/Madrid"))
    except Exception:
        now_ny = datetime.now()
        now_madrid = datetime.now()

    try:
        ny_h, ny_m = map(int, target_ny_time.split(":"))
        today_ny = now_ny.date()
        sched_dt_ny = datetime(
            today_ny.year,
            today_ny.month,
            today_ny.day,
            ny_h,
            ny_m,
            tzinfo=ZoneInfo("America/New_York"),
        )
        sched_dt_madrid = sched_dt_ny.astimezone(ZoneInfo("Europe/Madrid"))
        madrid_scheduled_hhmm = sched_dt_madrid.strftime("%H:%M")
        madrid_tz_abbr = sched_dt_madrid.strftime("%Z")
    except Exception:
        madrid_scheduled_hhmm = "21:55"
        madrid_tz_abbr = "CET"

    # Cálculo de diferencia de husos horarios
    offset_ny = now_ny.utcoffset().total_seconds() / 3600.0 if now_ny.utcoffset() else -5.0
    offset_madrid = now_madrid.utcoffset().total_seconds() / 3600.0 if now_madrid.utcoffset() else 1.0
    diff_hours = int(round(offset_madrid - offset_ny))
    is_dst_mismatch = diff_hours != 6

    is_open, market_status_desc = is_market_open_now(now_ny)

    return {
        "ny_time": now_ny.strftime("%Y-%m-%d %H:%M:%S %Z"),
        "madrid_time": now_madrid.strftime("%Y-%m-%d %H:%M:%S %Z"),
        "schedule_time_ny": f"{target_ny_time} {now_ny.strftime('%Z')}",
        "schedule_time_madrid": f"{madrid_scheduled_hhmm} {madrid_tz_abbr}",
        "time_diff_hours": diff_hours,
        "is_dst_mismatch": is_dst_mismatch,
        "is_market_open": is_open,
        "market_status_desc": market_status_desc,
        "mismatch_notice": (
            f"Desfase estacional activo ({diff_hours}h de diferencia en vez de 6h). "
            f"Wall Street cierra hoy a las {madrid_scheduled_hhmm} {madrid_tz_abbr} en España."
            if is_dst_mismatch
            else ""
        ),
    }
