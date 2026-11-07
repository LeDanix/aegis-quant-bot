#!/usr/bin/env bash
# ==============================================================================
# Instalador y Desplegador Integral Todo-en-Uno para Ubuntu Server (24/7)
# Proyecto: Aegis-Quant Web Studio & Paper Trading Bot + IB Gateway + IA Auditor
#
# Uso en un nuevo Ubuntu Server:
#   sudo bash deploy/install_ubuntu.sh
# ==============================================================================

set -e

if [ "$(id -u)" -ne 0 ]; then
    echo "❌ ERROR: Este script debe ejecutarse con privilegios sudo/root."
    echo "   Uso: sudo bash deploy/install_ubuntu.sh"
    exit 1
fi

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
RUN_USER="${SUDO_USER:-$USER}"
RUN_HOME=$(getent passwd "${RUN_USER}" | cut -d: -f6)
SERVICE_FILE="/etc/systemd/system/aegis-quant.service"

echo "=============================================================================="
echo " 🚀 DESPLIEGUE INTEGRAL AEGIS-QUANT STUDIO & BOT TRADING (UBUNTU SERVER)"
echo "------------------------------------------------------------------------------"
echo " 📂 Directorio del proyecto: ${PROJECT_DIR}"
echo " 👤 Usuario de ejecución   : ${RUN_USER} (Home: ${RUN_HOME})"
echo "=============================================================================="

# ------------------------------------------------------------------------------
# 1. PAQUETES DEL SISTEMA OPERATIVO Y HERRAMIENTAS BASE
# ------------------------------------------------------------------------------
echo ""
echo "▶ [1/7] Verificando paquetes del sistema..."
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq python3 python3-venv python3-pip curl jq git docker.io docker-compose-v2 ca-certificates >/dev/null

# Asegurar servicio docker activo y permisos sin sudo para el usuario
systemctl enable --now docker >/dev/null 2>&1 || true
usermod -aG docker "${RUN_USER}" || true
echo "  ✓ Paquetes esenciales y Docker activos."

# ------------------------------------------------------------------------------
# 2. ENTORNO VIRTUAL DE PYTHON (.venv) Y DEPENDENCIAS
# ------------------------------------------------------------------------------
echo ""
echo "▶ [2/7] Configurando entorno virtual Python (.venv)..."
PYTHON_BIN="${PROJECT_DIR}/.venv/bin/python"
PIP_BIN="${PROJECT_DIR}/.venv/bin/pip"

if [ ! -x "${PYTHON_BIN}" ]; then
    echo "  → Creando .venv en ${PROJECT_DIR}/.venv..."
    su - "${RUN_USER}" -c "python3 -m venv '${PROJECT_DIR}/.venv'"
fi

echo "  → Instalando dependencias desde requirements.txt..."
su - "${RUN_USER}" -c "'${PIP_BIN}' install --upgrade pip -q"
su - "${RUN_USER}" -c "'${PIP_BIN}' install -r '${PROJECT_DIR}/requirements.txt' -q"
echo "  ✓ Entorno virtual Python listo y actualizado."

# ------------------------------------------------------------------------------
# 3. INTERACTIVE BROKERS GATEWAY (DOCKER)
# ------------------------------------------------------------------------------
echo ""
echo "▶ [3/7] Desplegando contenedor Interactive Brokers Gateway..."
IB_DIR="${PROJECT_DIR}/deploy/ib-gateway"
if [ -d "${IB_DIR}" ]; then
    if [ ! -f "${IB_DIR}/.env.ibgateway" ]; then
        if [ -f "${IB_DIR}/.env.ibgateway.example" ]; then
            echo "  → Creando .env.ibgateway desde plantilla..."
            cp "${IB_DIR}/.env.ibgateway.example" "${IB_DIR}/.env.ibgateway"
            chown "${RUN_USER}:${RUN_USER}" "${IB_DIR}/.env.ibgateway"
            chmod 600 "${IB_DIR}/.env.ibgateway"
        fi
    fi

    # Levantar contenedor IB Gateway
    (cd "${IB_DIR}" && docker compose up -d)
    echo "  ✓ Contenedor aegis-ib-gateway levantado (Puertos: 4002 Paper / 4001 Live)."
else
    echo "  ⚠️ Directorio deploy/ib-gateway no encontrado. Omitiendo."
fi

# ------------------------------------------------------------------------------
# 4. VERIFICACIÓN DE ANTIGRAVITY CLI (AGY) PARA AUDITORÍAS IA
# ------------------------------------------------------------------------------
echo ""
echo "▶ [4/7] Comprobando Antigravity CLI (agy)..."
AGY_BIN="${RUN_HOME}/.local/bin/agy"
if [ ! -x "${AGY_BIN}" ] && ! command -v agy >/dev/null 2>&1; then
    echo "  ⚠️ Antigravity CLI no detectado en ${AGY_BIN}."
    echo "  → Puedes instalarlo cuando desees ejecutando:"
    echo "     curl -fsSL https://antigravity.google/install.sh | bash"
