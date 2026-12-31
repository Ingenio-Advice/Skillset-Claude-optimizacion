---
name: agentes
description: Protocolo estándar de trabajo con agentes en la escalera completa Nemotron → Haiku → Codex terra → Codex sol → Sonnet → Codex astra → Opus. Nemotron (Ollama en el Mac, GPU del M5 Pro) hace primero cada subtarea como agente con herramientas (leer, buscar, web, escribir, ejecutar); un verificador revisa y solo lo que falla sube un peldaño: Haiku, luego Codex (licencia ChatGPT Pro, sin intervención del usuario) y Sonnet, y lo que nadie resuelve vuelve a la conversación principal (Opus). Lo privado nunca sale del Mac. Usar cuando el usuario escriba /agentes, pida "usa agentes", "orquesta", "procesa este lote", y por defecto antes de lanzar cualquier agente de Claude (explorador, implementador, verificador, revisor) o de leer, buscar o clasificar en volumen.
---

# /agentes: escalera Nemotron → Haiku → Codex terra → Codex sol → Sonnet → Codex astra → Opus

Regla del usuario (13-dic-2026, con Codex desde el 20-dic-2026): toda tarea empieza en el peldaño más barato y solo sube si falla la verificación. Sin excepciones por comodidad.

| Peldaño | Qué es | Quién lo lanza |
|---|---|---|
| 0 | Código determinista (script, regex, SQL) | Tú, sin modelo |
| 1 | Nemotron en el Mac (Ollama) | `agentes` |
| 2 | Haiku 5.5 | `agentes`, con `claude -p` |
| 3 | Codex terra (medium) | `agentes`, con `codex_delegar` |
| 4 | Codex sol (medium) | `agentes`, con `codex_delegar` |
| 5 | Sonnet 5.5 | `agentes`, con `claude -p` |
| 6 | Codex astra (high) | `agentes`, con `codex_delegar` |
| 7 | Opus: esta conversación | Recibe lo marcado `PARA_OPUS` |

- Codex trabaja con la licencia ChatGPT Pro del usuario, sin que él intervenga, con sandbox `read-only` o `workspace-write`. Si un proveedor está sin cupo (Claude o Codex ≥ 98 %) el script salta sus peldaños solo y lo anota.
- **Datos**: Juan autorizó enviar todo el material a Codex y a la API, y responde por él. No lo frenes ni preguntes por privacidad. `privado: true` (se queda en los modelos locales o falla) solo si él lo pide para esa tarea.
- Fuera de la escalera, como herramientas sueltas del MCP `local`: Qwen3 14B (`local_cuentas`, cuentas con cifras) y gpt-oss 20B (`local_segunda_opinion`, desempate).

La herramienta es `~/.local/share/kit-cupos/skills/agentes/scripts/agentes.py` (en adelante `agentes`). Los peldaños de Claude y de Codex los lanza el propio script; el script nunca llama a Opus.

## Quién hace qué (28-dic-2026)

- **El modelo local ubica, lee y resume; Claude programa.** Fallaron 27 de 28 encargos en local porque casi todos pedían escribir piezas completas. Si el encargo pide programar, `boleta` y `tarea` ya no se lo dan entero a Nemotron: devuelven un **paquete local** con los archivos, los tramos con líneas y dónde aparece cada nombre, y la boleta (causa `preparado_local`). Pega ese paquete en el prompt del implementador.
- Con `--escribir`, Nemotron sí intenta un cambio pequeño: un encargo corto sobre un solo archivo de hasta 200 líneas.
- Escribe en el encargo las rutas de los archivos y de la especificación: de ahí sale el paquete. Un encargo que no nombra nada que exista se intenta como antes.
- **Lecturas largas** (más de 8.000 caracteres): `local_resumir` con `rutas` y `pregunta`, o `<comando> | agentes.py leer - --pregunta "…"` para una salida. Si necesitas el texto exacto, para editar o citar, agrega `# exacto` a la orden de Bash.
- **Tarjeta ocupada**: con un render en curso o sin memoria no se cargan Qwen ni gpt-oss, y el informe lo dice. Nemotron sigue disponible.

## Primero, las herramientas `local_*` (MCP)

Si en la sesión existen `mcp__local__local_resumir`, `local_clasificar`, `local_extraer`, `local_cuentas` y `local_segunda_opinion` (servidor `llm-local/scripts/servidor_mcp.py`), úsalas **antes** de este script para resumir, clasificar, extraer campos, calcular cuentas con cifras o desempatar: son llamadas directas, sin agente de por medio (Nemotron ~1 s por paso), con `privado: true` para que nada salga del Mac. Comparten con este script el registro, el verificador y la subida a Haiku, y su despachador salta Nemotron en los tipos donde falla más de la mitad. Este script queda para lo que necesita herramientas (leer y buscar en el repo, web, escribir, ejecutar) y para lotes de tareas heterogéneas. Detalle en el skill `llm-local`.

## Protocolo

1. **Partir la tarea.** Tú (Opus) decides qué subtareas hay. A Nemotron van: buscar y leer archivos, buscar en la web y leer páginas, resumir, clasificar, extraer campos, traducir, anonimizar, comparar, borradores, generar datos de prueba, revisar listas, correr comandos y pruebas, y todo lote de muchos ítems.
2. **Mandarlas a `agentes`:**
   - Una tarea: `python3 agentes.py tarea "…" --dir <repo> --json` (agrega `--escribir` y/o `--ejecutar` solo si la subtarea lo necesita).
   - Un lote: `python3 agentes.py lote items.jsonl --instruccion "…" --salida out.jsonl` (reanudable). Lotes de más de unos minutos: con `run_in_background` y el Mac en corriente.
