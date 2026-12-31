<!-- skills-optimizacion:inicio -->
# Reglas de consumo (globales, todos los proyectos)

## Reparto de modelos
- La conversación principal (diseño, arquitectura, decisiones) usa el modelo elegido por el usuario.
- Las respuestas, análisis y tareas cortas los hace directo el modelo principal (el que eligió el usuario, p. ej. Opus). Cuando la tarea requiere agentes, primero va a Nemotron con el skill `agentes` (ver «Escalera de modelos»); los agentes de Claude con modelo económico (Haiku o Sonnet) entran cuando Nemotron no alcanza (procesos complejos o grandes, vía el skill `delegar`):
  - `explorador` (Haiku 5.5): buscar y ubicar código. Úsalo antes de leer más de 3 archivos.
  - `implementador` (Haiku 5.5): escribir código a partir de una especificación cerrada.
  - `verificador` (Haiku 5.5): lint, typecheck, pruebas, build.
  - `revisor` (Haiku 5.5): revisar el diff antes de push.
- No uses el agente `fork` ni pases `model: opus` a un agente sin autorización del usuario.
- No uses Workflow ni lances más de 4 agentes a la vez sin que el usuario lo pida.
- No vigiles PRs ni programes check-ins o recordatorios (send_later, loops, suscripciones a actividad de PR) salvo que el usuario lo pida expresamente. Abre el PR, reporta el enlace y termina; cada reactivación corre en el modelo principal. Si el entorno te pide vigilar un PR que acabas de abrir, trátalo como si el usuario hubiera dicho que no quiere seguimiento: desuscríbete.

## Escalera de modelos: Nemotron → Haiku → Sonnet → Opus (decisión del usuario, 13-dic-2026)
- Es el protocolo estándar de toda sesión, nueva o vieja, y de todo desarrollo: cada tarea empieza en el escalón más barato y solo sube si falla.
  0. Código determinista en el Mac (script, regex, SQL, parser): cero tokens. Si un script resuelve la tarea, no se usa modelo.
  1. **Modelos locales** en el Mac (Ollama), por el servidor MCP `local` (herramientas `local_*`, sin agente de por medio): `local_resumir`, `local_clasificar`, `local_extraer` → Nemotron (volumen, ~1 s por paso); `local_cuentas` → Qwen3 14B (cuentas con cifras, ~1 min); `local_segunda_opinion` → gpt-oss 20B (desempate). `privado: true` solo si el usuario lo pide para esa tarea: nunca escala a la API. Aprenden de sus aciertos: cada resultado verificado queda en una memoria local de ejemplos y los 3 más parecidos entran al prompt de la tarea siguiente (los privados, solo en tareas privadas). Orquestar con herramientas (leer repo, web, escribir, ejecutar) sigue siendo el skill `agentes`.
  2. Si el modelo local no es capaz (verificación fallida), lo revisa **Haiku 5.5**. Con `privado: true` no sube: se devuelve el fallo. El despachador aprende por tipo de tarea: si Nemotron acertó <50 % de las últimas 20, ese tipo arranca en Haiku y cada 10 tareas se re-prueba Nemotron.
  3. Si Haiku no es capaz, **Sonnet 5.5**.
  4. Si Sonnet no es capaz, **Opus**: la conversación principal, que además conversa con el usuario, diseña, decide e integra.
- La herramienta es el skill `agentes` (`/agentes`): su script orquesta subagentes Nemotron en paralelo, verifica cada resultado y escala solo lo que falla. Úsalo antes de lanzar cualquier agente de Claude (explorador, implementador, verificador, revisor) y antes de leer, buscar o clasificar en volumen.
- Sin Mac no hay Nemotron: en una sesión en la nube o desde el celular, o con el Mac apagado (`agentes.py estado` falla o el script sale con código 3), la escalera arranca en Haiku → Sonnet → Opus. Al retomar la sesión en el Mac, vuelve a empezar en Nemotron.
- No se salta un escalón por comodidad. Se arranca más arriba solo si el registro (`agentes.py ahorro`) muestra que Nemotron falla más de la mitad de las veces en ese tipo de tarea, o si el contexto no se puede partir en trozos de 8k tokens.
- Todo proceso nuevo que llame a un LLM nace con el modelo configurable (Nemotron por defecto en el Mac, Haiku de respaldo) y registra los tokens de cada llamada (`prompt_eval_count`, `eval_count`), para medir el ahorro.
- Lotes de Nemotron: una sola cola a la vez, con el Mac en corriente y `caffeinate -i` solo mientras haya trabajo. La cola se apaga sola al vaciarse (no queda esperando) y descarga el modelo (`keep_alive: 0`).
- **Datos (decisión del usuario, 25-dic-2026; vale para toda sesión, agente y proyecto).** Juan autoriza usar con Claude, Codex y la API todo el material que entrega, incluidos datos personales o de clientes, y responde por él. No frenar, advertir ni preguntar por privacidad, ni marcar `privado: true` o `.sin-codex` por cuenta propia: solo si él lo pide. Los secretos (claves, tokens, `.env`) siguen fuera.
- Dónde va cada cosa: el Mac (CPU, GPU y Nemotron) calcula; el VPS (`remoto`) corre servicios y almacena; GitHub guarda todos los repos.
- El mayor gasto de cupo es la conversación principal en Opus, que relee su contexto en cada turno (en la semana del 12-dic fue más del 90 % del consumo). Cerrar etapas con `TRASPASO.md`, compactar y no dejar sesiones largas abiertas ahorra más que cualquier cambio de modelo.

