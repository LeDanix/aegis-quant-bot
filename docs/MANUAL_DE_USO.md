# Manual de Uso y Guía Operativa de Aegis-Quant

Este documento describe la arquitectura, el funcionamiento de cada una de las pantallas de la interfaz web, los controles operativos y las directrices para operar el bot cuantitativo **Aegis-Quant (Modo 3 Élite · 6 Motores + VTS)** tanto en entorno simulado (*Paper Trading*) como en ejecución real en Interactive Brokers mediante la **Opción A (`Tradegate`)**.

---

## Índice de Contenidos

1. [Arquitectura General y Dinámica de Doble Contador](#1-arquitectura-general-y-dinámica-de-doble-contador)
   - [A. Dinámica de Doble Contador: Reloj 1 y Reloj 2](#a-dinámica-de-doble-contador-reloj-1-y-reloj-2)
   - [B. Árbol de Decisión Algorítmico y Jerarquía de Liquidez (A las 21:55 CET)](#b-árbol-de-decisión-algorítmico-y-jerarquía-de-liquidez-a-las-2155-cet)
2. [Sección 1: Inicio (Centro de Mando)](#2-sección-1-inicio-centro-de-mando)
3. [Sección 2: Cartera (Posiciones y Órdenes)](#3-sección-2-cartera-posiciones-y-órdenes)
4. [Sección 3: ETFs (Gráficas de Precios y Ficha Europea)](#4-sección-3-etfs-gráficas-de-precios-y-ficha-europea)
5. [Sección 4: Análisis (Auditoría Histórica 2007–2026 e IRPF)](#5-sección-4-análisis-auditoría-histórica-20072026-e-irpf)
6. [Sección 5: Sistema (Diagnóstico, Motores y Consola)](#6-sección-5-sistema-diagnóstico-motores-y-consola)
7. [Panel Superior de Configuración](#7-panel-superior-de-configuración)
8. [Preguntas Frecuentes y Dudas Clave](#8-preguntas-frecuentes-y-dudas-clave)
   - [A. ¿Por qué aparece una pérdida de -62,51 € si hice reset a $10.000?](#a-por-qué-aparece-una-pérdida-de--6251--si-hice-reset-a-10000)
   - [B. ¿Operamos en Dólares ($) o en Euros (€) en la realidad?](#b-operamos-en-dólares--o-en-euros--en-la-realidad)
   - [C. ¿Qué ocurre si pulso sincronizar fuera de la hora de mercado?](#c-qué-ocurre-si-pulso-sincronizar-fuera-de-la-hora-de-mercado)
   - [D. ¿Dónde se guardan las credenciales y cómo están blindadas frente a GitHub?](#d-dónde-se-guardan-las-credenciales-y-cómo-están-blindadas-frente-a-github)
   - [E. Auditoría Diaria Inteligente con IA (21:56 CET)](#e-auditoría-diaria-inteligente-con-ia-2156-cet)
   - [F. Estructura de Scripts CLI y Gestión Canónica con pyproject.toml](#f-estructura-de-scripts-cli-y-gestión-canónica-con-pyprojecttoml)

---

## 1. Arquitectura General y Dinámica de Doble Contador

Aegis-Quant es un sistema de inversión sistemática 100% autónomo que opera mediante una **Arquitectura de Doble Contador**, separando la generación de rentabilidad al cierre de la defensa continua frente a desplomes intradía:

### A. Dinámica de Doble Contador: Reloj 1 y Reloj 2

1. **Reloj 1 — Reloj Principal de Alfa (`15:55 America/New_York` / `21:55 Madrid`, 1 vez al día):**
   - Único momento del día autorizado para **abrir nuevas entradas tácticas (`M1`–`M6`)**, ejecutar **salidas por toma de beneficios consolidada** (`Close > SMA5`, `RSI(2) > 75`) y rebalancear el **Core Modo 3 Élite** (`SPY` / `QQQ` / refugios).
   - Ajusta dinámicamente las dos semanas anuales de desincronización horaria DST entre EE. UU. y Europa (`20:55 CET` vs `21:55 CET`), operando siempre en el pico de liquidez institucional y capturando íntegra la prima nocturna (*Overnight Drift*).
2. **Reloj 2 — Centinela Silencioso de Riesgo Intradía (`Cada 15 minutos`, `09:45–15:40 America/New_York`):**
   - Se activa en segundo plano de lunes a viernes únicamente cuando Wall Street está abierto y hay posiciones tácticas en cartera, **omitiendo deliberadamente los primeros 15 minutos de apertura (`09:30–09:44 NY`)** para evitar barridos artificiales de horquilla.
   - **Cero sobreoperativa:** Nunca abre compras intradía ni corta beneficios antes del cierre; vigila exclusivamente el nivel matemático `stop_price` (`ATR` en `M1/M2/M3/M5/M6` y *trailing stop* Donchian/`3xATR` en `M4`).
   - **Ejecución limpia y Cooldown Anti-Whipsaw:** Mientras el precio respeta el stop, el Centinela no ejecuta órdenes ni envía notificaciones. Si un desplome agudo intradía perfora el stop, liquida de inmediato **solo el tramo táctico afectado** (preservando intacto el tramo Core si comparten activo), envía un resumen `🔴 OPERACIÓN CERRADA` a Signal e impide recomprar ese motor durante el cierre de las `15:55 NY` de ese mismo día.
- **Vehículos de Inversión:** ETFs/ETPs UCITS de réplica física y acumulación negociados en la bolsa alemana **Tradegate Exchange (TGATE)** en **Euros (€)**, evitando la conversión de divisas en Interactive Brokers y cumpliendo al 100% la normativa europea PRIIPs / MiFID II.
- **Estructura de Capital:** Sin apalancamiento financiero, sin deuda y sin derivados sintéticos x3. La exposición total nunca supera el 100% del capital.

### B. Árbol de Decisión Algorítmico y Jerarquía de Liquidez (A las 21:55 CET)

A las **21:55 CET (15:55 Nueva York)**, el bot despierta y evalúa el mercado de forma secuencial y determinista. El siguiente árbol de decisión resume cómo se evalúan y activan los motores, cómo se calcula el peso de cada posición y **en qué circunstancias el capital se mantiene en liquidez/efectivo**:

```mermaid
flowchart TD
    Start["⏰ 21:55 CET: Escaneo Diario de Mercado"] --> Exits["1. ¿Hay salidas de posiciones abiertas?<br/>(Stop Loss ATR, Targets o Time Stops)"]

    Exits -->|Sí| ClosePos["Ejecutar salidas y liberar capital a Liquidez"]
    Exits -->|No| MacroCheck
    ClosePos --> MacroCheck["2. Filtro Macro: Curva VTS (VIX / VIX3M)"]

    MacroCheck -->|VTS >= 1.00: Backwardation| PanicRoute["⚠️ Pánico Institucional / Inversión de Curva"]
    MacroCheck -->|VTS < 1.00: Contango| NormalRoute["✅ Régimen Normal / Saludable"]

    %% RUTA PANICO
    PanicRoute --> CheckM5{"¿Colapso de VTS tras pico >= 1.00<br/>con RSI(2) < 45 y suelo de precio?"}
    CheckM5 -->|Sí| M5["⚡ MOTOR 5: Vol-Crush (LONG SPY/QQQ)<br/>Captura descompresión y flujo Vanna"]
    CheckM5 -->|No| BunkerCash["🛑 0% Bolsa Pasiva (Modo Búnker)<br/>👉 100% del Capital en Liquidez / Efectivo"]

    %% RUTA NORMAL: MOTORES TACTICOS
    NormalRoute --> EvalTactical["3. Evaluación Táctica M1-M6 (Prioridad #1)"]

    EvalTactical --> M1Check{"M1: ¿Close > SMA200<br/>y RSI(2) < 10?"}
    M1Check -->|Sí| M1["🎯 MOTOR 1: Pullback (LONG SPY/QQQ)<br/>Reversión a la media"]

    EvalTactical --> M2Check{"M2: ¿RSI(2) < 20 y VIX<br/>cayendo tras pico >= 20?"}
    M2Check -->|Sí| M2["📊 MOTOR 2: Divergencia VIX (LONG SPY/QQQ)<br/>Agotamiento de coberturas put"]

    EvalTactical --> M3Check{"M3 v2: ¿Rebote sobrecomprado<br/>bajo SMA200 o en Backwardation?"}
    M3Check -->|Sí| M3["📉 MOTOR 3: Bear Short (SHORT SPY/QQQ)<br/>Crisis Alpha"]

    EvalTactical --> M4Check{"M4: ¿Ruptura Donchian 20d<br/>con SMA50 > SMA200?"}
    M4Check -->|Sí| M4["⛏️ MOTOR 4: CTA Trend (LONG GLD/USO/ZS/TLT)<br/>Tendencias en materias primas y bonos"]

    EvalTactical --> M6Check{"M6: ¿Fin de mes T-1..T+4<br/>con RSI(2) < 35?"}
    M6Check -->|Sí| M6["📆 MOTOR 6: TOTM Flow (LONG SPY/QQQ)<br/>Flujo pasivo institucional"]

    %% SLOTS Y FILTRADO DE RIESGO
    M1 & M2 & M3 & M4 & M5 & M6 --> SlotCheck{"¿Hay slot libre (< 3 trades)<br/>y Liquidez Disponible >= 15%?"}
    SlotCheck -->|Sí| SizeKelly["Dimensionar vía Meta-Kelly (15% a 55% por activo)"]
    SlotCheck -->|No| RejectTrade["Descartar señal (Protección de sobreapalancamiento)"]

    SizeKelly --> OccupiedCap["Capital Táctico Asignado en Custodia"]
    RejectTrade --> CalcIdle
    M1Check & M2Check & M3Check & M4Check & M6Check -->|No cumple condición| CalcIdle
    OccupiedCap --> CalcIdle["4. Cálculo del Capital Ocioso Restante<br/>(100% - Capital Táctico Ocupado)"]

    %% CORE MODO 3 Y ASIGNACION DE LIQUIDEZ
    CalcIdle --> CheckIdleCap{"¿Queda Capital Ocioso >= 2%?"}
    CheckIdleCap -->|No| FullTactical["Cartera 100% copada por Motores Tácticos<br/>👉 LIQUIDEZ: 0%"]
    CheckIdleCap -->|Sí| CoreRegime["5. Asignación del Core Modo 3 Élite sobre Capital Ocioso"]

    CoreRegime --> RegSwitch{"Evaluación Macro de SPY y VIX"}

    RegSwitch -->|SPY > SMA50 y VIX < 21| CoreBull["🟢 Régimen Alcista Limpio:<br/>100% del ocioso a SPY (55-85%) y QQQ (15-45%)<br/>👉 LIQUIDEZ: 0%"]
    RegSwitch -->|SPY > SMA50 y VIX 21-24| CoreMod["🟡 Régimen Alcista Moderado:<br/>50% del ocioso a SPY<br/>👉 LIQUIDEZ: 50% del ocioso en Efectivo"]
    RegSwitch -->|SPY < SMA50: Defensivo| CoreDef["🟠 Régimen Defensivo (Ayer):<br/>0% en Bolsa Pasiva (hasta 30% a Oro si sube)<br/>👉 LIQUIDEZ: 70% a 100% del ocioso en Efectivo"]
    RegSwitch -->|VTS >= 1.00: Pánico| CoreCrisis["🔴 Régimen Crisis / Backwardation:<br/>0% en Bolsa Pasiva<br/>👉 LIQUIDEZ: 100% en Efectivo Preservado"]

    CoreBull & CoreMod & CoreDef & CoreCrisis & FullTactical & BunkerCash --> FinalBalance["💼 Cartera Consolidada = Tácticos + Core + Efectivo = 100%"]
```

#### Reglas de Prioridad y Gestión de Liquidez

1. **Prioridad Absoluta de los Motores Tácticos (M1 a M6):**
   - Son operaciones con asimetría positiva y alta probabilidad estadística. Si se detecta una señal válida, se le asigna entre el **15% y el 55%** del capital total (vía paridad de riesgo Meta-Kelly según la distancia al stop loss ATR).
   - Máximo 3 posiciones tácticas en paralelo (`max_slots = 3`) y nunca dos motores sobre el mismo activo a la vez.
   - Requiere un mínimo del **15% de liquidez disponible** en cuenta para poder entrar; si la liquidez es inferior, la nueva señal se descarta para proteger la cartera y nunca se desinvierte una posición previa de forma prematura.

2. **El Core Modo 3 Élite solo gestiona el Capital Ocioso:**
   - La suma de todas las posiciones (Tácticos + Core) **jamás supera el 100%** (0% apalancamiento, 0% deuda).
   - $\text{Capital Ocioso} = 100\% - \text{Capital Ocupado por Motores Tácticos}$.
   - Si los motores tácticos ocupan el 70% de la cuenta, el Core únicamente despliega sobre el 30% restante.

3. **¿Cuándo y por qué el capital permanece en Liquidez / Efectivo?:**
   - **En Régimen Defensivo (`BEAR_DEFENSIVE`):** Cuando el SPY cotiza por debajo de su media de 50 sesiones (`SMA50`), el Core apaga la exposición pasiva a renta variable (0%). Si ningún motor táctico activa señal de sobreventa, **entre el 70% y el 100% de la cuenta se mantiene en liquidez remunerada** para esquivar correcciones profundas.
   - **En Régimen de Volatilidad Moderada (`BULL_MODERATE_VOL`):** Si el VIX se sitúa entre 21 y 24, el Core solo despliega el 50% de la liquidez ociosa en SPY, reservando el otro **50% en efectivo**.
   - **En Pánico / Inversión de Curva (`BEAR_CRISIS_BACKWARDATION`):** Con $\text{VTS} \ge 1,00$, el sistema activa el **Modo Búnker** (0% en bolsa pasiva y 100% en liquidez preservada), salvo que se active el Motor 5 por colapso de volatilidad.

---

## 2. Sección 1: Inicio (Centro de Mando)

La pantalla de **Inicio** ofrece una visión ejecutiva inmediata del estado del sistema:

### A. Barra Superior de Estado
- **Indicador de Conexión:** Muestra si el bot está activo (verde) o pausado (ámbar), el modo de ejecución (`Automático 100%` o `Copiloto`) y el bróker conectado (`Paper Local`, `IBKR Paper` o `IBKR Real`).
- **Indicadores de los Dos Relojes y Sesión (`Reloj Alfa` + `Centinela Stops 15m` + `DST`):** Muestra la hora exacta del Reloj 1 (`15:55 NY`), el estado en vivo del **Reloj 2 Centinela Intradía** (`#pt-sentinel-badge`: armado fuera de ventana o en verde indicando cuántos stops vigila cada 15 min entre `09:45–15:40 NY`), y el semáforo de sesión abierta/cerrada en Wall Street junto al desfase horario DST.
- **Botón "Actualizar Datos":** Realiza una lectura segura y en tiempo real de las cotizaciones y saldos sin emitir órdenes jamás.
- **Botón "Pausar / Reanudar Bot":** Detiene la ejecución automática de ambos relojes.
- **Control de Emergencia ("Liquidar Cartera a Efectivo"):** Botón de pánico protegido por confirmación en 2 pasos que vende todas las posiciones abiertas a mercado en caso de evento imprevisto.

### B. Tarjetas de Patrimonio (KPIs)
- **Patrimonio Total:** Valor neto liquidativo de la cuenta (Efectivo + Valor de mercado de posiciones).
- **Capital Invertido:** Suma del valor de las posiciones actualmente en cartera.
- **Liquidez Disponible:** Saldo en efectivo disponible para rebalanceos o nuevos motores tácticos.
- **Drawdown Actual & Cortafuegos de Dos Niveles:** Porcentaje de caída desde el máximo histórico de la cuenta, protegido por el freno de nuevas compras tácticas (`-6.0%` en cuenta real) y el cortafuegos estructural de emergencia (`-15.0%`), permitiendo siempre la salida defensiva de stops del Centinela.

### C. Motores Tácticos en Vivo (M1–M6)
Muestra si hoy hay alguna señal táctica activa (Pullback, Divergencia VIX, Corto, CTA, Vol-Crush o Fin de Mes), el nivel exacto de **`Stop Centinela ($)`** vigilado cada 15 minutos en cada posición abierta, y la asignación resultante del núcleo Dual-Momentum (SPY y QQQ).

### D. Monitor de Régimen VTS (Estructura de Volatilidad)
- **Ratio VIX / VIX3M:** Mide la salud estructural del mercado.
  - **Ratio < 1.00 (Contango):** Régimen normal. La bolsa está en calma o tendencia alcista sana; el núcleo invierte al 100% en SPY/QQQ modulado por volatilidad.
  - **Ratio >= 1.00 (Backwardation):** Régimen de estrés o pánico sistémico. El escudo de volatilidad se activa, la bolsa pasiva pasa al 0% y el capital queda reservado para motores tácticos y activos refugio (Oro, Bonos, etc.).
- **Enlace directo a ETFs:** Permite saltar directamente a la sección interactiva de ETFs para analizar precios y medias.

---

## 3. Sección 2: Cartera (Posiciones y Órdenes)

Esta sección permite auditar en todo momento los activos que posee el bot:
- **Resumen Rápido:** Patrimonio, Invertido y Liquidez, con botón "Actualizar" para refrescar valoraciones sin enviar órdenes al bróker.
- **Posiciones Abiertas:** Tabla detallada que muestra el activo, ticker de bróker, dirección (`LONG` / `SHORT`), precio medio de compra, cotización actual, valor de mercado, peso porcentual en cartera y beneficio/pérdida no realizado (PnL latente).
- **Historial Reciente de Órdenes:** Registro cronológico de las últimas órdenes enviadas, indicando fecha, símbolo, lado (`BUY`, `SELL`, `SELL_SHORT`, `BUY_TO_COVER`), cantidad, precio de ejecución, motor que generó la orden y motivo de la decisión.

---

## 4. Sección 3: ETFs (Gráficas de Precios y Ficha Europea)

Dedicada al seguimiento visual y cuantitativo del universo de los 6 ETFs operados:
- **Selector Superior:** Permite elegir el ETF a visualizar (`SPY`, `QQQ`, `GLD`, `TLT`, `USO`, `ZS`/`SOYB`).
- **Tarjetas de Acceso Rápido:** 6 botones con cotización de cierre y variación diaria en tiempo real para cambiar de gráfico con un solo clic.
- **Indicadores Técnicos:**
  - Cotización actual y variación diaria.
  - Rentabilidad a 1 año y en lo que va de año (YTD).
  - Rango de 52 semanas (mínimo y máximo anual).
  - Régimen técnico: Tendencia `ALCISTA` (> SMA 200) o `BAJISTA` (< SMA 200) y oscilador `RSI(2)` de Wilder.
- **Gráfica Interactiva con ECharts:**
  - Alternador de tipo de gráfico: **Línea** suave con área sombreada o **Velas japonesas OHLC**.
  - Medias móviles institucionales: **SMA(50)** (ámbar) y **SMA(200)** (gris discontinuo).
  - Subgráfico de **Volumen Diario**.
  - Selectores de horizonte temporal: `1M`, `3M`, `6M`, `1A` (por defecto), `5A` y `Todo` (histórico completo desde 2006).
  - Zoom interactivo mediante rueda de ratón o gesto táctil de pellizco en móvil.
- **Ficha de Ejecución Europea (Opción A · Tradegate):** Muestra el ticker UCITS en Alemania (ej. `SPYL / SXR8`), código ISIN oficial, TER (comisión de gestión del fondo), bolsa (`Tradegate TGATE en EUR`) y motores del bot que lo operan.

---

## 5. Sección 4: Análisis (Auditoría Histórica 2007–2026 e IRPF)

Contiene la verificación científica del algoritmo durante los últimos 20 años de historia bursátil:

### Subpestaña 1: Equity y Motores
- Curva de capital compuesta que muestra el crecimiento auditado (2007–2026) de una cuenta base de **$10.000 hasta $638.949 brutos** (**$518.248 netos** descontando 5 bps de fricción en IBKR, **23,29% CAGR**, **Sharpe 1,75**) bajo la arquitectura de **Doble Contador**, superpuesta directamente contra la referencia de **Reloj Único 15:55 NY ($589.438 · Sharpe 1,39)** y frente al **S&P 500 Buy & Hold ($48.795 · 8,31% CAGR)**.
- Gráfica de Drawdown subyacente que demuestra cómo Aegis-Quant limita la caída máxima al **-16,28%** (mejorando el `-16,94%` sin Centinela intradía), frente al **-56,47%** sufrido por el S&P 500 en 2008.
- Selector de filtros por motor y visualización en escala lineal o logarítmica.

### Subpestaña 2: Estrategia (4 Módulos de Fundamentos + Fichas Interactivas M1–M6)
- **Bloque Superior (4 Módulos de Estudio):** Cuatro tarjetas interactivas clicables (`Arquitectura Híbrida Modo 3 Élite`, **`Dinámica de Doble Contador (Alfa + Centinela)`**, `Gestión de Capital y Resolución de Concurrencia`, y `Ejecución Real desde España y Fiscalidad`), con tablas empíricas 2007–2026, estudio de velas horarias y microestructura de la prima nocturna (*Overnight Drift*).
- **Bloque Inferior (6 Motores Tácticos M1–M6):** Cuadrícula simétrica 3x2. Al pasar el ratón (hover verde) o pulsar en cualquier tarjeta, se abre una **Ficha Técnica Detallada**:
1. **Fundamento Financiero y Microestructura:** Explicación rigurosa de por qué existe la anomalía y quién pierde el dinero que el motor captura.
2. **Ejemplo Práctico Real con Velas Japonesas:** Gráfica interactiva de un trade real del backtest (ej. QQQ en el crash del COVID de marzo 2020 con +5.16% en 24h, o Petróleo USO con +40.0% en 34 sesiones), mostrando vela de entrada, vela de salida y explicación de la operación.
3. **Reglas Algorítmicas:** Condiciones exactas de entrada y salida programadas en Python.
4. **Métricas Consolidadas (2007–2026):** Trades totales, tasa de acierto %, rentabilidad acumulada y profit factor.
5. **Acceso directo al Simulador:** Botón para ver todas las operaciones históricas de ese motor filtradas al instante.

### Subpestaña 3: Crisis y Robustez
- Comparativa en ciclos de estrés: Crisis Subprime 2008, Flash Crash 2010, Guerra Comercial 2018, COVID 2020 y Mercado Bajista 2022.
- Simulación Monte Carlo (1.000 trayectorias aleatorias con 8% de señales perdidas) para verificar la robustez estadística.
- Sensibilidad a costes de fricción (0 a 35 puntos básicos de spread y comisiones).
- Tabla de rentabilidad año a año con cálculo de Alpha generado frente al S&P 500.

### Subpestaña 4: Simulador e Histórico de 873 Operaciones
- Tabla completa y filtrable de todas y cada una de las **873 operaciones** ejecutadas por el modelo de Doble Contador desde 2007, con fecha de entrada, precio, stop asignado, fecha de salida, duración en días, resultado % y capital tras la operación.

### Subpestaña 5: Módulo Fiscal Automático AEAT / IRPF
Motor de liquidación tributaria oficial para inversores en España:
- **Criterio FIFO Oficial:** Convierte cada compra y venta a Euros mediante el tipo de cambio diario oficial publicado por el Banco Central Europeo (BCE).
- **Detector Automático de la Regla de los 2 Meses (`Art. 33.5.f LIRPF`):** Identifica automáticamente recompras dentro de la ventana de $\pm 60$ días naturales. Si aplica la regla, bloquea la minusvalía como "Diferida 2M" y calcula la fecha exacta en la que quedará desbloqueada tras permanecer 60 días sin posición en ese ISIN.
- **Casillas de Renta WEB (Apartado F2):** Agrupa ganancias y pérdidas por emisor de ETF, listas para copiar directamente en las casillas `0326` a `0335` del borrador de la AEAT.
- **Vigilancia del Modelo 720:** Monitoriza en tiempo real el saldo frente al umbral legal de 50.000 € en cuentas en el extranjero.
- **Exportación CSV:** Descarga un fichero compatible con Excel en España (UTF-8 con BOM y separador `;`) para entregar a la gestoría o archivar.

---

## 6. Sección 5: Sistema (Diagnóstico, Motores y Consola)

Diseñada para la supervisión técnica, configuración de motores y mantenimiento:

### A. Registro Operativo en Vivo (Logs en Tiempo Real)
Consola que muestra los eventos registrados por el bot con fecha, nivel (`INFO`, `WARN`, `ERROR`, `SUCCESS`) y mensaje descriptivo.

### B. Interruptores de Motores Tácticos (M1–M6)
Permite activar o desactivar individualmente cualquiera de los 6 motores.
- **Seguridad anti-toque accidental:** Si intentas desactivar un motor, se abre un diálogo modal de confirmación explicando qué supone desconectarlo.

### C. Consola Operativa y Diagnóstico
- **Forzar Escaneo y Rebalanceo:** Permite disparar la rutina de rebalanceo manualmente. Al pulsarlo, requiere confirmación modal expresa advirtiendo de que ejecutar fuera de las 21:55 CET evalúa precios intradía.
- **Simulador Rápido de Motores (Sandbox Paper):** Permite inyectar una señal sintética de cualquiera de los motores en la cuenta de Paper Trading para comprobar que las alertas y la cartera responden adecuadamente.
- **Reiniciar Saldo Paper Trading ($10.000):** Restablece el saldo simulado a $10.000 en efectivo. **Este botón se oculta automáticamente si el bróker configurado es real**, protegiendo la cuenta contra errores.

---

## 7. Panel Superior de Configuración

Accesible desde el botón **"Configuración"** en la barra superior:
1. **Proveedor de Ejecución:** Selección entre `Simulador Paper Local`, `Interactive Brokers Paper (:4002 · UCITS EUR)` o `Interactive Brokers Real (:4001 · UCITS EUR)`. Las credenciales de IBKR residen exclusivamente en `deploy/ib-gateway/.env.ibgateway` (`chmod 600`), aisladas de la web y de Git. Admite enrutamiento inteligente (`SMART`) para ejecución óptima de ETFs UCITS en parqués europeos (Tradegate, XETRA, etc.).
2. **Modo de Operación:**
   - `100% Automático`: El bot envía las órdenes al bróker automáticamente a las 21:55 CET.
   - `Modo Copiloto`: El bot genera la propuesta a las 21:55 CET, te envía una alerta por el canal activo (Signal o Telegram) y muestra un banner en la pantalla de Inicio para que apruebes las órdenes con un clic antes de enviarlas.
3. **Capital Asignado ($ / €):**
   - En Paper Trading define el saldo virtual de partida ($10.000).
   - En Trading Real fija el techo nocional máximo sobre el que el bot calculará los porcentajes de asignación (por ejemplo, si tienes 40.000 € en IBKR pero solo quieres destinar 15.000 € al bot).
4. **Parámetros de Riesgo:** Riesgo por operación (2.5%), límite de motores rápidos (55%), límite de motores CTA (40%), cortafuegos diario (-8%) y hora programada (21:55 CET).
5. **Arquitectura Dual de Notificaciones (Signal Messenger vs Telegram Bot API):**
   Aegis-Quant implementa un sistema multicanal desacoplado con conmutación en caliente mediante acordeón interactivo en la interfaz web:
   - **Exclusión mutua con persistencia inerte:** Solo un canal puede estar marcado como **Activo** simultáneamente (`active_channel: SIGNAL | TELEGRAM`). Sin embargo, los parámetros de ambos canales se almacenan y preservan íntegramente en `data/bot_live_config.json`. Al alternar entre ellos, la configuración del canal no seleccionado permanece guardada en estado inerte, lista para reactivarse con un simple clic sin tener que reintroducir credenciales.
   - **Canal 1: Signal Messenger (vía CallMeBot):**
     - Destinatario: Número de teléfono en formato internacional (`+34...`) o UUID de Signal.
     - URL Pasarela: Endpoint HTTP de la pasarela CallMeBot (`https://api.callmebot.com/signal/send.php`).
     - API Key: Clave personal de autorización de CallMeBot.
     - Botón **"Probar Signal"**: Realiza un envío inmediato de prueba para verificar la entrega sin alterar el estado guardado.
   - **Canal 2: Telegram Bot API (Conexión Directa HTTPS con soporte para Topics):**
     - Bot Token: Token de autenticación emitido por `@BotFather` para el bot del servidor.
     - Chat / Supergroup ID: Identificador del chat privado o supergrupo (ej. identificadores de supergrupo con prefijo `-100...`).
     - Topic Thread ID (Opcional): Permite canalizar las notificaciones directamente a un hilo temático específico dentro de un supergrupo organizado por foros (por ejemplo, Topic ID `4` para el topic dedicado a *AQ Trading Bot* dentro del centro de control del servidor).
     - Formato enriquecido: Mensajería con formato HTML semántico nativo para cotizaciones, tablas de rebalanceo y avisos de auditoría.
     - Botón **"Probar Telegram"**: Envía un mensaje de prueba al chat/topic configurado con respuesta instantánea de verificación en el panel.

---

## 8. Preguntas Frecuentes y Dudas Clave

### A. ¿Por qué aparece una pérdida de -62,51 € si hice reset a $10.000?

Esta duda es muy común. La pérdida **no proviene del botón de reset en sí**, sino de una venta real ejecutada en el simulador Paper Trading el 25 de octubre:
1. **Compra el 23-10-2026:** El bot compró 5,174 títulos de SPY a $773,09 (coste: $3.999,99 = **3.683,21 €** según el tipo de cambio oficial del BCE de 1,0860 USD/EUR).
2. **Venta el 25-10-2026:** La posición se cerró a $759,97 (ingreso: $3.932,08 = **3.620,70 €**).
3. **Cálculo Fiscal AEAT (FIFO en Euros):**
   $$\text{Ganancia / Pérdida} = 3.620,70 \text{ €} - 3.683,21 \text{ €} = \mathbf{-62,51 \text{ €}}$$

El botón de "Reset de Cuenta" restablece el saldo en efectivo de la cuenta virtual en `bot_live_state.json` a $10.000, pero el **Módulo Fiscal AEAT audita el libro contable inmutable** (`ledger_paper_trades.jsonl`). En dicho libro contable quedó registrada la transmisión patrimonial. De acuerdo con la Ley del IRPF española (artículo 33), esa pérdida de 62,51 € es real dentro del ejercicio fiscal 2026 y queda registrada para **compensarse con futuras plusvalías durante los próximos 4 años**.

Si deseas reiniciar también el libro contable de simulación a cero absoluto para comenzar limpio, basta con vaciar el fichero `data/ledger_paper_trades.jsonl`.

### B. ¿Operamos en Dólares ($) o en Euros (€) en la realidad?

- **En los modelos históricos y en Wall Street:** Se utilizan dólares ($) porque los índices S&P 500 y Nasdaq 100 cotizan originalmente en Nueva York en USD.
- **En la ejecución real desde España (Opción A · Tradegate):** **¡Operarás al 100% en EUROS (€)!**
  - Tu cuenta en Interactive Brokers estará denominada en **Euros**.
  - Comprarás réplicas UCITS europeas cotizadas en Euros en la bolsa alemana Tradegate (ejemplo: `SPYL` o `SXR8` de iShares para el S&P 500, `EQQQ` para el Nasdaq 100, etc.).
  - **Ventaja fiscal y operativa:** No pagas comisiones por cambio de divisa, eliminas el riesgo de fricción por spread de divisas y cumples directamente con la normativa de Hacienda, que exige liquidar el IRPF en Euros según la cotización oficial del BCE.

### C. ¿Qué ocurre si pulso sincronizar fuera de la hora de mercado?

El algoritmo de generación de alfa de Aegis-Quant está matemáticamente calibrado para evaluar entradas y tomas de beneficio sobre los precios de cierre diarios (**Reloj 1: 15:55 NY / 21:55 CET**), mientras que la protección ante caídas súbitas ya la ejecuta automáticamente el **Reloj 2 (Centinela Silencioso de Stops cada 15 minutos, 09:45–15:40 NY)**.
- Si fuerzas un rebalanceo completo a las 12:00 del mediodía o con Wall Street cerrado, los precios intradía pueden inducir compras prematuras antes de que termine la capitulación institucional, y además los spreads en Tradegate son más amplios fuera del solapamiento con EE. UU.
- Por esta razón, el botón de la pantalla de Inicio está configurado como **"Actualizar Datos"** (solo lectura de cotizaciones y saldos, sin riesgo de lanzar órdenes), y las alertas en Signal/Telegram se emiten automáticamente cada vez que el Reloj 1 o el Centinela cierran una operativa.
- El botón de rebalanceo manual se encuentra protegido en la sección **Sistema** bajo confirmación expresa, reservado únicamente para situaciones en las que el servidor haya estado apagado a las 21:55 CET y necesites forzar la ejecución al reanudarlo.

### D. ¿Dónde se guardan las credenciales y cómo están blindadas frente a GitHub?

Para no perder nunca de vista dónde residen las claves sin comprometer la seguridad:
1. **Ubicación única local:** Todas las credenciales editables desde la web (`mobile_phone`, `signal_apikey`, `telegram_bot_token`, `telegram_chat_id`, `telegram_thread_id`) se guardan exclusivamente en `data/bot_live_config.json` con permisos restringidos `-rw-------` (`0600`), ignorado en `.gitignore` y excluido del índice de Git.
2. **Enmascarado automático en la Web (`••••`):** Los endpoints `/api/live/status` y `/api/live/config` enmascaran cualquier clave sensible (mostrando solo los últimos caracteres para confirmar que está cargada). Si guardas otros ajustes en la web sin tocar los campos `••••`, el servidor conserva intactas las claves reales en disco.
3. **Candado Anti-Secretos en cada commit (`aegis_quant/live/secret_guard.py`):** Configurado en `.pre-commit-config.yaml` y en los flujos de CI/CD de GitHub Actions (`ci.yml`), inspecciona automáticamente cada `git commit` y aborta la operación si detecta archivos en vivo (`bot_live_config.json`, `.env`, `deploy/ib-gateway/.env.ibgateway`, `ibc*.ini`), plantillas JSON con claves rellenas, tokens de API/Telegram/Signal/GitHub o cualquier valor secreto activo de tu configuración local.
4. **Interactive Brokers (`IBKR`):** Las credenciales de acceso y 2FA (`IBKey`) nunca se escriben en `bot_live_config.json`; se autentican localmente en **IB Gateway** y el bot se conecta únicamente por socket interno (`127.0.0.1`).

### E. Auditoría Diaria Inteligente con IA (21:56 CET)

Para garantizar la integridad operativa absoluta entre el modelo matemático y la ejecución en el bróker, Aegis-Quant incorpora una rutina de auditoría post-mercado asistida por Inteligencia Artificial:
1. **Disparo Automático:** Se ejecuta de forma programada vía cron diario a las **21:56 CET** (exactamente un minuto después del escaneo y rebalanceo de cierre de las 21:55 CET) mediante el script `scripts/audit_ai_daily.py`.
2. **Motor de Razonamiento Desasistido (`agy -p`):** Invoca el CLI de Antigravity AI en modo no interactivo (`agy -p`), aprovechando modelos de lenguaje avanzados (Gemini Pro/Ultra) para auditar holísticamente:
   - **Conciliación de Órdenes:** Comprueba que las señales emitidas a las 21:55 coincidan con las ejecuciones registradas en el bróker o simulador.
   - **Consistencia de Custodia y Saldos:** Verifica que las posiciones abiertas y el efectivo en `bot_live_state.json` cuadren matemáticamente con el histórico inmutable del ledger (`ledger_paper_trades.jsonl`).
   - **Supervisión del Centinela Intradía:** Examina los registros del Reloj 2 en busca de salidas de emergencia o anomalías de volatilidad.
   - **Cumplimiento de Restricciones de Riesgo:** Confirma que no se haya violado el cortafuegos de drawdown ni los techos de asignación por motor Meta-Kelly.
3. **Difusión de Alertas:**
   - Si la auditoría concluye sin incidencias, registra un resumen sintético en el log del sistema y emite confirmación informativa.
   - Si detecta cualquier discrepancia de custodia, orden fallida o divergencia contable, genera de inmediato un informe detallado con nivel de severidad crítica y dispara una notificación urgente al operador a través del canal activo configurado (Signal o Telegram).

### F. Estructura de Scripts CLI y Gestión Canónica con pyproject.toml

A partir de la versión v0.9.1, el proyecto implementa un empaquetado profesional y una jerarquía de archivos estricta:
1. **Gestión Canónica de Dependencias (`pyproject.toml`):**
   - Se ha eliminado el fichero tradicional `requirements.txt` en cumplimiento del estándar moderno **PEP 621**.
   - Todas las dependencias principales (`numpy`, `pandas`, `fastapi`, `uvicorn`, `ib-async`, etc.) y las de desarrollo (`pytest`, `pytest-cov`, `ruff`) están centralizadas en `pyproject.toml`.
   - La instalación canónica se realiza mediante:
     ```bash
     pip install -e .          # Instalación de producción
     pip install -e ".[dev]"    # Instalación de desarrollo con tests y linters
     ```
   - Dependabot mantiene actualizadas automáticamente las versiones en `pyproject.toml` mediante Pull Requests periódicas.
2. **Directorio de Scripts CLI (`scripts/`):**
   Todos los ejecutables de soporte y mantenimiento se encuentran organizados en la carpeta `scripts/`, resolviendo la ruta raíz del repositorio de forma canónica (`BASE_DIR`):
   - `scripts/daily_scanner.py`: Ejecución manual o programada del escaneo y rebalanceo diario.
   - `scripts/main_backtest.py`: Motor de simulación cuantitativa e histórica (2007–2026).
   - `scripts/build_dashboard.py`: Compilador de artefactos y métricas para la interfaz web.
   - `scripts/audit_ai_daily.py`: Script de auditoría diaria con IA de las 21:56 CET.
   - `scripts/install_cron.sh`: Instalador de las tareas programadas crontab en el servidor Linux.
   - `scripts/migrate_paper_ledger.py`: Utilidad de migración y validación del libro contable.
3. **Lanzador de Escritorio (`iniciar_web.bat`):**
   Ubicado en la raíz del repositorio para permitir el arranque inmediato del dashboard web en entornos Windows con un simple doble clic, invocando el entorno virtual y arrancando Uvicorn en el puerto 8085.
4. **Documentación Centralizada (`docs/`):**
   Toda la documentación técnica, guías de usuario y planes de evolución residen en `docs/` (`MANUAL_DE_USO.md`, `ROADMAP.md`), manteniendo la raíz del repositorio despejada y estructurada.