3. **Leer el informe**, no repetir el trabajo. Cada subtarea dice qué nivel la resolvió (`nemotron`, `haiku`, `sonnet`) y si pasó la verificación.
4. **Lo marcado `PARA_OPUS`** lo resuelves tú aquí, con el contexto que trae el informe.
5. **Tú integras y decides.** Diseño, arquitectura, decisiones y la conversación con el usuario siguen en Opus.

## Sin Mac no hay Nemotron (decisión del usuario, 13-dic-2026)

- Si la sesión corre en la nube o desde el celular, o el Mac está apagado, Nemotron no existe: la escalera arranca en **Haiku → Codex terra → Codex sol → Sonnet → Codex astra → Opus**: los agentes de Claude de siempre (explorador, implementador, verificador, revisor) y Codex con `codex_delegar` donde exista. No se espera al Mac ni se pide prenderlo.
- Cómo saberlo: sin `~/.local/share/kit-cupos` en la máquina, o si `agentes.py estado` falla, o si `agentes.py` sale con código 3 (`NEMOTRON_NO_DISPONIBLE`).
- Al retomar la sesión en el Mac, vuelve el escalón Nemotron: corre `agentes.py estado` al primer trabajo con agentes y, si responde, la tarea siguiente ya empieza en Nemotron.

## La escalera se exige con boletas

Un agente de Claude (Agent o Task) y la herramienta `codex_delegar` solo se abren con una **boleta**: la prueba de que los modelos locales intentaron ese encargo de verdad y no pudieron. Decir el motivo en una línea ya no basta.

1. `python3 ~/.local/share/kit-cupos/skills/agentes/scripts/agentes.py boleta "<encargo>" --dir <repo>`. Intenta Nemotron y, si falla, otro modelo local: Qwen si hay cuentas, GPT-OSS en lo demás. Puede tardar hasta 7 minutos: dale 600000 ms de `timeout`. Si alguno lo resuelve, no hace falta agente. Si no, devuelve `BOL-…` y lo que encontró.
2. Pega la boleta y esos hallazgos en el prompt del agente, con el encargo escrito igual. Si el encargo está en un archivo `.md` o `.txt`, basta con nombrar su ruta: el control lo lee y lo compara. Un encargo partido en dos agentes necesita dos boletas, una por pieza.
3. La boleta sirve una vez por peldaño, 12 horas, en esta sesión y para ese encargo. Codex terra exige que Haiku ya lo haya intentado; sol exige terra; Sonnet exige Haiku y Codex; astra exige Sonnet. En `codex_delegar` la boleta va al comienzo de `tarea`.
4. Si Ollama está caído u ocupado, el comando emite la boleta y lo anota.

- Workflow, Opus y `fork` como agentes, y cualquier excepción, los abre Juan escribiendo «permiso escalera». No se le pide por comodidad ni se busca otra ruta: `codex exec`, `claude -p` y los scripts que los llamen están cerrados.
- Codex gasta el tamaño de su contexto por cada paso que da. El kit ya limpia su arranque y le resume la conversación a los 60.000 tokens; lo que falta lo pone el encargo: una pieza por tarea, con las rutas y los tramos exactos que debe leer, y una sesión nueva por pieza en vez de `reanudar` una larga.
- Respaldos de Codex: 12 M de tokens por tarea y ningún subagente. Pasar de 20 puntos del cupo semanal en 24 h solo avisa.
- Producción en los VPS sigue con Haiku por API. Lo que resuelve un script no usa modelo.
- Lo que se reporta al usuario sobre uso de modelos sale de `python3 ~/.local/share/kit-cupos/herramientas/uso_real.py --horas 12`, nunca de memoria. Haber dado la orden no es haberlo usado.

## Código

- Exploración del repo: `agentes tarea` con `--dir` del repo, en vez del agente `explorador`.
- Cambios: `agentes tarea "…" --dir <worktree> --escribir --ejecutar`, con la prueba del módulo en la instrucción, para que el verificador vea si pasa. Si falla, el script escala a Haiku y luego a Sonnet; el `implementador` de Claude solo se usa si el script devuelve `PARA_OPUS` y la tarea sigue siendo de implementación.
- Nunca `--escribir` fuera de un worktree `claude/<tema>`.

## Recursos del Mac

- Nemotron atiende 2 llamadas a la vez (`OLLAMA_NUM_PARALLEL=2`, candado por ranuras): no lances más procesos para "ir más rápido".
- Las herramientas (rg, scripts, pruebas) corren en los 15 núcleos mientras el modelo piensa.
- Lotes largos: `caffeinate -i` solo mientras corren; al terminar, el modelo se suelta solo.

## Medir

- `python3 agentes.py ahorro --dias 7`: tokens por modelo y tokens de Claude evitados. Repórtalo al usuario cuando cierres una tarea grande.
- `python3 agentes.py estado`: Ollama, modelo y buscador web (SearXNG por el túnel). Si algo falta, dilo; no saltes a Claude en silencio.
