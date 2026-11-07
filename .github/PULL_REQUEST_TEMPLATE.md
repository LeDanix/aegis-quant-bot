## 📋 Descripción del Cambio
<!-- Resume de forma concisa qué problema resuelve este Pull Request o qué funcionalidad añade. -->

## 🏷️ Tipo de Cambio
- [ ] 🚀 `feat`: Nueva funcionalidad operativa o visual
- [ ] 🐛 `fix`: Corrección de un fallo o desalineación
- [ ] 🧠 `quant`: Ajuste en motor cuantitativo, régimen VTS o filtros
- [ ] 🛡️ `security`: Refuerzo de seguridad o aislamiento de credenciales
- [ ] ⚙️ `infra`: Cambios en Docker, systemd, crontab o CI/CD
- [ ] 📚 `docs`: Actualización de documentación o diagramas

---

## 🛡️ Checklist de Riesgo Cuantitativo y Operativo (OBLIGATORIO)

Antes de fusionar este cambio, verifica cada uno de los siguientes puntos:

- [ ] **Riesgo Financiero:** ¿Modifica la lógica de ejecución, tamaño de posición (`position_sizing`) o cálculo de riesgo?
- [ ] **Bróker e IBKR:** ¿Afecta al enrutamiento de órdenes (`SMART`), collar de precio o puertos (`4001`/`4002`)?
- [ ] **Tests Unitarios:** ¿Pasan los 106 tests locales (`pytest tests/`) sin ninguna regresión?
- [ ] **Formato y Linter:** ¿Pasa `ruff check .` y `ruff format --check .`?
- [ ] **Anti-Secretos:** ¿Se ha verificado que ningún `.env`, contraseña ni token privado está presente en el diff?
- [ ] **Responsiveness UI:** ¿Si altera la interfaz web, se ha comprobado tanto en vista móvil como en escritorio?

---

## 🔄 Procedimiento de Despliegue en Servidor
- [ ] Requiere reiniciar el servicio: `sudo systemctl restart aegis-quant`
- [ ] Requiere reconstruir contenedor Docker: `docker compose restart aegis-ib-gateway`
- [ ] Requiere actualizar dependencias en `.venv`: `pip install -e .` o `poetry install`
