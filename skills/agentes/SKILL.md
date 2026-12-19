---
name: agentes
description: Protocolo estándar de trabajo con agentes en escalera Nemotron → Haiku → Sonnet → Opus. Nemotron (Ollama en el Mac, GPU del M5 Pro) hace primero cada subtarea como agente con herramientas (leer, buscar, web, escribir, ejecutar); un verificador revisa y solo lo que falla sube a Haiku, luego a Sonnet, y lo que nadie resuelve vuelve a la conversación principal (Opus). Usar cuando el usuario escriba /agentes, pida "usa agentes", "orquesta", "procesa este lote", y por defecto antes de lanzar cualquier agente de Claude (explorador, implementador, verificador, revisor) o de leer, buscar o clasificar en volumen.
---

# /agentes: escalera Nemotron → Haiku → Sonnet → Opus

Regla del usuario (13-dic-2026): toda tarea empieza en Nemotron. Si Nemotron no es capaz, la revisa Haiku; si Haiku no, Sonnet; si Sonnet no, Opus (esta conversación). Sin excepciones por comodidad.

La herramienta es `~/Developer/skills-optimizacion/skills/agentes/scripts/agentes.py` (en adelante `agentes`). Lo de Haiku y Sonnet lo lanza el propio script con `claude -p`; el script nunca llama a Opus.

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

- Si la sesión corre en la nube o desde el celular, o el Mac está apagado, Nemotron no existe: la escalera arranca en **Haiku → Sonnet → Opus** con los agentes de Claude de siempre (explorador, implementador, verificador, revisor). No se espera al Mac ni se pide prenderlo.
- Cómo saberlo: sin `~/Developer/skills-optimizacion` en la máquina, o si `agentes.py estado` falla, o si `agentes.py` sale con código 3 (`NEMOTRON_NO_DISPONIBLE`).
- Al retomar la sesión en el Mac, vuelve el escalón Nemotron: corre `agentes.py estado` al primer trabajo con agentes y, si responde, la tarea siguiente ya empieza en Nemotron.

## Cuándo no pasa por Nemotron

- Contexto de más de ~8.000 tokens que no se pueda partir (un archivo enorme que hay que entender entero).
- Tareas que se miden ya y Nemotron falló más de la mitad de las veces: arranca en el nivel que sí funcionó (el registro lo dice).
- Producción en los VPS: sigue con Haiku por API (el Mac se duerme y viaja).
- Lo que un script determinista resuelve: ni Nemotron, se escribe el script.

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
