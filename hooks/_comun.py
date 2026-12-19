"""Utilidades compartidas por los hooks de la mezcla de modelos (Etapa 1).

Regla de oro: un hook nunca debe romper la sesión. Ante cualquier error (JSON ilegible,
disco, permisos) el hook sale con código 0 sin imprimir nada y la herramienta sigue.
"""
import json
import os
import sys


def config_dir():
    return os.environ.get("CLAUDE_CONFIG_DIR") or os.path.expanduser("~/.claude")


def apagado(nombre):
    """Interruptor de apagado durable: existe el archivo <config>/apagar-hooks/<nombre>."""
    return os.path.exists(os.path.join(config_dir(), "apagar-hooks", nombre))


def leer_entrada():
    try:
        datos = json.loads(sys.stdin.read() or "{}")
        return datos if isinstance(datos, dict) else {}
    except Exception:
        return {}


def negar(evento, motivo):
    print(json.dumps({"hookSpecificOutput": {
        "hookEventName": evento,
        "permissionDecision": "deny",
        "permissionDecisionReason": motivo,
    }}, ensure_ascii=False))


def contexto(evento, texto):
    print(json.dumps({"hookSpecificOutput": {
        "hookEventName": evento,
        "additionalContext": texto,
    }}, ensure_ascii=False))
