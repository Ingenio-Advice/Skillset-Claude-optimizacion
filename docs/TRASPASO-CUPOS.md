# Traspaso: enrutador de cupos, etapa E2 cerrada (20-dic-2026)

**Hecho en E1** (PR #46, fusionado y activo en el Mac desde `~/.local/share/kit-cupos`):
`herramientas/cupos.py` (medidor, interruptor, `disponible()`, `costo_estimado()`, vigilante, barra),
`hooks/barra-cupos.sh`, el LaunchAgent y `tests/test_cupos.py`.

**Hecho en E2** (rama `claude/cupos-e2-7e6b53`):
- `codex_delegar` en `skills/llm-local/scripts/servidor_mcp.py`. Uso, reglas y prueba de humo en
  `docs/ENRUTADOR-CUPOS.md` → «Uso de `codex_delegar`».
- Para E3: `herramientas/codex_delegar.py` con
  `delegar_codex(tarea, cwd, nivel="terra-medium", privado=False, escribir=False, timeout_s=None,
  registrar=None, tarea_id=None) -> dict` (nunca lanza). `agentes.py` lo importa por importlib; la
  herramienta MCP es solo su envoltura. Campos del dict y ejemplo en `docs/ENRUTADOR-CUPOS.md`.
- `skills/llm-local/tests/test_codex_delegar.py`: 26 pruebas (19 por el MCP, 7 directas al
  módulo) con `codex` falso en el PATH. Las 79 del módulo pasan.
- Prueba de humo real: Terra, solo lectura, 6,3 s, 48 k tokens de entrada, 0,67 créditos; el cupo
  semanal de Codex siguió en 2 %.

**Pendiente de Juan:** reiniciar el MCP `local` para que aparezca `codex_delegar` (hasta entonces
corre la versión vieja, sin la herramienta). El servidor corre desde la copia que tenga configurada
el MCP; tras fusionar, actualizar esa copia y reiniciar.

**Para E3 (enrutador en `agentes.py` y `resolver_tarea`):**
- Escalera medida: nemotron → haiku → terra-medium → sol-medium → sonnet → astra-high → opus. Con
  Claude apagado (`cupos.disponible("claude")` falso), el peldaño de Haiku pasa a terra-medium y el
  de Sonnet a sol-medium. Cada peldaño cuyo proveedor esté apagado se salta.
- Llamar a Codex reutilizando `h_codex_delegar` (o su núcleo) en vez de armar otro `codex exec`:
  ya trae las negativas (privado, cupo, modo, carpeta, tareas prohibidas), el tiempo máximo y el
  registro. En `agentes.py`, cargar `servidor_mcp` o mover el núcleo a un módulo común; no duplicar.
- Privado nunca sube a Codex: con Claude apagado y tarea privada, se devuelve el fallo.
- El registro de `codex_delegar` usa `evento: "delegar"`. Si E3 cuenta los intentos de Codex en el
  despachador (`leer_intentos`, que filtra `evento: "intento"`), escribir además la fila de intento
  con `nivel` = terra-medium / sol-medium / astra-high.
- `costo_estimado()` hoy reserva 1 punto solo para Astra. La prueba de humo indica que Terra corta
  cuesta < 1 %; afinar con `medicion/resultados.jsonl` si hace falta.

**Conflictos:** la rama `codex/llm-local-mcp` (checkout principal) no toca `skills/llm-local`, así que
E2 no choca con ella.
