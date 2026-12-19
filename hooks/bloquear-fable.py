#!/usr/bin/env python3
"""PreToolUse (Agent|Task): niega lanzar un subagente con el modelo Fable.

Política de mezcla de modelos (19-dic-2026): Fable solo con autorización de Juan. En la medición,
Fable se coló en subagentes (9 % del cupo). Se niega si `tool_input.model` es `fable` o un id
`claude-fable-*`, o si el agente pedido (`subagent_type`) declara `model: fable` en su definición.

Autorización: crear el archivo vacío ~/.claude/permitir-fable (`touch ~/.claude/permitir-fable`);
al borrarlo vuelve el bloqueo. Apagar el hook: ver docs/HOOKS-MEZCLA.md.
"""
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _comun as c

ES_FABLE = re.compile(r"(^|[^a-z0-9])fable([^a-z0-9]|$)", re.I)


def modelo_de_definicion(tipo, cwd):
    """Modelo declarado en el frontmatter de .claude/agents/<tipo>.md (proyecto o usuario)."""
    if not tipo or not re.fullmatch(r"[\w.\-]+", tipo):
        return ""
    for base in (cwd or "", c.config_dir()):
        carpeta = os.path.join(base, ".claude", "agents") if base != c.config_dir() else os.path.join(base, "agents")
        ruta = os.path.join(carpeta, tipo + ".md")
        try:
            with open(ruta, encoding="utf-8", errors="ignore") as fh:
                texto = fh.read(4000)
        except OSError:
            continue
        m = re.match(r"---\s*\n(.*?)\n---", texto, re.S)
        if m:
            for linea in m.group(1).splitlines():
                if linea.lower().startswith("model:"):
                    return linea.split(":", 1)[1].strip().strip("'\"")
    return ""


def main():
    d = c.leer_entrada()
    if d.get("tool_name") not in ("Agent", "Task"):
        return
    if c.apagado("bloquear-fable") or os.path.exists(os.path.join(c.config_dir(), "permitir-fable")):
        return
    ti = d.get("tool_input") or {}
    pedido = str(ti.get("model") or "")
    definido = modelo_de_definicion(str(ti.get("subagent_type") or ""), d.get("cwd") or "")
    if ES_FABLE.search(pedido) or ES_FABLE.search(definido):
        c.negar("PreToolUse",
                "Fable está bloqueado para agentes: solo se usa con autorización de Juan. "
                "Lanza el agente sin pasar `model` (usa el de su definición, Haiku por defecto) "
                "o con haiku/sonnet. Si Juan lo autorizó en el chat, pídele crear el archivo "
                "~/.claude/permitir-fable.")


try:
    main()
except Exception:
    pass
sys.exit(0)
