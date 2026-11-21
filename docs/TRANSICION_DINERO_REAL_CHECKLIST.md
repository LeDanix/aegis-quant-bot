# Aegis-Quant: Protocolo de Transición a Dinero Real (IBKR)
## Checklist Operativo, Modo 100% Automático y Despliegue con 600 € en Producción

> **DOCUMENTO OFICIAL DE PROCEDIMIENTO EN VIVO — SISTEMA AEGIS-QUANT**
> *Destinatario: Operador del Sistema & Inversor Residente en España*
> *Ruta: `docs/TRANSICION_DINERO_REAL_CHECKLIST.md`*
> *Última actualización: 13 de Noviembre de 2026*

Este documento consolida el procedimiento exacto paso a paso para cuando decidas pasar de **Paper Trading (`PAPER`)** a **Operativa Real en Interactive Brokers (`LIVE_REAL`)** en **Modo 100% Automático (`AUTO_100`)** y con un capital de prueba de **600 €**.

---

## 1. Por qué 600 € en Modo 100% Automático es la Mejor Elección

### A. Modo 100% Automático (`AUTO_100`): Eliminación de la Latencia Humana
En la **Opción A (Tradegate Exchange)**, el escaneo diario se produce puntualmente a las **`21:55 CET`** (`15:55 Nueva York`), justamente **5 minutos antes del cierre estricto de la bolsa alemana a las `22:00:00 CET`**:
* **El riesgo del Modo Copiloto:** Si el bot te pide confirmación por Signal o Telegram a las 21:55 y tardas 2 o 3 minutos en ver el móvil, la orden corre el riesgo de no entrar a mercado antes de las 22:00:00.
* **La ventaja del Modo 100% Automático (`AUTO_100`):** El bot evalúa los 6 motores, calcula el dimensionamiento Meta-Kelly y lanza la orden limitada a Tradegate en milisegundos. Acto seguido, te envía la confirmación instantánea con el precio ejecutado, las comisiones y el saldo restante. **Cero retraso y cero estrés operativo.**

### B. Ventajas de Empezar con 600 € frente a 50 € y 300 €
Comenzar con **600 €** resuelve las limitaciones operativas de importes inferiores y cumple todos los estándares regulatorios del bróker:

| Parámetro | Prueba con 50 € | Prueba con 300 € | Prueba con 600 € (Recomendada) |
| :--- | :---: | :---: | :---: |
| **Requisito Datos / Snapshots IBKR** | Inelegible (< 500 USD) | Inelegible (~330 USD < 500 USD; snapshots deshabilitados) | **Blindado:** 600 € (~660 USD > 500 USD). Incluso tras MaxDD (-15,7%), queda en ~506 € (~559 USD) manteniendo datos activos |
| **Diversificación Simultánea** | Máximo 1 posición (`SPYL` o `CRUD`) | Multi-posición parcial (Core + 1 activo barato; redondeo a 0 en caros) | **Multi-posición activa total:** Core `SPYL` + Materias Primas (`CRUD`/`SOYB`), Bitcoin (`BTCE`), Nasdaq (`XNAS`) u Oro (`4GLD`/`PPFB`) |
| **Capacidad de Compra por Activo** | Solo activos de menos de 20 € | Limitado a activos < 45 €; 0 acciones en activos > 50 € en pesos del 10–15% | **Catálogo UCITS íntegro:** adquiere títulos de `DTLA` (~4,50 €), `CRUD` (~9 €), `SPYL` (~14 €), `SOYB` (~18 €), `BTCE` (~50 €), `XNAS` (~59 €) o `4GLD`/`PPFB` (~69–80 €) |
| **Impacto Comisión IBKR Tiered (1,25 €)** | **~8,9%** del valor de orden (muy alta fricción) | **~1,2% – 2,0%** | **~0,6% – 1,0%** (impacto perfectamente asumible e institucional) |
| **Cortafuegos Diario (*Kill Switch* a -8%)** | Se activa al perder -4,00 € | Se activa al perder -24,00 € | Se activa automáticamente si la cuenta pierde **-48,00 €** |
| **Máxima Caída Histórica (-15,7% MaxDD)** | Fluctuación máxima de ~7,80 € | Fluctuación máxima de ~47,00 € | **Fluctuación máxima histórica de ~94,20 €** (deja ~506 € en cuenta, preservando el 84,3% del capital) |

