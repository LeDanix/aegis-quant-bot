"""
Candado Anti-Secretos de Aegis-Quant (aegis_quant/live/secret_guard.py).

Se ejecuta automáticamente en cada ``git commit`` vía ``pre-commit`` para impedir que:
1. Se suban por accidente ficheros de configuración/estado en vivo (``bot_live_config.json``,
   ``bot_live_state*.json``, ``.env``, claves privadas o configuraciones de IBKR/IBC).
2. Se rellenen credenciales en plantillas versionadas como ``data/bot_live_config.example.json``.
3. Se filtren en código o documentación tokens de GitHub, claves de Alpaca/Telegram, teléfonos
   reales o los valores activos guardados localmente en ``data/bot_live_config.json``.

IMPORTANTE: Este módulo jamás imprime el valor de ningún secreto detectado en consola o logs.
"""

from __future__ import annotations

import json
import os
import re
import sys
from typing import Any

from aegis_quant.live.config_store import (
    SENSITIVE_CONFIG_FIELDS,
    is_masked_secret,
    is_sensitive_config_key,
)

FORBIDDEN_EXACT_PATHS: frozenset[str] = frozenset(
    {
        "data/bot_live_config.json",
        "data/bot_live_state.json",
        "data/bot_live_state_real.json",
    }
)

ALLOWED_ENV_SUFFIXES: tuple[str, ...] = (".example", ".template", ".sample")

FORBIDDEN_EXTENSIONS: tuple[str, ...] = (".pem", ".key", ".p12", ".pfx")

PLACEHOLDER_VALUES: frozenset[str] = frozenset(
    {
        "",
        "000000",
        "123456",
        "+34600000000",
        "+34612345678",
        "+34699999999",
        "PK...",
        "Secret Key...",
    }
)

CREDENTIAL_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "Token de GitHub (PAT)",
        re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9_]{20,}|github_pat_[A-Za-z0-9_]{20,})\b"),
    ),
    (
        "API Key de Alpaca Markets",
        re.compile(r"\b(?:PK|AK)[A-Z0-9]{18,26}\b"),
    ),
    (
        "Token de Bot de Telegram",
        re.compile(r"\b\d{8,10}:[A-Za-z0-9_-]{35}\b"),
    ),
    (
        "Clave Privada Criptográfica (PEM)",
        re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----"),
    ),
)

SPANISH_MOBILE_RE = re.compile(r"\+34[6789]\d{8}\b")
SHORT_SECRET_CONTEXT_RE = re.compile(r"(apikey|api_key|callmebot|signal|secret|token|password)", re.IGNORECASE)


def _normalize_rel_path(path: str, repo_root: str) -> str:
    abs_root = os.path.abspath(repo_root)
    abs_path = os.path.abspath(path)
    if abs_path.startswith(abs_root + os.sep):
        rel = os.path.relpath(abs_path, abs_root)
    else:
        rel = path
    rel = rel.replace("\\", "/")
    while rel.startswith("./"):
        rel = rel.removeprefix("./")
    return rel.lstrip("/")


def check_forbidden_path(rel_path: str) -> str | None:
    """Comprueba si la ruta pertenece a un archivo de credenciales o estado prohibido en Git."""
    if rel_path in FORBIDDEN_EXACT_PATHS:
        return f"{rel_path}: archivo de configuración/estado en vivo prohibido en Git."

    basename = os.path.basename(rel_path)
    lower_base = basename.lower()

    if basename == ".env" or (basename.startswith(".env.") and not lower_base.endswith(ALLOWED_ENV_SUFFIXES)):
        return f"{rel_path}: archivo de entorno (.env) prohibido en Git."

    if rel_path.startswith("data/ledger_") and rel_path.endswith(".jsonl"):
        return f"{rel_path}: libro contable privado (ledger JSONL) prohibido en Git."

    if lower_base.endswith(FORBIDDEN_EXTENSIONS):
        return f"{rel_path}: certificado o clave privada ({os.path.splitext(basename)[1]}) prohibido en Git."

    if lower_base == "jts.ini" or ("ibc" in lower_base and lower_base.endswith(".ini")):
        return f"{rel_path}: archivo de configuración local de IBKR/IBC prohibido en Git."

    return None