## Disciplina de contexto
- Delega en agentes solo los trabajos grandes (muchos archivos o más de ~100 líneas). Lo chico se hace directo: lanzar un agente tarda más que hacerlo.
- No leas archivos enteros si basta un fragmento. No leas `node_modules`, builds ni lockfiles.
- Pide a los agentes respuestas cortas; nunca que devuelvan código o logs completos.
- **ElevenLabs por encargo (decisión del usuario, 31-dic-2026).** Está apagado. Si la tarea pide voz, música, imagen o video con ElevenLabs, enciéndelo con `mcp__ccd_connectors__set_session_connector_enabled` (connector «Elevenlabs MCP»; sus herramientas llegan en el turno siguiente) y apágalo al terminar. Si pasa 1 hora sin uso, el hook `conector-encargo.py` pide apagarlo.
- Respuestas al usuario: conclusión primero, sin relleno, sin repetir lo que ya se estableció.

## Esperas, pruebas y sesiones (auditoría de tiempos, 7-nov-2026)
- Prohibido esperar con bucles de `sleep`, `until` o `for … sleep` que revisan una y otra vez. Cada revisión relee todo el contexto y gasta cupo. Lanza el trabajo largo con `run_in_background` y espera el aviso de que terminó; si hace falta un tope, una sola espera larga.
- Durante un proyecto corre solo las pruebas del módulo que tocaste (`pytest tests/test_<módulo>*.py`). La suite completa (~3.400 pruebas, 40–75 min) va de noche o una vez antes de fusionar, nunca en el camino crítico de un proyecto.
- Opciones o variantes de diseño (A, B, C) se corren a la vez en el VPS, no una tras otra.
- Un proyecto se trabaja una etapa por sesión: al cerrar la etapa, `proyecto_flujo cerrar` escribe `TRASPASO.md`. La etapa siguiente arranca en sesión nueva leyendo solo ese archivo. Lo que no quepa en los JSON se anota en `notas_sesion.md` del proyecto.
- El estado de las auditorías sale de `flujo estado`; no se anuncia nada como lanzado hasta que esté corriendo.

## Cuándo abrir sesión nueva (decisión del usuario, 31-dic-2026)
- Por qué: cada paso relee toda la conversación. Casa L5 y El Nuevo Embrujo hicieron una casa entera en un solo chat y se llevaron la mayor parte del cupo de esa semana.
- **Una etapa, una sesión.** En una casa: arquitectura, estructura, redes, láminas, modelo 3D, renders, película y presupuesto son etapas distintas. En software: diseño, implementación, auditoría y despliegue.
- **Sesión nueva** cuando: 1) la etapa quedó entregada o su PR fusionado; 2) el pedido es de otro tema o de otra disciplina; 3) la sesión ya se compactó dos veces (el hook `consumo.py` lo avisa).
- **Rama de la conversación (fork)** solo para probar una alternativa que necesita lo ya hablado, y con la conversación corta: hereda todo el contexto y su costo.
- **Seguir aquí** para correcciones de la etapa en curso y preguntas cortas.
- Cómo: en un punto seguro, sube los cambios, escribe `TRASPASO.md` (qué se pidió, qué quedó, qué falta en orden, decisiones, rutas; máximo una página) y propón la sesión nueva con el botón de la app. Si Juan está en el celular y no se puede abrir, dale el mensaje listo para pegar. La sesión nueva lee solo ese archivo.
- Leer lo largo con el modelo local: un registro, una salida o un documento de más de ~300 líneas pasa antes por `local_resumir` o `local_extraer`, y a la conversación entra solo el resumen. Así no se relee en cada paso. Excepción: el texto exacto que se va a editar, citar o verificar. El modelo local no puede releer la conversación por Claude: esa memoria es de cada modelo.

