# Traspaso: enrutador de cupos, etapas E3 y E4 cerradas (20-dic-2026)

E1 (#46), E2 (#47, `herramientas/codex_delegar.py` en el MCP `local`) y E3 (#48, escalera medida en
`agentes.py`) están fusionadas en `main`; su detalle vive en `docs/ENRUTADOR-CUPOS.md`. E4 es #50.

**Hecho en E4** (rama `claude/cupos-e4-825564`):
- `herramientas/revision_codex.py`: `codex review` de solo lectura contra `main`, antes del push.
  Mira el cupo, se niega con `.sin-codex` o con secretos en el diff, registra tokens y cupo.
- `herramientas/sincronizar_agents.py`: `~/.claude/CLAUDE.md` → `~/.codex/AGENTS.md` (o el par de un
  repo con `--repo`) por bloque delimitado con huella; vista previa por defecto, `--aplicar` con copia.
- `tests/test_revision_codex.py` (16) y `tests/test_sincronizar_agents.py` (16): sin cupo.
- Revisión real de esta rama: ~1 crédito, cupo 2,0 % → 2,0 %; sus 3 hallazgos quedaron corregidos.

**Pendiente de Juan** (nada aplicado fuera de este repo):
- OK a la vista previa del bloque para `~/.codex/AGENTS.md` (en el PR). Luego
  `python3 herramientas/sincronizar_agents.py --aplicar` desde el checkout principal.
- OK a la convención `.sin-codex`: archivo vacío en la raíz de un repo privado = nada sale a Codex.
- FULTR ya tiene `AGENTS.md` y un `.agents/` sin commit: correr allí `--repo` solo en vista previa.

**Pendiente de E3 que no entró en E4:** `resolver_tarea` del MCP `local`
(`skills/llm-local/scripts/servidor_mcp.py`): si Claude está apagado, `nube()` usa `codex_delegar`
(terra-medium) en lugar de Haiku; privado nunca va a Codex; los dos apagados → solo Nemotron. Misma
pregunta a `cupos.disponible` que en `agentes.py`.

**Para E5 (instalador + doctor):**
- `codex/install.py` ya escribe su bloque `<!-- skills-optimizacion:inicio/fin -->` en
  `~/.codex/AGENTS.md` copiando Esperas/Orden/GPU sin filtrar. Unificar: que `shared_rules()` use el
  filtro de `sincronizar_agents.generar()` (o que el instalador llame al sincronizador) y quede un
  solo bloque. Hoy el sincronizador salta esas secciones por estar ya en el destino.
- El doctor debe revisar: `codex` en PATH y versión, `cupos.py estado`, bloque de `AGENTS.md` al día
  (`sincronizar_agents.py` sin diff), LaunchAgent del vigilante cargado, `statusLine` instalado.
- Unificar con E2 las piezas que E4 copió por no haber función importable: `cargar_cupos`,
  `binario_codex`, `usage_codex` + `usage_rollout_review`, `costo_codex`/`PRECIOS`, `registrar`,
  `correr` (grupo de procesos + `killpg` al vencer el tiempo). Destino sugerido: un módulo
  `herramientas/codex_comun.py`.

**Para E6 (relevo con hooks):**
- `UserPromptSubmit`: si `cupos.disponible("claude")` es `False`, inyectar el aviso de relevo y la
  sugerencia de seguir en Codex (con `TRASPASO.md` del proyecto al día).
- `PreToolUse` sobre `Agent`/`Task`: si `cupos.disponible("claude")` es `False`, negar con «Claude al
  98 %: usa `codex_delegar`» (solo se puede negar, no redirigir), salvo datos privados o repo con
  `.sin-codex`. Prueba: niega solo con Claude apagado.
- `UserPromptSubmit` con el semáforo en `additionalContext` solo desde el 85 %.
- Los tokens de cualquier `codex exec` con subagentes salen del rollout del subhilo, no del `--json`.

**Reglas que siguen vigentes:** datos privados nunca a Codex; no leer `~/.codex/auth.json`; no
cambiar los valores por defecto de Codex; sin dependencias nuevas; pruebas sin gastar cupo
(`CUPOS_DIR`, `CUPOS_CODEX_SESSIONS`, `CUPOS_REGISTRO`, `CUPOS_SIN_AVISOS=1`, `CUPOS_SIN_APPSERVER=1`).
