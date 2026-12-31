# Paquete de eficiencia para Codex

El modelo principal conserva las decisiones y el diálogo. Por defecto, un `implementador` Sol medio explora lo necesario, realiza el cambio y ejecuta las verificaciones pertinentes. Luna queda para lotes mecánicos o búsquedas acotadas que compensen transferir contexto; la revisión independiente con Sol alto se reserva para riesgo significativo o requisitos expresos. Los skills buscan reducir el costo total para usted, incluidos contexto, coordinación y reintentos, sujeto a una solución correcta. Las tareas triviales pueden resolverse directamente.

Para ver los destinos previstos antes de instalarlos en este equipo:

```sh
python3 install.py --dry-run
```

Para instalarlos (o corre `install.sh` en la raíz del repo, que lo incluye):

```sh
python3 install.py
```

El instalador requiere Python 3.11 o superior para validar `config.toml` antes de tocarlo. En Codex Desktop puede usarse el Python incluido en sus dependencias si el `python3` del sistema es anterior.

La instalación global (la hace también `install.sh` del repo) enlaza los skills en `$AGENTS_HOME/skills` (por omisión `~/.agents/skills`) y los perfiles en `$CODEX_HOME/agents` (`~/.codex/agents`) apuntando al repo, así que `git pull` los actualiza. Escribe un bloque marcado en `$CODEX_HOME/AGENTS.md` (con las secciones compartidas tomadas de `config/CLAUDE.md`), fusiona `$CODEX_HOME/hooks.json` (SessionStart, UserPromptSubmit y Stop hacia `hooks/` del repo; respaldo `hooks.json.bak`) y cuatro ajustes en `[agents]` de `config.toml`. Conserva el resto de esos archivos. Los cambios aparecerán en sesiones nuevas; puede requerirse reiniciar Codex. Un skill o perfil previo que no sea enlace se renombra a `*.previo-<fecha>`. El instalador no altera el modelo principal, permisos, herramientas, conexiones, variables de entorno ni otros proyectos.

`CODEX_HOME` y `AGENTS_HOME` cambian los destinos. El instalador se detiene si encuentra un `AGENTS.override.md` activo que ocultaría las instrucciones nuevas. La vista previa enumera destinos; para inspeccionar el texto, consulta los archivos del paquete y el bloque generado antes de instalar.

Para un proyecto nuevo que vaya a ejecutarse en nube, lleva una copia portátil al repositorio después de revisar su vista previa:

```sh
python3 /ruta/del/repo/codex/install.py --project /ruta/del/proyecto --dry-run
python3 /ruta/del/repo/codex/install.py --project /ruta/del/proyecto
```

Esto crea `.agents/skills`, `.codex/agents` y un bloque en `AGENTS.md` del proyecto. Revisa y confirma esos archivos según el flujo normal del proyecto para que lleguen al host remoto. El perfil global local no se sincroniza por sí solo. Si el host remoto no recibe archivos del repositorio, incluye en el prompt de creación de la tarea la política y los modelos, o configura allí el mismo paquete. El instalador no hace commit ni push.

Cada ejecución que cambia archivos guarda un `manifest.json` y copias originales bajo `.codex/backups/eficiencia-codex/`. Para revertir, restaura desde el respaldo los archivos con `existed: true` y elimina sólo los archivos con `existed: false`, comprobando antes que coinciden con `new_sha256`; así evitas borrar cambios posteriores. Los archivos ajenos a la lista del manifest permanecen intactos.

Decisiones esperadas: una corrección cosmética corta puede resolverse sin agente; una implementación normal usa un solo Sol para cambio y verificaciones; autenticación agrega revisión independiente Sol alto y mantiene decisiones en el principal; si falta un modelo económico se comunica y se usa sustituto comparable cuando proceda, sin cambio silencioso a Astra; una tarea en nube sin los archivos portátiles recibe la política en su prompt.

## Primero los modelos del Mac