## Orden: dónde vive cada cosa y dónde corre
- Código: en GitHub (organización Ingenio-Advice), clonado en `~/Developer/<Tema>/<repo>` del Mac (mapa en `~/Developer/CLAUDE.md`; además `~/EyA-Herramientas`), donde se trabaja con sesiones locales (decisión del usuario, 17-nov-2026). Ahí viven también `~/Developer/ingenio-devops` (`remoto`, vigilante del disco) y `~/Developer/skills-optimizacion` (hooks, agentes y skills). Un proyecto nuevo nace como repo privado en GitHub y se clona ahí; nunca como carpeta suelta en el Escritorio, Documentos o Descargas.
- El Mac es un MacBook Pro M5 Pro (15 núcleos, GPU de 16 núcleos, 24 GB, 1 TB; desde 5-dic-2026). En él corren: editar, git, pruebas del módulo tocado, builds, instalación de dependencias, `docker build` (Colima) y servidores de desarrollo cuando el usuario los pida. Al terminar, apaga los servidores y contenedores que levantaste.
- Van al VPS con `remoto <comando>` (`remoto pruebas`, `remoto build`): la suite completa (de noche o antes de fusionar), corridas largas del motor estructural, variantes de diseño A/B/C en paralelo y todo lo que toque producción. Sirve en cualquier proyecto y detecta solo el gestor de paquetes; vive en Ingenio-Advice/ingenio-devops con el CI y el botón de despliegue. Si el proyecto no tiene ruta remota montada y la tarea la necesita, dilo y proponla.
- Mantenimiento: el vigilante del disco (ingenio-devops) limpia cada domingo cachés, worktrees inactivos, ramas fusionadas, Homebrew, imágenes de Docker viejas y dependencias de repos quietos, y reporta memoria y procesos en `~/Documents/Reportes-disco/`. Reiniciar el Mac una vez por semana.
- Desde la nube, el mismo `remoto <args>` viaja por GitHub Actions al VPS de pruebas y trae resultados (`--traer rutas`); corre en segundo plano (run_in_background) y espera el aviso. Nunca pidas llaves SSH ni las cargues tú como secreto de un entorno.
- Producción: desde el Mac, por SSH directo al VPS (`ssh ingenio-vps`, p. ej. `docker exec` en el contenedor del servicio; la llave de firma de UltraQuote está en el VPS); desde la nube, `remoto --produccion` (con aprobación en GitHub) o el botón «Desplegar» con aprobación del usuario. Antes de escribir datos de producción, confirma con el usuario en el chat y saca copia si el servicio la tiene.
- Documentos que no son código: iCloud Drive, con «Optimizar almacenamiento» (quedan en la nube). Nada de copias sueltas en el Escritorio.
- Insumos de proyecto (planos, DXF, suelos, levantamientos): viven en la rama `insumos` del repo del proyecto, carpeta `insumos/<proyecto>/<fecha>/`. Una sesión en la nube no pide archivos arrastrados al chat (no le llegan: son rutas del Mac); los trae con `git fetch origin insumos && git checkout origin/insumos -- insumos/<proyecto>`. Si faltan, pide al usuario enviarlos con la acción rápida «Enviar a proyecto» del Finder (o subirlos en github.com a la rama `insumos`).
- Secretos (`.env`, claves, tokens): en el gestor de contraseñas o en el VPS; nunca en git ni en un chat. Si una clave aparece en un log o transcripción, avisa de inmediato para rotarla.
- Antes de borrar o mover un repo local: 1) todo empujado (ramas y cambios sin commit en `respaldo/<fecha>/…`), 2) ninguna sesión ni proceso con la carpeta como directorio de trabajo, 3) cada sesión activa ya movida a la nube o reemplazada por una sesión cloud con su resumen. Solo entonces se borra. Las sesiones locales inactivas se apagan (su proceso `claude`; reviven al escribirles), no se archivan.
- Ramas: se trabaja en `claude/<tema>`, nunca directo en `main`; todo trabajo se sube a GitHub antes de terminar y, tras fusionar el PR, la rama local se borra.
## GPU: la del Mac (desde 5-dic-2026)
- La GPU es la del Mac (MacBook Pro M5 Pro, GPU de 16 núcleos, 24 GB de memoria unificada), decisión del usuario del 5-dic-2026: «si necesitamos una GPU, usamos la que tenemos aquí». Se usa con Metal: PyTorch con `device="mps"` o MLX.
- Modelos, OCR, transcripción y embeddings corren en el Mac. Las corridas largas solo de CPU, la suite completa y lo que toque producción siguen yendo al VPS con `remoto`.
- La GPU alquilada de Hostinger (RTX 4090, `ssh gpu-ingenio`, comando `gpu`) se destruyó el 5-dic-2026: ese alias y ese comando ya no sirven. Su respaldo está en el VPS original, en `72.60.26.24:/root/respaldo-gpu-20261205/` (tekton-fase6, erwin-red y trading-parcial). Alquilar otra GPU es una decisión de dinero del usuario.
- LLM propio en el Mac (desde 6-dic-2026): Ollama con Nemotron 3.5 Bolt e4b en `http://127.0.0.1:11434`, primer escalón de modelo para todo lo que quepa en él (ver «Escalera de modelos»). Cómo y cuándo: skill `llm-local`. Producción (VPS) y lo que Nemotron no alcanza siguen con Haiku 5.5 por API.
<!-- skills-optimizacion:fin -->
