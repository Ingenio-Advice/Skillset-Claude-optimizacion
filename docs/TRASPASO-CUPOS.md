# Traspaso: enrutador de cupos, etapa E3 cerrada (20-dic-2026)

**Hecho en E3** (rama `claude/cupos-e3`):
- `skills/agentes/scripts/agentes.py`: escalera medida `nemotron → haiku → terra-medium → sol-medium →
  sonnet → astra-high → opus`. Antes de cada peldaño pregunta `cupos.disponible(proveedor,
  cupos.costo_estimado(modelo))` y salta el que esté apagado. Flags nuevos `--privado` (nunca Codex) y
  `--hasta` (por defecto `astra-high`). Cada decisión queda en el registro con `evento: "ruta"`.
- Codex solo por `herramientas/codex_delegar.py` de E2 (`delegar_codex()`), sin `codex exec` propio.
  Mientras #47 no se fusione, los peldaños Codex se saltan con «sin conector Codex (E2)»; al
  fusionarse se conecta solo.
- `skills/agentes/tests/test_enrutador.py`: 22 pruebas sintéticas, sin cupo (2 de integración con E2
  se saltan si `codex_delegar.py` no está en la rama).
- Detalle en `docs/ENRUTADOR-CUPOS.md`, sección «Enrutador en `agentes.py` (E3)».

**Orden de fusión:** #47 (E2) y luego E3. Los dos tocan las líneas de estado de
`docs/ENRUTADOR-CUPOS.md` y reescriben este archivo: al fusionar el segundo, dejar el estado como
«E1, E2 y E3 fusionadas; falta E4» y este traspaso (E3 → E4).

**Para E4:**
- `resolver_tarea` del MCP `local` (`skills/llm-local/scripts/servidor_mcp.py`): si Claude está
  apagado, `nube()` usa `codex_delegar` (terra-medium) en lugar de Haiku; privado nunca va a Codex;
  los dos apagados → solo Nemotron. Misma pregunta a `cupos.disponible` que en `agentes.py`.
- Hook `PreToolUse` en `Agent|Task`: si `cupos.disponible("claude")` es `False`, negar con «Claude al
  98 %: usa `codex_delegar`» (solo se puede negar, no redirigir). Prueba: niega solo con Claude apagado.
- Hook `UserPromptSubmit`: `additionalContext` con el semáforo solo desde el 85 %.
- `codex review` como revisor alterno cuando Claude esté apagado (vía `codex_delegar`, solo lectura).
- `CLAUDE.md` / `AGENTS.md` compartidos: la misma escalera y reglas para Claude y Codex (privado nunca
  a Codex, sin `--dangerously-bypass-approvals-and-sandbox`, no tocar `config.toml`).
- Relevo E6 (Claude semanal ≥ 98 %): la conversación sigue en Codex con el traspaso hasta el reinicio.

**Reglas que siguen vigentes:** datos privados nunca a Codex; no leer `~/.codex/auth.json`; no
cambiar los valores por defecto de Codex; sin dependencias nuevas; pruebas sin gastar cupo
(`CUPOS_DIR`, `CUPOS_CODEX_SESSIONS`, `CUPOS_REGISTRO`, `CUPOS_SIN_AVISOS=1`, `CUPOS_SIN_APPSERVER=1`).