else
    echo "  ✓ Antigravity CLI disponible para auditorías inteligentes con IA."
fi

# ------------------------------------------------------------------------------
# 5. SERVICIO SYSTEMD 24/7 (AEGIS-QUANT.SERVICE)
# ------------------------------------------------------------------------------
echo ""
echo "▶ [5/7] Configurando servicio systemd 24/7 (auto-arranque ante reinicios)..."
cat <<EOF > "${SERVICE_FILE}"
[Unit]
Description=Aegis-Quant Paper Trading Bot & Web Control Center
After=network-online.target tailscaled.service docker.service
Wants=network-online.target

[Service]
Type=simple
User=${RUN_USER}
WorkingDirectory=${PROJECT_DIR}
ExecStart=${PYTHON_BIN} ${PROJECT_DIR}/web_app/server.py 8085
Restart=always
RestartSec=5
Environment=PYTHONUNBUFFERED=1
Environment=TZ=Europe/Madrid

[Install]
WantedBy=multi-user.target
EOF

systemctl daemon-reload
systemctl enable aegis-quant.service
systemctl restart aegis-quant.service
echo "  ✓ Servicio aegis-quant.service activo y habilitado en el arranque."

# ------------------------------------------------------------------------------
# 6. PROGRAMACIÓN CRONTAB PARA AUDITORÍA DIARIA IA (21:56 CET)
# ------------------------------------------------------------------------------
echo ""
echo "▶ [6/7] Configurando tarea Crontab para Auditoría Diaria con IA (21:56 CET)..."
AUDIT_SCRIPT="${PROJECT_DIR}/scripts/audit_ai_daily.py"
chmod +x "${AUDIT_SCRIPT}"

# Entrada de cron a las 21:56 hora peninsular española (Lunes a Viernes, con auto-ajuste de horario invierno/verano)
CRON_JOB="56 * * * 1-5 [ \"\$(TZ=Europe/Madrid date +\\%H)\" = \"21\" ] && ${AUDIT_SCRIPT} >> ${PROJECT_DIR}/data/audit_cron.log 2>&1"
CURRENT_CRON=$(crontab -u "${RUN_USER}" -l 2>/dev/null || true)

if echo "${CURRENT_CRON}" | grep -Fq "audit_ai_daily.py"; then
    echo "  ✓ La tarea de auditoría ya estaba registrada en el crontab de ${RUN_USER}."
else
    (echo "${CURRENT_CRON}"; echo "# Aegis-Quant Auditoria Diaria con IA (21:56 Madrid Lunes a Viernes)"; echo "${CRON_JOB}") | crontab -u "${RUN_USER}" -
    echo "  ✓ Añadida regla a crontab para ejecutarse a las 21:56 CET/CEST de Lunes a Viernes."
fi

# ------------------------------------------------------------------------------
# 7. CHEQUEO DE SALUD Y RESUMEN FINAL
# ------------------------------------------------------------------------------
echo ""
echo "▶ [7/7] Realizando chequeo de salud y conectividad..."
sleep 2

# Chequeo API local
API_OK="NO"
if curl -s -f http://127.0.0.1:8085/api/live/status >/dev/null 2>&1; then
    API_OK="SÍ (HTTP 200)"
fi

# Chequeo IB Gateway
IB_OK="NO (Comprueba 2FA o arranque del contenedor)"
if nc -z -w2 127.0.0.1 4002 >/dev/null 2>&1 || bash -c "echo > /dev/tcp/127.0.0.1/4002" 2>/dev/null; then
    IB_OK="SÍ (Puerto 4002 abierto y escuchando)"
fi

TS_IP=""
if command -v tailscale >/dev/null 2>&1; then
    TS_IP=$(tailscale ip -4 2>/dev/null || true)
fi
LOCAL_IP=$(hostname -I | awk '{print $1}')

echo ""
echo "=============================================================================="
echo " 🎉 DESPLIEGUE COMPLETADO CON ÉXITO"
echo "=============================================================================="
echo " 📊 Estado del Bot Web      : ${API_OK}"
echo " 🏦 Estado IB Gateway (4002): ${IB_OK}"
echo " 🤖 Auditoría IA (Cron)     : Activa (21:56 CET L-V con envío a Signal)"
echo "------------------------------------------------------------------------------"
echo " 🌐 Acceso Red Local        : http://${LOCAL_IP}:8085"
if [ -n "${TS_IP}" ]; then
    echo " 📱 Acceso VPN Tailscale    : http://${TS_IP}:8085"
fi
echo "------------------------------------------------------------------------------"
echo " Comandos útiles de gestión en Ubuntu:"
echo "   • Ver estado del bot     : sudo systemctl status aegis-quant"
echo "   • Ver logs en directo    : sudo journalctl -u aegis-quant -f"
echo "   • Ver logs de IB Gateway : docker logs -f aegis-ib-gateway"
echo "   • Lanzar auditoría IA ya : ${AUDIT_SCRIPT} --dry-run"
echo "   • Ver crontab activo     : crontab -l"
echo "=============================================================================="