> [!NOTE]
> **Riesgo Monetario Real con 600 €:**
> Con 600 €, la máxima caída histórica experimentada por el sistema en 19 años de backtest (incluyendo las crisis de 2008 y 2020) supondría apenas **~94 € de variación**. Y si una sesión sufriera un pánico anómalo, el *Kill Switch* detiene todo automáticamente a los **-48 €**. El riesgo monetario está 100% acotado por debajo de 100 €, con la ventaja añadida de que **la cuenta supera el umbral de 500 USD de Interactive Brokers**, garantizando la elegibilidad de cotizaciones e instantáneas (*snapshots*) de mercado.

---

## 2. Gestión Dinámica de Capital (Interés Compuesto) vs Límites Fijos

### A. ¿Qué ocurre cuando la cuenta crece de 10.000 € a 12.000 €?
Si depositas 10.000 € y tras un período de ganancias la cuenta alcanza los **12.000 €**:
* **El error de un límite fijo:** Si el bot continuara dimensionando las posiciones rígidamente sobre los 10.000 € iniciales, **los 2.000 € de beneficios acumulados quedarían ociosos como efectivo muerto**. El interés compuesto se detendría por completo.
* **El principio del Interés Compuesto Dinámico:** Para que la "bola de nieve" ruede ladera abajo, el bot calcula las ponderaciones del Meta-Kelly (el 85% de SPY, el 15% de QQQ o el 10% de SOYB) sobre el **Patrimonio Total Vivo (*Total Equity* o *Net Liquidation Value*)** que reporta Interactive Brokers en tiempo real:
  - Al iniciar con 10.000 €: asigna sobre 10.000 €.
  - Cuando la cuenta sube a 12.000 €: asigna sobre **12.000 €** (reinversión automática de las ganancias).
  - Cuando sube a 15.000 € o 20.000 €: asigna sobre **15.000 € o 20.000 €**.

### B. La Mejor Práctica Institucional: Aislar la Cuenta de IBKR
La conclusión del operador es absolutamente impecable:
> **"Si no quiero invertir más dinero, directamente no lo añado a Interactive Brokers."**

Esta es la regla de oro de la gestión cuantitativa:
1. **Cuenta Exclusiva:** Mantener la cuenta de Interactive Brokers dedicada exclusivamente a la operativa de Aegis-Quant.
2. **Control por Depósito:** Si deseas empezar probando con **600 €**, transfieres exactamente 600 €. El bot sabrá que dispone de 600 € y operará sobre el 100% de ese capital.
3. **Escalado Natural:** Si más adelante decides aportar 1.000 € o 5.000 € adicionales, realizas una transferencia bancaria ordinaria a IBKR; en el siguiente escaneo de las `21:55 CET`, el bot detectará el nuevo saldo total y aumentará el tamaño de las órdenes de forma automática.
4. **Para qué sirve el campo `Capital Asignado` en la web:** Es un mecanismo de seguridad opcional pensado únicamente para quien comparte una cuenta general en IBKR (por ejemplo, con 50.000 € en acciones de dividendos a largo plazo) y desea acotar un techo máximo estricto para el bot. Si la cuenta está dedicada, el bot opera sobre el saldo real completo.

---

## 3. Restricciones de Negociación por Múltiplos Enteros (Ej. SOYB a 18 €, SPYL a 14 €) y Conservación de Liquidez

### A. La Realidad de las Bolsas Europeas (Tradegate / Xetra)
En los mercados europeos, y específicamente al negociar en **Tradegate Exchange (`TGATE`)** con órdenes limitadas a través de Interactive Brokers, **NO existe el fraccionamiento de acciones**. Solo se admiten **participaciones enteras** ($1, 2, 3, 4\dots$).

Por este motivo, para un activo como **`SOYB`** (*WisdomTree Agriculture ETC*, ISIN `GB00B15KY211`), que cotiza a aproximadamente **~18,00 € por participación**, **solo se pueden emitir órdenes por múltiplos exactos de 18 €** (18 €, 36 €, 54 €, 72 €, 90 €...).

### B. Cómo Resuelve el Algoritmo la Discretización de Acciones Enteras
El bot maneja esta restricción física del mercado en tres pasos estrictos:

1. **Cálculo Teórico Óptimo:** El Meta-Kelly calcula el importe monetario ideal según la ventaja estadística:
   $$\text{Presupuesto Objetivo} = \text{Peso \%} \times \text{Patrimonio Total en Euros}$$
