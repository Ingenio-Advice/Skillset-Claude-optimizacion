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
- `tests/test_kit.py`: 16 pruebas en directorios temporales.

**Doctor real (20-dic-2026):** 9 ✓, 5 ⚠, 0 ✗. Las ⚠ eran E2–E4 aún sin fusionar y la barra: **Desktop nunca
escribió `~/.local/state/cupos/claude.json`**. Con eso el cupo de Claude queda «desconocido» y el relevo
de E6 no se dispararía nunca. Hay que comprobarlo con `claude` en la terminal antes de E6.

**Pendiente de Juan:**
1. Fusionar E4 (#50) y E5 (#51). E2 (#47) y E3 (#48) ya están en main y el doctor los reconoce por sus marcas.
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

## Etapa E3 (cerrada 20-dic-2026)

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
