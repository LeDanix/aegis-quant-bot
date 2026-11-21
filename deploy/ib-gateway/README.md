# Despliegue Local de IB Gateway + IBC (Paper & Live)

Este directorio despliega **Interactive Brokers Gateway** junto con **IBC** en modo desatendido (*headless*) sobre Docker, escuchando **exclusivamente en `127.0.0.1`** dentro de tu Ubuntu Server.

## 1. Configuración de Credenciales Paper (`chmod 600`)

Cuando Interactive Brokers apruebe tu cuenta y actives tu usuario de Paper Trading (*Client Portal → Settings → Paper Trading Account*):

```bash
cd /media/myfiles/Dani/server_related/aegis-quant-bot/deploy/ib-gateway
nano .env.ibgateway
```

Rellena únicamente:
- `TWS_USERID=<tu_usuario_paper>`
- `TWS_PASSWORD=<tu_password_paper>`
- `TRADING_MODE=paper`

Verifica permisos restringidos:
```bash
chmod 600 .env.ibgateway
```

## 2. Arranque y Verificación del Conector

```bash
cd /media/myfiles/Dani/server_related/aegis-quant-bot/deploy/ib-gateway
docker compose up -d
docker compose logs -f --tail=80
```

Cuando veas en los logs que IBC ha completado el inicio de sesión, el socket estará disponible en `127.0.0.1:4002`.

> **Nota sobre tokens semanales de IBKR (`TWS_COLD_RESTART`):**
> Interactive Brokers caduca el token de Auto-Restart cada ~7 días. La plantilla `.env.ibgateway.example` incluye `TWS_COLD_RESTART=12:00`, que ordena a IBC realizar cada **domingo a las 12:00** (hora local) un reinicio completo con usuario y contraseña para renovar el token semanalmente (en cuentas reales conviene elegir una hora del domingo en la que tengas el móvil cerca para aprobar 2FA). Cada vez que modifiques `.env.ibgateway`, aplica los cambios con `docker compose up -d`.

> **IMPORTANTE para Cuenta Real (`LIVE_REAL`) — Regla de Sesión Única en IBKR:**
> Interactive Brokers **no permite** tener el mismo usuario conectado simultáneamente en IB Gateway y en IBKR Mobile / Portal Web (si abres IBKR Mobile con el mismo usuario, puedes expulsar la sesión del bot).
> Aunque `.env.ibgateway` fija `EXISTING_SESSION_DETECTED_ACTION=primary`, la solución definitiva recomendada por IBKR es crear un **segundo usuario gratuito** en *Client Portal → Settings → Users & Access Rights → Add User* (con permisos de Trading/API) dedicado exclusivamente al bot en `.env.ibgateway`. Así puedes consultar tu cuenta desde IBKR Mobile o la web con tu usuario principal sin desconectar jamás al bot.

## 3. Activar en el Centro de Mando Web (`:8085`)

1. Abre **Configuración** en la web de Aegis-Quant.
2. En **Bróker Activo**, elige **`Interactive Brokers Paper (IB Gateway · Puerto 4002)`**.
3. Pulsa **"Probar Conexión IBKR"** para confirmar la lectura de tu cuenta `DU...` y su saldo en Euros.
4. Guarda la configuración (recomendado iniciar en `Modo Copiloto` para la primera orden de prueba y pasar después a `100% Automático`).
