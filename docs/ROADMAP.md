# Hoja de Ruta (Roadmap) — Aegis-Quant

Plan estratégico de transición desde la fase de simulación hasta la operativa con capital real en Interactive Brokers.

```mermaid
flowchart LR
    A["v0.9.1 (Hoy)\nRefactor & Beta\nPaper Trading IBKR"] --> B["v0.9.5 (en 2 semanas)\nValidación en Sombra\n0 Discrepancias"]
    B --> C["v1.0.0 (en 1 mes)\nDinero Real\nProducción IBKR Live"]
```

---

## 🎯 Hito 1: v0.9.0 / v0.9.1 — Beta Institucional y Refactor Estructural (Alcanzado · 2026-11-08)
* [x] **Conexión IBKR Paper Trading:** Pasarela operativa mediante contenedor Docker `aegis-ib-gateway` en puerto 4002.
* [x] **Enrutamiento SMART:** Mitigación del Error 10311 y compatibilidad con negociación nocturna UCITS.
* [x] **Auditoría Diaria con IA (21:56 CET):** Razonamiento automatizado con `agy -p` y alertas a Signal.
* [x] **Interfaz Web Institucional:** Panel responsive adaptado a PC y móvil con ECharts y módulo fiscal AEAT.
* [x] **Infraestructura GitHub:** CI/CD automatizado, reglas de contribución y gestión de incidencias.
* [x] **Arquitectura y Limpieza Institucional (v0.9.1):** Reubicación de scripts en `scripts/`, unificación PEP 621 en `pyproject.toml` y eliminación de artefactos estáticos obsoletos.

---

## 🔍 Hito 2: v0.9.5 — Validación en Sombra (Fecha Objetivo: 2026-11-21 · 2 Semanas)
*Criterio de éxito: 10 sesiones consecutivas de mercado (Lunes a Viernes) sin intervención manual ni errores.*

* [ ] **Cero discrepancias de custodia:** 100% de conciliación entre el estado local y la cartera en Interactive Brokers.
* [ ] **Tasa de ejecución al 100%:** Todas las órdenes disparadas a las 21:55 CET deben ejecutarse sin rechazos de enrutamiento ni collar límite excedido.
* [ ] **Supervisión de Auditoría IA:** Registrar 10 informes diarios consecutivos con veredicto 🟢 PASS en Signal.
* [ ] **Estabilidad del Servicio Systemd:** `aegis-quant.service` con 0 reinicios anómalos o fugas de memoria.
* [ ] **Verificación de la versión 0.9.5:** Congelación de código y auditoría previa al paso a producción.

---

## 🚀 Hito 3: v1.0.0 — Conexión a Dinero Real (Fecha Objetivo: 2026-12-07 · 1 Mes)
*Criterio de éxito: Operativa desatendida con capital real en cuenta margin/cash de Interactive Brokers.*

* [ ] **Conmutación a Entorno Real (`LIVE_REAL`):**
  - Configuración de puerto real 4001 en IB Gateway.
  - Comprobación de credenciales en `deploy/ib-gateway/.env.ibgateway` bajo permisos `0600`.
* [ ] **Cortafuegos de Riesgo Activo:**
  - Límite de pérdida diaria máxima activado (Daily Circuit Breaker).
  - Collar límite de seguridad fijado en 8 bps para evitar slippage en subastas de cierre.
* [ ] **Monitoreo Reforzado:**
  - Alerta inmediata a Signal ante cualquier intento de ejecución real.
  - Botón de pánico validado para liquidación de emergencia a mercado.
