"""
Suite de Pruebas de Seguridad de Credenciales y Candado Anti-Secretos (tests/test_security_guard.py).

Verifica:
1. Enmascarado de credenciales en ``BotConfigStore.get_public_config()`` y ``LiveBotController.get_full_status()``.
2. Protección contra sobrescritura accidental al guardar desde la UI Web cuando se reenvían máscaras ``••••``.
3. Actualización legítima cuando se introduce una clave nueva o se vacía explícitamente (``""``).
4. Bloqueo del candado ``secret_guard`` ante archivos prohibidos (``bot_live_config.json``, ``.env``, ``ibc.ini``),
   plantillas JSON rellenas, patrones de tokens (GitHub, Alpaca, Telegram, teléfonos reales) y secretos vivos.
"""

import json
import os
import tempfile
import unittest

from aegis_quant.live.bot_controller import LiveBotController
from aegis_quant.live.config_store import (
    BotConfigStore,
    is_masked_secret,
    mask_secret_value,
)
from aegis_quant.live.secret_guard import scan_paths_for_secrets


class TestSecurityMaskingAndGuard(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix="aegis_sec_test_")
        self.store = BotConfigStore(self.tmpdir)

    def tearDown(self):
        import shutil

        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def test_mask_secret_value_lengths_and_idempotency(self):
        """Comprueba que el enmascarado oculta secretos cortos y largos sin revelar más de 2–4 caracteres."""
        self.assertEqual(mask_secret_value(""), "")
        self.assertEqual(mask_secret_value(None), "")
        self.assertEqual(mask_secret_value("abc"), "••••••••")

        short_pin = "84" + "7291"
        masked_short = mask_secret_value(short_pin)
        self.assertEqual(masked_short, "••••••91")
        self.assertNotIn("8472", masked_short)
        self.assertTrue(is_masked_secret(masked_short))
        self.assertEqual(mask_secret_value(masked_short), masked_short)

        long_uuid = "a1b2c3d4-e5f6-7890-abcd-ef1234567890"
        masked_long = mask_secret_value(long_uuid)
        self.assertEqual(masked_long, "••••••••7890")
        self.assertNotIn("a1b2c3d4", masked_long)

    def test_public_config_masks_secrets_while_internal_config_keeps_raw_values(self):
        """get_full_status y get_public_config jamás exponen secretos en claro, pero get_config sigue operativo."""
        raw_phone = "+346" + "55443322"
        raw_sig_key = "99" + "8877"
        raw_alpaca_key = "PK" + "Z" * 18
        raw_alpaca_sec = "SEC_" + "Y" * 24

        self.store.update_config(
            {
                "mobile_phone": raw_phone,
                "signal_recipient_phone": raw_phone,
                "signal_apikey": raw_sig_key,
                "alpaca_api_key": raw_alpaca_key,
                "alpaca_secret_key": raw_alpaca_sec,
                "ibkr_tws_password": "SuperSecretIBKRPassword",
            }
        )

        # Interno: intacto para MultiChannelNotifier y BrokerAdapter
        internal_cfg = self.store.get_config()
        self.assertEqual(internal_cfg["mobile_phone"], raw_phone)
        self.assertEqual(internal_cfg["signal_apikey"], raw_sig_key)
        self.assertEqual(internal_cfg["alpaca_api_key"], raw_alpaca_key)
        self.assertEqual(internal_cfg["alpaca_secret_key"], raw_alpaca_sec)

        # Público y Controlador Web: 100% enmascarado
        pub_cfg = self.store.get_public_config()
        self.assertEqual(pub_cfg["mobile_phone"], "••••••••3322")
        self.assertEqual(pub_cfg["signal_recipient_phone"], "••••••••3322")
        self.assertEqual(pub_cfg["signal_apikey"], "••••••77")
        self.assertEqual(pub_cfg["alpaca_api_key"], "••••••••ZZZZ")
        self.assertEqual(pub_cfg["alpaca_secret_key"], "••••••••YYYY")
        self.assertEqual(pub_cfg["ibkr_tws_password"], "••••••••word")

        mock_summary = {
            "mode_3": {
                "metrics": {"total_trades": 809, "cagr_pct": 22.91, "sharpe": 1.69, "max_drawdown_pct": -15.71},
                "waterfall": {"net_final_equity": 486886.14},
            }
        }
        ctrl = LiveBotController(self.tmpdir, mock_summary)
        status = ctrl.get_full_status(force_pulse=False)
        status_json = json.dumps(status)
        self.assertNotIn(raw_phone, status_json)
        self.assertNotIn(raw_sig_key, status_json)
        self.assertNotIn(raw_alpaca_key, status_json)
        self.assertNotIn(raw_alpaca_sec, status_json)

    def test_update_config_ignores_masked_echo_from_ui_and_allows_real_updates(self):
        """Guardar parámetros en la Web reenviando '••••' NO machaca las claves reales en disco."""
        orig_phone = "uuid-real-99887766-5544"
        orig_apikey = "654321"
        self.store.update_config(
            {
                "mobile_phone": orig_phone,
                "signal_recipient_phone": orig_phone,
                "signal_apikey": orig_apikey,
                "allocated_capital_usd": 10000.0,
            }
        )

        # Simular payload enviado por saveLiveConfigFromUI cuando el usuario cambia solo el capital
        pub = self.store.get_public_config()
        self.store.update_config(
            {
                "allocated_capital_usd": 25000.0,
                "mobile_phone": pub["mobile_phone"],
                "signal_recipient_phone": pub["signal_recipient_phone"],
                "signal_apikey": pub["signal_apikey"],
            }
        )

        after_cfg = self.store.get_config()
        self.assertEqual(after_cfg["allocated_capital_usd"], 25000.0)
        self.assertEqual(after_cfg["mobile_phone"], orig_phone)
        self.assertEqual(after_cfg["signal_recipient_phone"], orig_phone)
        self.assertEqual(after_cfg["signal_apikey"], orig_apikey)

        # Si el usuario introduce una clave nueva real, sí debe actualizarse
        new_apikey = "112233"
        self.store.update_config({"signal_apikey": new_apikey})
        self.assertEqual(self.store.get_config()["signal_apikey"], new_apikey)

        # Si el usuario borra explícitamente el campo (""), debe limpiarse
        self.store.update_config({"signal_apikey": ""})
        self.assertEqual(self.store.get_config()["signal_apikey"], "")

    def test_secret_guard_blocks_forbidden_files_patterns_and_live_secrets(self):
        """El candado pre-commit bloquea archivos vivos, plantillas contaminadas, PATs y secretos locales."""
        live_uuid = "f47ac10b-58cc-4372-a567-0e02b2c3d479"
        live_pin = "739184"
        self.store.update_config({"mobile_phone": live_uuid, "signal_apikey": live_pin})

        # 1. Bloqueo de rutas prohibidas aunque se intente forzar git add -f
        v_forbidden = scan_paths_for_secrets(
            [
                os.path.join(self.tmpdir, "data", "bot_live_config.json"),
                os.path.join(self.tmpdir, ".env"),
                os.path.join(self.tmpdir, "ibc_config.ini"),
            ],
            repo_root=self.tmpdir,
        )
        self.assertEqual(len(v_forbidden), 3)

        # 2. Plantilla JSON limpia (permitida) vs plantilla JSON con clave rellena (bloqueada)
        clean_example = os.path.join(self.tmpdir, "bot_live_config.example.json")
        with open(clean_example, "w", encoding="utf-8") as f:
            json.dump({"signal_apikey": "", "mobile_phone": "", "alpaca_api_key": ""}, f)
        self.assertEqual(scan_paths_for_secrets([clean_example], repo_root=self.tmpdir), [])

        dirty_example = os.path.join(self.tmpdir, "dirty.example.json")
        with open(dirty_example, "w", encoding="utf-8") as f:
            json.dump({"signal_apikey": "999888"}, f)
        v_dirty = scan_paths_for_secrets([dirty_example], repo_root=self.tmpdir)
        self.assertTrue(any("signal_apikey" in msg for msg in v_dirty))

        # 3. Bloqueo de patrones (GitHub PAT, Alpaca Key, teléfono móvil real)
        leaked_doc = os.path.join(self.tmpdir, "notes.md")
        fake_pat = "ghp_" + ("A" * 36)
        fake_alpaca = "PK" + ("9" * 20)
        fake_phone = "+346" + "11223344"
        with open(leaked_doc, "w", encoding="utf-8") as f:
            f.write(f"Token={fake_pat}\nAlpaca={fake_alpaca}\nTel={fake_phone}\n")
        v_patterns = scan_paths_for_secrets([leaked_doc], repo_root=self.tmpdir)
        self.assertEqual(len(v_patterns), 3)

        # 4. Bloqueo cruzado si un secreto vivo de bot_live_config.json se cuela en código/docs
        leaked_code = os.path.join(self.tmpdir, "helper.py")
        with open(leaked_code, "w", encoding="utf-8") as f:
            f.write(f'USER_ID = "{live_uuid}"\nsignal_apikey = "{live_pin}"\n')
        v_live = scan_paths_for_secrets([leaked_code], repo_root=self.tmpdir)
        self.assertEqual(len(v_live), 2)
        # Jamás debe incluir el valor del secreto en el mensaje de error
        joined_err = "\n".join(v_live)
        self.assertNotIn(live_uuid, joined_err)
        self.assertNotIn(live_pin, joined_err)


if __name__ == "__main__":
    unittest.main()
