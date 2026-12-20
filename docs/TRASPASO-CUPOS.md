# Traspaso: enrutador de cupos, etapa E1 cerrada (20-dic-2026)

**Hecho** (rama `claude/cupos-e1`):
- `herramientas/cupos.py`: `leer_codex()` (rollouts), `leer_codex_vivo()` (`codex app-server` →
  `account/rateLimits/read`), `leer_claude()` (`~/.local/state/cupos/claude.json`), `estado()`,
  `disponible(proveedor, costo_estimado_pct=0)`, `costo_estimado(modelo)`, `apagar()`, `encender()`,
  `forzar()`, `vigilar()`. CLI: `estado [--json] [--vivo]`, `vigilar`, `forzar <prov> on|off`, `barra`.
- `hooks/barra-cupos.sh` (statusLine, ~40 ms, nunca falla), plantilla
  `launchd/co.ingenio.vigilante-cupos.plist` (cada 300 s) e instalador `herramientas/instalar-cupos.sh`
  (vista previa por defecto; `--aplicar` / `--quitar`).
- `tests/test_cupos.py`: 25 pruebas sintéticas, sin cupo.
- Costo de `account/rateLimits/read`: cero a resolución de 1 % (12 llamadas, sin rollouts nuevos).

**Pendiente de Juan:** activar en el Mac con `herramientas/instalar-cupos.sh --aplicar` desde el checkout
principal, tras fusionar (agrega `statusLine` a `~/.claude/settings.json` con respaldo y carga el
LaunchAgent). Mientras no haya barra, Claude sale «desconocido» y no se apaga nunca.

**Para E2 (`codex_delegar` en el MCP `local`):**
- Antes de delegar: `cupos.disponible("codex", cupos.costo_estimado(modelo))`. Importar el módulo con
  `importlib` desde `herramientas/cupos.py` (no es paquete). Privado → nunca Codex.
- `disponible()` lee el interruptor y la lectura actual: da `False` si el interruptor está en
  `apagado` o `prueba`, o si usado + costo ≥ 98. Desconocido → `True`.
- Cada cambio de estado va a `~/Library/Caches/agentes/registro.jsonl` con `evento: "cupo"` y
  `accion` ∈ apagar, encender, prueba, forzar, fin_forzado, aviso, desconocido, conocido.
- Rutas cambiables para pruebas: `CUPOS_DIR`, `CUPOS_CODEX_SESSIONS`, `CUPOS_REGISTRO`,
  `CUPOS_SIN_AVISOS=1`, `CUPOS_SIN_APPSERVER=1`.

**Decisiones tomadas en E1** (no estaban en el diseño):
- `forzar on` aguanta hasta que se reinicie la ventana vigente; `forzar off` dura hasta `forzar on`.
- Un `interruptor.json` ilegible se aparta como `interruptor.json.roto` y todo queda encendido.
- El aviso de 70 % usa el ritmo medio desde que abrió la ventana.