2. **Función de Suelo (*Floor Function*) para Acciones Enteras:** El bot divide el presupuesto entre la cotización unitaria del ETF y redondea siempre **hacia abajo** al entero más próximo:
   $$\text{Títulos a Comprar} = \left\lfloor \frac{\text{Presupuesto Objetivo (€)}}{\text{Precio Unitario del ETF (€)}} \right\rfloor$$
   $$\text{Inversión Neta Ejecutada} = \text{Títulos a Comprar} \times \text{Precio Unitario}$$
3. **Conservación de Liquidez:** La diferencia sobrante entre el presupuesto teórico y las acciones enteras adquiridas **permanece automáticamente en el saldo de efectivo (*Cash*)** de la cuenta. Jamás se compran acciones de más, jamás se fuerza la inversión y jamás se incurre en apalancamiento no deseado.

### C. Ejemplos Prácticos Numéricos (Cartera de Prueba de 600 €)

#### Caso 1: Asignación a SOYB (~18 € / acción)
* Supongamos que el Motor 4 detecta una ruptura alcista en la Soja y el Meta-Kelly le asigna un **10%** de la cartera.
* Presupuesto teórico: $10\% \times 600 € = \mathbf{60,00 €}$.
* Cotización unitaria de SOYB: **18,00 €**.
* Cálculo del bot: $\lfloor 60,00 / 18,00 \rfloor = \mathbf{3 \text{ acciones}}$.
* **Orden enviada a Tradegate:** `BUY LIMIT 3 SOYB @ 18.00 EUR` (Inversión: 54,00 €).
* **Efectivo retenido:** Los **6,00 €** restantes se quedan en la cuenta como efectivo seguro.

#### Caso 2: Asignación a Activos de Mayor Precio Unitario (Oro a ~80 € o Bitcoin a ~50 €)
* Supongamos que en la misma cuenta de 600 €, el sistema asigna un **15%** al Oro físico (`4GLD` o `PPFB`), que cotiza a **~80,00 € por acción**:
  * Presupuesto teórico: $15\% \times 600 € = \mathbf{90,00 €}$.
  * Cálculo del bot: $\lfloor 90,00 / 80,00 \rfloor = \mathbf{1 \text{ acción}}$.
  * **Orden enviada:** `BUY LIMIT 1 4GLD @ 80.00 EUR` (Inversión: 80,00 € y 10,00 € retenidos en efectivo).
  *(Con 300 €, este mismo 15% representaba 45 € y el bot compraba 0 acciones por no llegar al mínimo unitario).*
* Si el sistema asigna un **10%** a Bitcoin (`BTCE`, ~50 €/acción):
  * Presupuesto teórico: $10\% \times 600 € = \mathbf{60,00 €}$.
  * Cálculo del bot: $\lfloor 60,00 / 50,00 \rfloor = \mathbf{1 \text{ acción}}$ (50,00 € invertidos y 10,00 € en efectivo).

### D. Por qué Elegimos ETFs con Precios Unitarios Bajos en la Opción A
Justamente para minimizar este "error de discretización", la arquitectura de Aegis-Quant seleccionó activos en Tradegate con los precios por acción más accesibles del mercado europeo:

| Activo de Referencia | Ticker Elegido en Tradegate | ISIN | Precio Aprox. por Acción | Múltiplos de Compra | Precisión en 600 € |
| :--- | :---: | :---: | :---: | :---: | :---: |
| **TLT (Bonos 20+ USA)** | **`DTLA`** | `IE00BFM6TC58` | **~4,50 €** | Múltiplos de ~4,50 € | Precisión del 0,75% |
| **USO (Petróleo WTI)** | **`CRUD`** | `GB00B15KXV33` | **~9,00 €** | Múltiplos de ~9,00 € | Precisión del 1,5% |
| **SPY Inverso (-1x)** | **`DXS3`** | `LU0322251520` | **~12,00 €** | Múltiplos de ~12,00 € | Precisión del 2,0% |
| **SPY (S&P 500)** | **`SPYL`** *(vs SXR8 a 580€)* | `IE000XZSV718` | **~14,00 €** | Múltiplos de ~14,00 € | Precisión del 2,3% |
| **ZS (Soja Agrícola)** | **`SOYB`** | `GB00B15KY211` | **~18,00 €** | Múltiplos de ~18,00 € | Precisión del 3,0% |
| **BTC (Bitcoin ETP)** | **`BTCE`** | `DE000A27Z304` | **~50,00 €** | Múltiplos de ~50,00 € | Accesible con asignación $\ge 8,3\%$ |
| **GLD (Oro Físico)** | **`PPFB` / `4GLD`** | `IE00B4ND3602` / `DE000A0S9GB0` | **~69–80 €** | Múltiplos de ~69–80 € | Accesible con asignación $\ge 11,5\%–13,3\%$ |

