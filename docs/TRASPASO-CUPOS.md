# Traspaso: enrutador de cupos, etapa E5 cerrada (20-dic-2026)

**Hecho en E5** (rama `claude/cupos-e5`): instalador único y doctor.
- `herramientas/kit.py` (solo stdlib):
  - `actualizar [--forzar]`: refresca `~/.local/share/kit-cupos` desde `origin/main` con `git fetch` y
    `git archive`, sin tocar el checkout. Escribe `VERSION`. Si no hay cambios, no hace nada. Deja tres
    respaldos en `kit-cupos.respaldos/`.
  - `instalar ver|aplicar|quitar [--codex] [--reiniciar-mcp]`: registra E2–E4.
  - `doctor [--json]`: solo lectura, una línea ✓/⚠/✗ por punto con qué hacer. Sale con 1 si hay algún ✗.
- `herramientas/kit-manifiesto.json`: qué se copia y cómo se registra cada componente. Lo que aún no
  está en main sale «pendiente», sin fallar. Si E2–E4 cambian nombres de archivo, solo se toca el
  manifiesto. E4 (PR #50) quedó así: `sincronizar_agents.py --aplicar` (con respaldo, solo con el OK de
  Juan) y `--comprobar` (0 al día, 1 desactualizado → ⚠, 2 marcadores ambiguos → ✗). A
  `revision_codex.py` el doctor solo lo compila en memoria: correrlo gasta cupo de Codex.
- Pendiente fuera de E5: `codex/install.py` copia Esperas/Orden/GPU a su propio bloque de AGENTS.md;
  el plan de E4 es que `shared_rules()` use `sincronizar_agents.generar()` (un solo bloque).
- `instalar-cupos.sh` llama a `kit.py instalar` en sus tres modos. `--codex` permite tocar `~/.codex/`.
  `--reiniciar-mcp` cierra los MCP `local` que corren con la ruta vieja. Sin esas opciones no se toca
  nada de eso.
- Registro de E2: cambia solo el script de `mcpServers.local` en `~/.claude.json` para que apunte a la
  copia del kit (conserva `env`, con respaldo `.bak-cupos-*`). `config.toml` de Codex no se toca: el
  doctor solo informa adónde apunta.
- Registro de E3: `~/.claude/skills/agentes` pasa a ser enlace a la copia del kit. Una carpeta real no se
  reemplaza.
- `--quitar` restaura lo anterior (guardado en `$CUPOS_DIR/kit-instalacion.json`), salvo si alguien lo
  cambió después. AGENTS.md no tiene `quitar`: va con marcadores y se borra a mano.
- `tests/test_kit.py`: 15 pruebas en directorios temporales.

**Doctor real (20-dic-2026):** 9 ✓, 5 ⚠, 0 ✗. Las ⚠ son E2–E4 pendientes y la barra: **Desktop nunca
escribió `~/.local/state/cupos/claude.json`**. Con eso el cupo de Claude queda «desconocido» y el relevo
de E6 no se dispararía nunca. Hay que comprobarlo con `claude` en la terminal antes de E6.

**Pendiente de Juan:**
1. Fusionar E2–E5.
2. Correr `python3 ~/.local/share/kit-cupos/herramientas/kit.py actualizar` (la primera vez, desde el
   worktree: la copia de E1 no trae `kit.py`).
3. Correr `instalar-cupos.sh --aplicar [--codex] [--reiniciar-mcp]`.
4. Correr `kit.py doctor`.

**Para E6 (relevo Claude → Codex con hooks):**
- `PreToolUse` con matcher `Agent|Task`:
  - lee `cupos.disponible("claude")` y, si da `False` (≥ 98 % o interruptor en `apagado`), niega con
    `permissionDecision: "deny"` y el motivo «Claude al 98 %: usa `codex_delegar`»;
  - desconocido → deja pasar.
- `UserPromptSubmit`: semáforo desde el 85 % (`additionalContext` con el % y la ventana). Tiene que
  costar menos de 50 ms: leer `claude.json` directo, sin app-server.
- Instalar los hooks como un componente más del manifiesto (tipo nuevo `hook` en `kit.py`: entrada en
  `settings.json` con respaldo y `quitar` que la retire), y sumar un punto al doctor.
- Pruebas igual que `test_kit.py`: `CLAUDE_CONFIG_DIR`, `CUPOS_DIR` en tmp, `claude.json` sintético al
  84/85/98 %.

## Etapa E1 (cerrada 20-dic-2026)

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
