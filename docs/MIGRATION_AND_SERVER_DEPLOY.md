# Guía Integral de Despliegue, Migración y Auditoría IA 24/7

Esta guía documenta la infraestructura completa de **Aegis-Quant Bot**, los procesos de los que depende y el procedimiento automatizado para migrar o montar el proyecto en un nuevo servidor Ubuntu desde cero con un único comando.

---

## 1. Mapa de Procesos del Sistema (Arquitectura 24/7)

El ecosistema operativo se compone de cuatro subsistemas desacoplados y auto-recuperables:

```mermaid
flowchart TD
    subgraph Servidor Ubuntu 24/7
        A["aegis-quant.service (Systemd :8085)"] -->|Telemetría y Órdenes| B["aegis-ib-gateway (Docker :4002 / :4001)"]
        A -->|Alertas Operativas| C["Signal Messenger (CallMeBot)"]
        D["Crontab (21:56 CET L-V)"] -->|Disparo Automático| E["scripts/audit_ai_daily.py"]
        E -->|Razonamiento IA| F["Antigravity CLI (agy -p)"]
        F -->|Veredicto y Soluciones| C
        G["VPN Tailscale"] -->|Acceso Móvil Seguro| A
    end
```

| Proceso / Servicio | Tipo | Función | Puerto / Horario |
| :--- | :--- | :--- | :--- |
| **`aegis-quant.service`** | Servicio `systemd` | Centro de Control Web, Motor de Ejecución 21:55 CET y Centinela Intradía cada 15 min. | `127.0.0.1:8085` / Tailscale |
| **`aegis-ib-gateway`** | Contenedor `Docker` | Pasarela oficial de Interactive Brokers con auto-reconexión y socat en loopback. | `127.0.0.1:4002` (Paper)<br>`127.0.0.1:4001` (Live) |
| **Auditoría Diaria IA** | Tarea `Crontab` | Script inteligente que evalúa la sesión con la IA de Antigravity (`agy`) y envía veredicto a Signal. | Lunes a Viernes a las **21:56 CET** (`20:56 UTC`) |
| **Tailscale VPN** | Demonio del OS | Red privada segura para acceder desde el móvil sin abrir puertos al router. | `http://<tailscale-ip>:8085` |

---

## 2. Migración a un Servidor Nuevo en 3 Pasos

Si en el futuro cambias de máquina o proveedor en la nube (ej. Hetzner, OVH, AWS, DigitalOcean o mini PC local):

### Paso 1: Clonar el repositorio
```bash
git clone https://github.com/tu-usuario/aegis-quant-bot.git
cd aegis-quant-bot
```

### Paso 2: Credenciales iniciales
1. **Interactive Brokers Gateway:**
   ```bash
   cp deploy/ib-gateway/.env.ibgateway.example deploy/ib-gateway/.env.ibgateway
   nano deploy/ib-gateway/.env.ibgateway
   ```
   *Rellena tu usuario y contraseña de IBKR (`TWS_USERID` y `TWS_PASSWORD`).*

2. **Configuración del Bot (opcional, si no usas la web):**
   ```bash
   cp data/bot_live_config.example.json data/bot_live_config.json
   ```

### Paso 3: Ejecutar el Instalador Todo-en-Uno
```bash
sudo bash deploy/install_ubuntu.sh
```

El script [`deploy/install_ubuntu.sh`](file:///media/myfiles/Dani/server_related/aegis-quant-bot/deploy/install_ubuntu.sh) se encargará de:
1. Instalar dependencias del sistema operativo (`python3-venv`, `docker`, `docker-compose-v2`, `curl`, `jq`).
2. Crear el entorno virtual `.venv` e instalar el proyecto y todas sus dependencias desde `pyproject.toml` (`pip install -e .`).
3. Levantar el contenedor Docker de Interactive Brokers Gateway en segundo plano.
4. Crear, habilitar e iniciar el servicio `aegis-quant.service` para arranque 24/7.
5. Inscribir la regla en `crontab` para que la **Auditoría Diaria con IA** se ejecute a las 21:56 CET.
6. Probar la conectividad local y mostrarte las URLs de acceso.

---

## 3. Funcionamiento de la Auditoría Diaria con IA (`audit_ai_daily.py`)

Ubicación: [`scripts/audit_ai_daily.py`](file:///media/myfiles/Dani/server_related/aegis-quant-bot/scripts/audit_ai_daily.py)

### Ciclo de Ejecución
1. **Momento:** Se dispara a las **21:56 CET** (1 minuto tras el escaneo de cierre del bot).
2. **Espera de gracia:** Si el bot está ocupado ejecutando las órdenes del cierre, el script espera hasta 45 segundos para garantizar que el escaneo haya finalizado completamente.
3. **Telemetría viva:** Captura los registros de `journalctl`, consulta `/api/live/status`, las órdenes recientes y la custodia real en IBKR.
4. **Razonamiento con IA:** Pasa la telemetría al modelo de IA de Antigravity (`agy -p`), que analiza:
   * Si las señales tácticas se tradujeron en órdenes.
   * Si IBKR aceptó o rechazó las órdenes.
   * Si la custodia en IBKR está 100% cuadrada con el modelo.
5. **Veredicto a Signal:** Envía al instante un mensaje estructurado:
   * 🟢 **PASS:** Cierre nominal, operaciones ejecutadas o reposo justificado.
   * 🟡 **WARN:** Advertencias leves o falta de datos no críticos.
   * 🔴 **FAIL:** Orden descartada, rechazada o divergencia de custodia. Incluye la **causa raíz** y los **pasos exactos de solución**.
6. **Historial persistente:** Registra cada veredicto en `data/audit_ai.log`.

### Cómo probar la auditoría en cualquier momento
Puedes lanzar una auditoría manual sin esperar a las 21:56 CET:

* **Modo simulación (sin enviar a Signal):**
  ```bash
  ./scripts/audit_ai_daily.py --dry-run
  ```
* **Modo real (enviando informe a Signal):**
  ```bash
  ./scripts/audit_ai_daily.py
  ```

---

## 4. Comandos de Gestión y Mantenimiento

* **Ver estado del bot web:**
  ```bash
  sudo systemctl status aegis-quant
  ```
* **Ver logs del bot en tiempo real:**
  ```bash
  sudo journalctl -u aegis-quant -f
  ```
* **Ver logs de Interactive Brokers Gateway:**
  ```bash
  docker logs -f aegis-ib-gateway
  ```
* **Ver historial de auditorías IA:**
  ```bash
  cat data/audit_ai.log
  ```
* **Comprobar crontab programado:**
  ```bash
  crontab -l
  ```
