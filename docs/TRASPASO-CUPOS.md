# Traspaso: enrutador de cupos, serie E1–E6 cerrada (20-dic-2026)

E1 está fusionado (#46) y activo desde `~/.local/share/kit-cupos`. E2–E6 están en PR. Este archivo
cierra la serie: qué hizo E6, en qué orden fusionar y cómo activar todo en el Mac.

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

**Orden de fusión recomendado:**
1. **E2** (#47, `claude/cupos-e2-7e6b53`): `codex_delegar` en el MCP `local`.
2. **E3** (#48, `claude/cupos-e3`): la escalera en `agentes.py`.
3. **E4**: revisión y sincronizador (`resolver_tarea`).
4. **E5**: el instalador que registra los hooks y verifica la barra en la app de escritorio.
5. **E6** (esta rama).

Las piezas de código no se pisan. E6 solo agrega archivos nuevos en `hooks/` y `tests/`. Lo que sí
choca son los dos documentos: todas las etapas editan `docs/ENRUTADOR-CUPOS.md` y
`docs/TRASPASO-CUPOS.md`. Al fusionar cada PR, rebasarlo sobre `main` y resolver los documentos a
mano. En `TRASPASO-CUPOS.md`, quedarse con esta versión (cierra la serie) y sumarle lo que falte
de E4 y E5.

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
     Si no aparece, la app no corre la barra: Claude queda «desconocido», nada se apaga y los hooks
     no hacen nada. Es seguro, pero no hay relevo; eso es lo que revisa E5.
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

**Hecho en etapas anteriores:** E1 (#46) con medidor, interruptor, barra y vigilante; E2 (#47) con
`codex_delegar`; E3 (#48) con la escalera en `agentes.py`. Sus traspasos quedan en el historial de
git de este archivo.