La instalación global incluye cuatro [controles de Codex](https://developers.openai.com/codex/hooks/) para el perfil de este Mac. La opción `--project` no instala estos controles. El servidor MCP `local` tiene que estar configurado y Ollama abierto para que funcionen las llamadas. Comprueba el servidor con `codex mcp get local`.

Para actualizar solo los controles desde la raíz del repositorio, usa `python3 codex/install.py --solo-local-primero --dry-run` y después `python3 codex/install.py --solo-local-primero`. Este modo conserva el perfil de agentes, los demás controles y el registro de servidores. El instalador guarda la copia ejecutable en `~/.codex/local-primero/control.py` para que cambiar de rama no cambie el comportamiento instalado. Si usas otro `CODEX_HOME`, las rutas están bajo ese directorio.

### Activación

En Codex, abre **Configuración → Hooks** o escribe `/hooks` en la terminal interactiva de Codex. Revisa las cuatro entradas que ejecutan `local-primero/control.py` con Python y aprueba las que correspondan. Codex omite los controles pendientes de revisión. Comprueba el resultado en una sesión nueva. Si cambia la definición de un control, Codex puede pedir otra revisión.

### Cuándo intervienen

| Petición directa con datos suficientes | Primera herramienta |
| --- | --- |
| Resumir un texto o archivo local | `local_resumir` |
| Clasificar mensajes con etiquetas definidas | `local_clasificar` |
| Extraer campos de un texto | `local_extraer` |
| Hacer cuentas o calcular porcentajes | `local_cuentas` |
| Elegir entre dos respuestas | `local_segunda_opinion` |

1. `UserPromptSubmit` reconoce en el Mac las peticiones directas por reglas de lenguaje. No envía el mensaje a otro modelo para decidir. Las tareas ambiguas, las preguntas de programación y el trabajo de arquitectura siguen el flujo habitual.
2. `PreToolUse` rechaza las alternativas cubiertas, como comandos, ediciones, delegación y otras llamadas MCP, mientras falta el primer intento. Exige `privado: true` en la herramienta elegida para impedir que el servidor escale a Claude.
3. `PostToolUse` registra el resultado de la llamada. Si el intento local falla, Codex puede continuar e informar del fallo. El control no invoca a Haiku.
4. `Stop` pide un nuevo intento si Codex trata de terminar sin pasar por la herramienta. Solo lo hace una vez para evitar un ciclo. Una omisión queda visible en el informe.

**Límites.** Estos controles cubren solicitudes reconocidas y eventos que Codex expone al perfil local. El modelo principal sigue participando en la conversación. Las llamadas al modelo y algunas herramientas alojadas, como la búsqueda web, quedan fuera del bloqueo. Un control desactivado, sin aprobar o que exceda el tiempo disponible puede dejar pasar una acción. El modo privado del MCP evita el escalado de esa llamada. No vuelve privado lo que se escribe en el chat.

Si el proyecto está marcado con `.sin-codex` o el material es confidencial, continúa en Claude y evita pegar originales en Codex. Las reglas de detección son una ayuda y no garantizan identificar todos los datos sensibles.

### Medición durante una semana

Consulta el informe en el Mac con `python3 -I ~/.codex/local-primero/control.py --informe`. La ventana empieza con el primer uso y dura siete días consecutivos. Reinstalar conserva la fecha original. Los controles siguen funcionando al finalizar la medición.

El informe permite comparar cuántos turnos eran aptos, cuántos tuvieron intento local, cuántos fallaron y qué alternativas se bloquearon. Distingue los tiempos de ejecución de la calidad de la respuesta. Un intento registrado no demuestra que la respuesta sea correcta ni permite calcular por sí solo el ahorro de cupo. El registro del control se guarda localmente, sin textos, argumentos, respuestas ni rutas de proyecto. Es independiente de los registros y la memoria del servidor MCP.

Para desactivar la política, deshabilita las cuatro entradas de `local-primero/control.py` en **Configuración → Hooks**. Las herramientas locales seguirán disponibles bajo demanda.
