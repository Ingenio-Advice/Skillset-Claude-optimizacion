# Relevo automático en el Mac (E7)

La continuación automática está en [ENRUTADOR-CUPOS.md](ENRUTADOR-CUPOS.md#relevo-automático-de-claude-a-codex-e7).
El control inicia Codex en el siguiente pedido o acción pendiente al 98 %. El archivo de
traspaso manual queda como respaldo. Para instalar solo E7 se usa `instalar_relevo.py`
desde la copia actualizada del kit. Las instrucciones siguientes documentan la etapa anterior.

## Historial de E1 a E6

E1 a E6 están fusionadas en `main`: E1 #46, E2 #47, E3 #48, E4 #50, E5 #51 y E6 #49. E1 está
activo desde `~/.local/share/kit-cupos`; E2 a E6 quedan en `main` hasta activarlas. Este archivo cierra
la serie: qué hizo E6 y cómo activar todo en el Mac.

**Hecho en E6** (rama `claude/cupos-e6`):
- `hooks/cupos-agente.py` (`PreToolUse`, matcher `Agent|Task`). Niega subagentes de Claude solo si
  `cupos.disponible("claude")` es falso, y manda a `codex_delegar` o a `local_*`. Tarda menos de
  100 ms, no usa red y deja pasar todo ante cualquier error.
- `hooks/cupos-turno.py` (`UserPromptSubmit`):
  - Desde el 90 %, o con Claude apagado, inyecta un aviso corto: quedan X %, a qué hora se
    reinicia, los agentes van a Codex y lo privado se queda en los modelos locales.
  - Al 98 % escribe el relevo `TRASPASO.md` en la raíz del repo, una vez por ventana, y avisa una
    vez.
- `hooks/_cupos.py`: carga `herramientas/cupos.py` y arma la situación y el resumen.
- `tests/test_cupos_hooks.py`: 20 pruebas sintéticas. Con `tests/test_cupos.py` pasan 45/45 con
  `python3 -m unittest`.
- Detalle en `docs/ENRUTADOR-CUPOS.md` → «Hooks de Claude y relevo (E6)».

**Fusión (hecha el 20-dic-2026, en orden E2 → E3 → E4 → E5 → E6):** los PR #47, #48, #50, #51 y #49
entraron a `main` con merge commit. Solo chocaron los dos documentos, resueltos a mano.

**Activación en el Mac (Juan, tras fusionar las cinco):**
1. En el checkout principal (`~/Developer/skills-optimizacion`, hoy en `codex/llm-local-mcp`):
   `git switch main && git pull`.
2. Correr el instalador de E5. Debe:
   - copiar el kit a `~/.local/share/kit-cupos`;
   - registrar los dos hooks en `~/.claude/settings.json`, con respaldo;
   - dejar la barra y el LaunchAgent de E1 (`herramientas/instalar-cupos.sh --aplicar`).

   Líneas del manifiesto que E5 debe llevar:
   - `PreToolUse`, matcher `Agent|Task` → `python3 "$HOME/.local/share/kit-cupos/hooks/cupos-agente.py"`,
     timeout 5.
   - `UserPromptSubmit` → `python3 "$HOME/.local/share/kit-cupos/hooks/cupos-turno.py"`, timeout 10.
3. Reiniciar el MCP `local` para que aparezca `codex_delegar` (E2).
4. Comprobar:
   - `python3 ~/.local/share/kit-cupos/herramientas/cupos.py estado` muestra Claude y Codex.
   - Tras un turno en la app de escritorio, `~/.local/state/cupos/claude.json` existe y es reciente.
     Si no aparece o es vieja, la app no corre la barra y el 98 % no se ve venir. En ese caso el
     relevo entra cuando Claude rechaza un mensaje por cupo agotado: queda en `claude-agotado.json`
     con su hora de reinicio (ver «Cuándo se activa» en `ENRUTADOR-CUPOS.md`).
5. Prueba en seco, sin gastar cupo: `python3 ~/.local/share/kit-cupos/herramientas/cupos.py
   forzar claude off`. Pedir un subagente debe dar la negativa con `codex_delegar`; el aviso aparece
   en el contexto del turno. Volver con `forzar claude on`. Con el apagado a mano no se escribe
   relevo, porque el relevo exige lectura ≥ 98 %.

**Apagado de emergencia:** `touch ~/.claude/apagar-hooks/cupos-agente` o
`touch ~/.claude/apagar-hooks/cupos-turno`. Borrar el archivo los vuelve a encender.

**Decisiones de E6** (no estaban en el diseño):
- El aviso arranca en 90 %, no en 85 %: menos contexto gastado en verde.
- El relevo lo dispara `UserPromptSubmit` y no `PreToolUse`, que sigue bajo 100 ms y solo en
  `Agent|Task`.
- El relevo no se repite: una marca por `ventana:resets_at:repo` en `~/.local/state/cupos/relevo.json`.
- Un `TRASPASO.md` existente no se pisa: el bloque del relevo va entre marcadores y lo demás se
  conserva.

**Pendiente que dejaron E3 y E4** (se perdió al fusionar los traspasos):
- Hecho: `resolver_tarea` del MCP `local` (`skills/llm-local/scripts/servidor_mcp.py`) usa
  `codex_delegar` (terra-medium) en lugar de Haiku cuando Claude está apagado; privado nunca va a
  Codex; los dos apagados → solo Nemotron. Pruebas: `skills/llm-local/tests/test_relevo_codex.py`.
- OK de Juan a la vista previa del bloque para `~/.codex/AGENTS.md` (en el PR #50). Luego, desde el
  checkout principal, `python3 herramientas/sincronizar_agents.py --aplicar`. El instalador de E5 no
  lo corre; `--comprobar` sale 0 si está al día y 1 si falta.
- OK de Juan a la convención `.sin-codex`: archivo vacío en la raíz de un repo privado = nada de ese
  repo sale a Codex.
- FULTR ya tiene `AGENTS.md` y un `.agents/` sin commit: allí correr `--repo` solo en vista previa.
- Unificar `codex/install.py shared_rules()` con el filtro de `sincronizar_agents.generar()` para
  que `~/.codex/AGENTS.md` quede con un solo bloque.

**Hecho en etapas anteriores:** E1 (#46) con medidor, interruptor, barra y vigilante; E2 (#47) con
`codex_delegar`; E3 (#48) con la escalera en `agentes.py`; E4 (#50) con `revision_codex.py` y
`sincronizar_agents.py`. Sus traspasos quedan en el historial de git de este archivo.
