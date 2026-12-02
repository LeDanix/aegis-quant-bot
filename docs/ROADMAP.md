# Hoja de Ruta (Roadmap) — Aegis-Quant

Plan estratégico de transición desde la fase de simulación hasta la operativa con capital real en Interactive Brokers.

```mermaid
flowchart LR
    A["v0.9.3 (Hoy)\nM3 v2, IBKR Hardening & UI\nPaper Trading IBKR"] --> B["v0.9.5 (Validación)\nValidación en Sombra\n0 Discrepancias"]
    B --> C["v1.0.0 (Producción)\nDinero Real\nProducción IBKR Live"]
```

---

## 🎯 Hito 1: v0.9.0 – v0.9.3 — Beta Institucional, M3 v2, Resiliencia IBKR y CI/CD (Alcanzado · 2026-11-21)
* [x] **Motor 3 Corto en Crisis v2 y Unificación Web (v0.9.3):** Entradas rápidas en Backwardation bajo `SMA(50)`, tope calibrado del 45%, mitigación de Error 326 (`clientId`), custodia UCITS + `SettledCash` endurecida y métricas/versión unificadas en toda la plataforma.
* [x] **Conexión IBKR Paper Trading:** Pasarela operativa mediante contenedor Docker `aegis-ib-gateway` en puerto 4002.
* [x] **Enrutamiento SMART:** Mitigación del Error 10311 y compatibilidad con negociación nocturna UCITS.
* [x] **Auditoría Diaria con IA (21:56 CET):** Razonamiento automatizado con `agy -p` y alertas a Signal/Telegram.
* [x] **Integración Multicanal Telegram & Signal (v0.9.2):** Bot API con soporte de Topics y selector interactivo con persistencia inerte.
* [x] **Rediseño Sobrio e Institucional (v0.9.2):** Cero emojis y directrices de UI fijadas en `GEMINI.md`.
* [x] **Infraestructura GitHub & CI/CD Automatizado (v0.9.2):** Workflows de GitHub Actions (`ci.yml`, `release.yml`), reglas de contribución y gestión de incidencias.
* [x] **Arquitectura y Limpieza Institucional (v0.9.1):** Reubicación de scripts en `scripts/`, unificación PEP 621 en `pyproject.toml` y eliminación de artefactos estáticos obsoletos.

---

## 🔍 Hito 2: v0.9.5 — Validación en Sombra (Fecha Objetivo: 2026-12-18 · 10 Sesiones Limpias)
*Criterio de éxito: 10 sesiones consecutivas de mercado (Lunes a Viernes, tras el endurecimiento de ejecución y alertas del 02-12-2026) sin intervención manual ni errores.*

* [ ] **Cero discrepancias de custodia:** 100% de conciliación entre el estado local y la cartera en Interactive Brokers (incluyendo cortos `M3` vía `DXS3`).
* [ ] **Tasa de ejecución al 100%:** Todas las órdenes disparadas a las 21:55 CET deben ejecutarse sin rechazos de enrutamiento (`Warning 399` / `Error 10311` / `Error 201`) ni collar límite excedido.
* [ ] **Supervisión de Auditoría IA y Alertas Telegram:** Registrar 10 informes diarios consecutivos con veredicto 🟢 PASS y entrega 100% fiable en Telegram.
* [ ] **Estabilidad del Servicio Systemd:** `aegis-quant.service` con 0 reinicios anómalos o fugas de memoria.
* [ ] **Verificación de la versión 0.9.5:** Congelación de código y auditoría previa al paso a producción.

---

## 🚀 Hito 3: v1.0.0 — Conexión a Dinero Real (Fecha Objetivo: 2026-12-28 · Aplazado +3 Semanas)
*Criterio de éxito: Operativa desatendida con capital real en cuenta Cash (al contado, 0% apalancamiento) de Interactive Brokers, únicamente tras superar el Hito 2 al 100%.*

* [ ] **Conmutación a Entorno Real (`LIVE_REAL`):**
  - Configuración de puerto real 4001 en IB Gateway.
  - Comprobación de credenciales en `deploy/ib-gateway/.env.ibgateway` bajo permisos `0600`.
* [ ] **Cortafuegos de Riesgo Activo:**
  - Límite de pérdida diaria máxima activado (Daily Circuit Breaker).
  - Collar límite de seguridad fijado en 8 bps para evitar slippage en subastas de cierre.
* [ ] **Monitoreo Reforzado:**
  - Alerta inmediata a Signal ante cualquier intento de ejecución real.
  - Botón de pánico validado para liquidación de emergencia a mercado.