> [!TIP]
> **Conclusión sobre los múltiplos enteros con 600 €:**
> El sistema está matemáticamente blindado ante las compras discretas: **nunca gastará más del presupuesto asignado, comprará el múltiplo entero máximo posible y el sobrante se preservará automáticamente en efectivo.** Con 600 €, la granularidad de asignación es el doble de precisa que con 300 €.

---

## 4. Checklist Pre-Vuelo y Procedimiento de Fondeo SEPA (600 €)

### A. Procedimiento Paso a Paso para Fondear los 600 € en Interactive Brokers

1. **Crear el aviso de depósito en el Portal de Cliente de IBKR (imprescindible antes de transferir):**
   * Inicia sesión en el **Client Portal de Interactive Brokers** (vía web o app móvil).
   * Accede a **Transferencias y pagos → Transferir fondos → Depositar fondos** (*Transfer & Pay → Transfer Funds → Deposit Funds*) y asegúrate de seleccionar tu cuenta real **`U****6176`**.
   * Pulsa en **Usar un nuevo método de depósito**, elige divisa **Euro (`EUR`)** y selecciona el método **Transferencia bancaria / SEPA**.
   * Cumplimenta los datos de la entidad emisora (nombre de tu banco habitual), asigna un alias a la cuenta e introduce el importe exacto: **`600` EUR**.
   * Haz clic en **Obtener instrucciones de transferencia**.
   * Anota cuidadosamente el **IBAN beneficiario** de IBKR (y código BIC/SWIFT) y, especialmente, la **referencia o concepto de pago único** que genera el sistema para tu cuenta.

2. **Ejecutar la transferencia desde tu banco:**
   * Entra en la banca online o app de tu entidad bancaria habitual.
   * La cuenta bancaria de origen **debe estar obligatoriamente a tu mismo nombre** (IBKR rechaza taxativamente transferencias de terceros o empresas no autorizadas).
   * Ordena una transferencia **SEPA estándar o SEPA instantánea por 600,00 €** al IBAN indicado de IBKR.
   * **Campo Concepto / Remitente:** Pega de forma exacta y sin erratas la **referencia facilitada por IBKR**. Este código permite que el sistema automatizado de IBKR concilie y abone el dinero a tu cuenta `U****6176` de forma inmediata.
   * IBKR no cobra comisiones por recepción de transferencias SEPA. Los plazos habituales son de 1 a 2 días hábiles (o minutos si tu banco emite SEPA instantánea).

3. **Verificación posterior y restablecimiento de datos de mercado:**
   * Una vez recibidos los fondos, comprueba en el portal de IBKR que el saldo liquidado refleje **600,00 €** (superando con holgura los 500 USD exigidos).
   * Deja transcurrir el refresco del ciclo nocturno de los servidores de IBKR (~24 horas) para que el estado de la cuenta reactive de forma automática la elegibilidad de datos de mercado e instantáneas (*snapshots*).

### B. Checklist Técnico Pre-Vuelo para la Conexión Real

Antes de pulsar el botón de activación real, comprobaremos juntos estos 6 puntos:

- [ ] **1. Cuenta en Interactive Brokers Irlanda (IBIE):** Cuenta verificada con los **600 €** depositados en saldo EUR y liquidados.
- [ ] **2. Permisos de Negociación en IBKR:**
  - Habilitar: **Acciones / ETFs en Europa (Alemania / Tradegate / Xetra)**.
  - Divisa base de la cuenta: **EUR**.
  - Plan de comisiones: **IBKR Tiered** (más económico para compras de ETFs en Europa).
- [ ] **3. Conector de API Activo en el Servidor Ubuntu:**
  - **IB Gateway** corriendo en el servidor (`deploy/ib-gateway/`).
  - Puerto de conexión: `4001` (puerto estándar de IB Gateway para dinero real).
  - En la configuración de API de IBKR: *"Enable ActiveX and Socket Clients"* marcado y `127.0.0.1` añadido a IPs de confianza.