def load_local_live_secrets(repo_root: str) -> dict[str, str]:
    """Carga en memoria los secretos reales actuales de ``data/bot_live_config.json`` sin exponerlos."""
    cfg_path = os.path.join(repo_root, "data", "bot_live_config.json")
    if not os.path.isfile(cfg_path):
        return {}
    try:
        with open(cfg_path, encoding="utf-8") as f:
            data = json.load(f)
    except Exception:
        return {}

    if not isinstance(data, dict):
        return {}

    secrets: dict[str, str] = {}
    for k, v in data.items():
        if not is_sensitive_config_key(k) or not isinstance(v, str):
            continue
        cleaned = v.strip()
        if cleaned and cleaned not in PLACEHOLDER_VALUES and not is_masked_secret(cleaned):
            secrets[k] = cleaned
    return secrets


def _walk_json_sensitive_keys(obj: Any, issues: list[str], rel_path: str) -> None:
    if isinstance(obj, dict):
        for k, v in obj.items():
            if is_sensitive_config_key(k) and isinstance(v, str):
                cleaned = v.strip()
                if cleaned and cleaned not in PLACEHOLDER_VALUES:
                    issues.append(
                        f"{rel_path}: el campo sensible '{k}' contiene un valor no vacío en un JSON versionado."
                    )
            else:
                _walk_json_sensitive_keys(v, issues, rel_path)
    elif isinstance(obj, list):
        for item in obj:
            _walk_json_sensitive_keys(item, issues, rel_path)


def check_json_template_secrets(rel_path: str, content: str) -> list[str]:
    """Verifica que ningún archivo JSON versionado tenga claves sensibles rellenas."""
    if not rel_path.lower().endswith(".json"):
        return []
    # Salida rápida si el archivo JSON (ej. backtest 4 MB) ni siquiera menciona claves sensibles
    lower_content = content.lower()
    markers = (*SENSITIVE_CONFIG_FIELDS, "_apikey", "_api_key", "_secret", "_token", "_password")
    if not any(m in lower_content for m in markers):
        return []

    try:
        parsed = json.loads(content)
    except Exception:
        return []

    issues: list[str] = []
    _walk_json_sensitive_keys(parsed, issues, rel_path)
    return issues


def check_credential_patterns(rel_path: str, content: str) -> list[str]:
    """Escanea patrones conocidos de API keys, tokens y teléfonos reales."""
    issues: list[str] = []
    for label, pattern in CREDENTIAL_PATTERNS:
        if pattern.search(content):
            issues.append(f"{rel_path}: detectado patrón de secreto ({label}).")

    for match in SPANISH_MOBILE_RE.finditer(content):
        if match.group(0) not in PLACEHOLDER_VALUES:
            issues.append(f"{rel_path}: detectado número de teléfono móvil real (+34...).")
            break

    return issues


def check_live_secret_leak(rel_path: str, content: str, live_secrets: dict[str, str]) -> list[str]:
    """Comprueba que ningún valor secreto activo de ``bot_live_config.json`` aparezca en el archivo."""
    issues: list[str] = []
    for field_name, secret_val in live_secrets.items():
        if secret_val not in content:
            continue
        if len(secret_val) >= 8:
            issues.append(f"{rel_path}: contiene el valor real activo de '{field_name}' (bot_live_config.json).")
        elif len(secret_val) >= 4:
            for line in content.splitlines():
                if secret_val in line and SHORT_SECRET_CONTEXT_RE.search(line):
                    issues.append(
                        f"{rel_path}: contiene el valor real activo de '{field_name}' en contexto de credencial."
                    )
                    break
    return issues


def scan_paths_for_secrets(paths: list[str], repo_root: str | None = None) -> list[str]:
    """Escanea una lista de rutas y devuelve todas las violaciones de seguridad detectadas."""
    root = os.path.abspath(repo_root or os.getcwd())
    live_secrets = load_local_live_secrets(root)
    violations: list[str] = []

    for raw_path in paths:
        rel_path = _normalize_rel_path(raw_path, root)
        path_err = check_forbidden_path(rel_path)
        if path_err:
            violations.append(path_err)
            continue

        full_path = raw_path if os.path.isabs(raw_path) else os.path.join(root, rel_path)
        if not os.path.isfile(full_path):
            continue

        try:
            with open(full_path, encoding="utf-8", errors="replace") as f:
                content = f.read()
        except OSError:
            continue

        violations.extend(check_json_template_secrets(rel_path, content))
        violations.extend(check_credential_patterns(rel_path, content))
        violations.extend(check_live_secret_leak(rel_path, content, live_secrets))

    return violations


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    violations = scan_paths_for_secrets(args)
    if violations:
        sys.stderr.write("\n[AEGIS SECRET GUARD] COMMIT BLOQUEADO POR SEGURIDAD:\n")
        for v in violations:
            sys.stderr.write(f"  - {v}\n")
        sys.stderr.write("Revisa los archivos indicados y elimina cualquier credencial antes de hacer commit.\n\n")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