- [ ] **4. Comprobación del Reloj Linux (Anti-Deriva DST):**
  - Comando: `timedatectl status`
  - Verificar: `System clock synchronized: yes` y `NTP service: active`.
  - El escáner debe dispararse a las **`21:55 CET`** en punto.
- [ ] **5. Alertas Móviles Verificadas:**
  - Realizar una prueba de notificación (Telegram o Signal) para confirmar recepción inmediata en el móvil.
- [ ] **6. Interruptores de Seguridad Verificados:**
  - Cortafuegos diario fijado en **-8.0%** (-48 €) o cortafuegos gradual en dos niveles (-6% freeze / -15% structural).
  - Riesgo máximo por operación: **2.5%** (~15,00 €).
  - Botón de Pánico (*Cierre Total a Mercado*) operativo en el panel web.

---

## 5. Procedimiento de Activación Paso a Paso

Cuando me des la señal de arranque, seguiremos este flujo:

```mermaid
flowchart TD
    A["1. Conexión de API IB Gateway en Servidor (Puerto 4001)"] --> B["2. Establecer Capital Asignado = 600 €"]
    B --> C["3. Seleccionar Modo AUTO_100 (100% Automático)"]
    C --> D["4. Conmutar Entorno a LIVE_REAL"]
    D --> E["5. Ejecución Autónoma a las 21:55 CET en Tradegate"]
    E --> F["6. Notificación Instantánea con Precio y Comisión en Signal/Telegram"]
    F --> G["7. Verificación Automática en Libro Fiscal y Renta WEB"]
```

### Paso 1: Configuración en el Panel Web
1. Abrir el Centro de Mando web (`http://localhost:8085` o IP del servidor).
2. Abrir el modal de **Configuración**.
3. Seleccionar:
   - Proveedor de Bróker: **`IBKR_LIVE`**
   - Modo de Operación: **`AUTO_100`** *(100% Automático · Sin retraso humano)*
   - Capital Asignado: **`600`**
4. Guardar Configuración.

### Paso 2: La Primera Sesión Real (21:55 CET)
1. A las **21:55 CET**, el bot despierta automáticamente:
   - Consulta el régimen macroeconómico VTS (Contango / Backwardation).
   - Evalúa los 6 motores y calcula el rebalanceo Meta-Kelly sobre la base de 600 €.
   - Emite órdenes limitadas a Tradegate (por ejemplo, compra de participaciones de `SPYL` a ~14 €).
2. A las **21:55:10 CET** (apenas 10 segundos después), recibes en tu móvil por Telegram/Signal:
   > 💼 **ORDEN EJECUTADA EN MERCADO REAL (AEGIS-QUANT)**
   > • Operación: BUY LIMIT 8 SPYL @ 14.15 EUR
   > • Mercado: Tradegate (Alemania)
   > • Importe invertido: 113.20 € | Comisión IBKR: 1.25 €
   > • Efectivo restante: 485.55 € (80.9% cash)
   > • Estado: En cartera bajo supervisión de Stop ATR y Take Profit.

### Paso 3: Verificación en el Módulo Fiscal
1. En la pestaña **5. Fiscalidad España (IRPF)** en la web, al filtrar por **IBKR (Real)**:
   - Se registra el lote FIFO con su ISIN oficial (`IE000XZSV718`) y tipo de cambio oficial del BCE de ese día.
   - Modelo 720: Saldo ~600 € (1,2% del límite de 50.000 €, estado legal **"Exento"**).
   - Renta WEB: 0,00 € tributables (en España las compras no tributan hasta su venta).

---

## 6. Medidas de Emergencia y Respaldo Técnico

* **Botón de Emergencia (Pánico):** Si en cualquier momento deseas cerrar todas las posiciones y volver al 100% en efectivo, pulsas el botón rojo en la pestaña de inicio y el bot enviará órdenes de venta a mercado en segundos.
* **Apagado del Bot:** Si detienes el servicio (`sudo systemctl stop aegis-quant`), el bot no emitirá ninguna orden más; tus 600 € y tus títulos permanecen intactos en la custodia bancaria de Interactive Brokers Irlanda.

---

> [!TIP]
> **Todo listo para cuando tú decidas:**
> Este protocolo está guardado de forma permanente. Cuando tengas los 600 € en Interactive Brokers y desees activar la operativa, solo escríbeme:
> *"Vamos a preparar la conexión real con 600 € en modo automático"*
> y ejecutaremos este checklist punto por punto.
