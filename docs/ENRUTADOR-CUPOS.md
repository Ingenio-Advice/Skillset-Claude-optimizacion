# Enrutador Claude ↔ Codex con interruptor de cupo (diseño, 20-dic-2026)

Estado: E1 (medidor e interruptor) fusionada en #46. E2 (`herramientas/codex_delegar.py`, envuelta por el MCP `local`) fusionada en #47; ver «Uso de `codex_delegar`». E3 (escalera medida en `agentes.py`) fusionada en #48; ver «Enrutador en `agentes.py` (E3)». E4 (`codex review` y `AGENTS.md` compartido) fusionada en #50. E5 (instalador único y doctor, `herramientas/kit.py`) fusionada en #51. E6 (hooks y relevo) en #49; ver «Hooks de Claude y relevo (E6)».

## Qué resuelve

- Claude es la pantalla principal y la que decide. Codex (plan Pro $100, aparece como "prolite")
  trabaja detrás, con la misma escalera de modelos.
- Ningún proveedor debe llegar al 100 %. Al 98 % se apaga y el trabajo pasa al otro.
- Al reiniciarse la ventana, un vigilante lo vuelve a encender solo.
- El usuario no hace nada. Solo recibe avisos del Mac al 70, 85 y 95 %, y uno al apagar y otro al
  encender.

## De dónde sale el cupo (verificado, sin gastar)

| Proveedor | Fuente | Qué trae | Costo de leerlo |
|---|---|---|---|
| Codex | último evento `token_count` del rollout más reciente en `~/.codex/sessions/AAAA/MM/DD/rollout-*.jsonl` | `rate_limits.primary.used_percent` (entero, 1 % de resolución), `window_minutes: 10080` (semanal), `resets_at` (epoch), `plan_type` | cero: es leer un archivo |
| Codex (confirmación) | `codex app-server`, método JSON-RPC `account/rateLimits/read` tras `initialize` | lo mismo, en vivo | sin turno de modelo; medido el 20-dic-2026: 12 llamadas, ningún rollout nuevo y el cupo siguió en 2 % (resolución de 1 %). Se usa solo para la lectura fresca tras un reinicio y en `cupos.py estado --vivo` |
| Claude | JSON que Claude Code le pasa al script de la barra de estado | `rate_limits.five_hour.used_percentage/resets_at` y `rate_limits.seven_day.used_percentage/resets_at` | cero; solo existe mientras haya una sesión abierta y tras la primera respuesta |

Lo que **no** existe: ningún comando de `claude` que dé el cupo fuera de una sesión, y ningún
hook que lo reciba. Por eso la barra de estado lo escribe a disco y todos los demás lo leen de ahí.

Ejemplo real de hoy: Codex va en 1 % semanal y se reinicia el 27-dic-2026 a las 07:22 (Bogotá).

## Piezas

```
barra de estado (cada turno) ──► ~/.local/state/cupos/claude.json
rollouts de Codex ────────────┐
vigilante launchd (cada 5 min)├─► ~/.local/state/cupos/interruptor.json ◄── enrutador
codex app-server (si hay duda)┘          (encendido/apagado por proveedor)    (agentes.py, MCP local, hooks)
                                   └─► avisos de macOS (osascript)
```

1. **`herramientas/cupos.py`**: una sola librería, sin dependencias.
   - `leer_codex()`, `leer_claude()` y `estado()`.
   - `disponible(proveedor, costo_estimado_pct=0)` y `apagar/encender(proveedor, motivo)`.
   - Uso por consola: `cupos.py estado|vigilar|forzar <proveedor> on|off`.
   - Escribe el archivo de estado de forma atómica (escribe en temporal y renombra) para que nadie lea uno a medio escribir.
2. **`hooks/barra-cupos.sh`**, la barra de estado de Claude Code. Guarda `rate_limits` en
   `claude.json` y muestra el semáforo, por ejemplo: `Claude 5h 42% · sem 31% │ Codex sem 1% (27-dic)`.
   Hoy no hay `statusLine` configurada, así que no reemplaza nada.
3. **Vigilante**: `launchd` con `co.ingenio.vigilante-cupos.plist`, cada 300 s, que corre
   `cupos.py vigilar`. Lo corre el sistema operativo, no la conversación, así que gasta cero tokens.
   Recalcula, avisa y enciende o apaga.
4. **Enrutador**: no hizo falta una función `elegir()`; cada consumidor pregunta
   `cupos.disponible(proveedor, cupos.costo_estimado(modelo))` antes de cada peldaño.
   - `agentes.py: resolver()` (E3, hecho): la escalera pasa de `nemotron → haiku → sonnet` a
     la escalera medida (ver «Medición real»). Cada peldaño cuyo proveedor esté apagado se salta.
   - `servidor_mcp.py: resolver_tarea()` (hecho): si Claude está apagado, `nube()` llama a
     `codex_delegar` (terra-medium, solo lectura) en lugar de Haiku, y su respuesta pasa por la misma
     validación que la de Haiku. Si los dos están apagados, queda solo Nemotron. Lo privado no llega a `nube()`.
     Si Claude está encendido pero Haiku falla, no se prueba Codex.
     Codex arranca sin su configuración personal (`sin_config`): con ella vuelve a llamar a las herramientas locales.
   - La herramienta nueva `codex_delegar` del MCP `local` (etapa E2) pregunta `disponible("codex")`
     antes de lanzar `codex exec`.
5. **Hooks de Claude (E6 y E7)**. Desde el 90 % avisan. Al 98 % un control local
   pasa el pedido apto a una sesión nueva de Codex y detiene ese trabajo en Claude.
   Si Codex tampoco tiene cupo, siguen disponibles los modelos locales.
6. **`herramientas/revision_codex.py`** (E4): `codex review` como revisor barato antes del push.
   Complementa al agente `revisor` (Haiku); no lo reemplaza.
   - Corre `codex exec -s read-only -C <raíz> review -m <modelo> --base main --json -o <tmp>`.
     Solo lectura; si el comando llegara a llevar una bandera de escritura o de saltar el sandbox,
     la herramienta se niega antes de lanzarlo.
   - Nivel por defecto `terra-medium` (`sol-medium` con `--nivel`; `astra-high` solo si se pide).
   - Antes de lanzar: `cupos.disponible("codex", cupos.costo_estimado(modelo))`. Sin cupo, con
     el interruptor apagado o sin el binario, sigue sin Codex y lo dice en una línea (código 0).
   - No envía nada si el repo tiene `.sin-codex` en la raíz (convención para repos privados) o si
     el diff toca archivos con pinta de secreto (`.env`, llaves, `credentials.json`…).
   - Los secretos se buscan con `--no-renames` (un `.env` renombrado también cuenta) y también en lo
     que está sin commit; lo sin commit no viaja (`--base` revisa solo `base...HEAD`) y se avisa.
   - Devuelve solo los hallazgos (`[P1] título — archivo:línea`, máx. 15 líneas) y una fila en
     `registro.jsonl` con `tipo: "codex_review"`, tokens, créditos, segundos y el cupo antes y después.
   - Tokens: `codex exec review` revisa en un subhilo (`source: {subagent: "review"}`) y el `--json`
     del hilo padre no trae uso. Se leen del rollout de ese subhilo (mismo cwd, escrito tras el
     arranque). `output_tokens` ya incluye el razonamiento: no se suma dos veces al costo.
   - Medido el 20-dic-2026 (terra-medium, esta rama): 109 k tokens de entrada (77 k en caché),
     1 k de salida, ~0,04 USD ≈ 1 crédito, 11 s; cupo semanal de Codex 2,0 % → 2,0 %.
   - Uso: `python3 herramientas/revision_codex.py [--base main] [--nivel sol-medium] [--repo RUTA]`.
7. **`herramientas/sincronizar_agents.py`** (E4): reglas compartidas `CLAUDE.md` → `AGENTS.md`.
   - Por defecto `~/.claude/CLAUDE.md` → `~/.codex/AGENTS.md`; `--repo RUTA` hace lo mismo con
     el `CLAUDE.md` y el `AGENTS.md` de un repo.
   - Conserva el preámbulo previo al primer `##` (sin el título `#`).
   - Filtra lo que solo existe en Claude: las secciones de reparto y escalera de modelos, las
     zonas `<!-- solo-claude -->…<!-- /solo-claude -->` y las oraciones que nombran agentes, hooks,
     skills, la app, sesiones o `run_in_background`. Salta las secciones cuyo título ya está en el
     destino fuera del bloque (las que copia `codex/install.py`).
   - Añade «Solo para Codex»: no leer secretos, no saltar el sandbox, producción/VPS/SSH/dinero/
     borrados quedan con Juan, los datos privados no se procesan.
   - Escribe solo dentro de `<!-- claude-compartido:inicio sha256=… -->` … `<!-- claude-compartido:fin -->`.
     Lo de fuera queda byte a byte. Sin `--aplicar` solo muestra el diff; con `--aplicar` copia
     antes el archivo a `AGENTS.md.bak-AAAAmmdd-HHMMSS`. Si la huella no coincide (bloque editado
     a mano), exige `--forzar`. Marcadores dobles o sueltos: error, no escribe.
   - `--comprobar` (para el doctor de E5): solo lectura, sale 0 si está al día, 1 si no, 2 si hay error.

## Medición real (20-dic-2026) y orden de la escalera

34 corridas sobre una copia de FULTR (664 pruebas), una por modelo y tarea. Datos crudos, tareas y
script en `benchmarks/codex-vs-claude-2026-12/`. Cuatro tareas reales:

- **T1**: renombrar en 4 archivos.
- **T2**: función nueva verificada con una prueba oculta.
- **T3**: corregir 2 errores sembrados.
- **T4**: revisión de código con 3 errores sembrados.

| Modelo (esfuerzo) | Aciertos | USD equivalente por tarea | Créditos Codex por tarea | Segundos |
|---|---|---|---|---|
| Codex luna (low) | 3/4 (falló T3) | 0.004 | 0.1 | 21 |
| Claude haiku | 4/4 | 0.007 | — | 19 |
| Codex terra (medium) | 4/4 | 0.038 | 0.95 | 14 |
| Codex sol (low) | 4/4 | 0.060 | 1.5 | 20 |
| Codex sol (medium) | 4/4 | 0.066 | 1.65 | 24 |
| Claude sonnet | 4/4 | 0.086 | — | 20 |
| Claude opus (T3 y T4) | 2/2 | 0.181 | — | 19 |
| Codex astra (high) | 4/4 | 0.385 | 9.6 | 40 |
| Codex astra (ultra) | 4/4 | 0.432 | 10.8 | 43 |

**Consumo de cupo de Codex:** las 24 corridas de Codex (98,5 créditos en total) movieron el cupo
semanal de 1 % a 2 %. Con pasos de 1 % la cifra es gruesa: un punto equivale a algo entre 50 y 150
créditos. Eso da del orden de miles de tareas medianas por semana. Una tarea de Astra, la más cara,
gasta alrededor de 0,1 punto.

**Escalera resultante** (cada peldaño se salta si su proveedor está apagado):

```
nemotron → haiku → codex terra-medium → codex sol-medium → sonnet → codex astra-high → opus
```

- Luna no entra para corregir código: falló T3. Puede servir para renombrados o búsquedas.
- Astra `ultra` no se usa por defecto. Cuesta más que `high` y no acertó más.
- Con Claude apagado, el peldaño de Haiku pasa a terra-medium y el de Sonnet a sol-medium.
- **`costo_estimado`:** 1 punto para Astra y 0 para el resto. El corte efectivo queda así: Astra
  se apaga al 97 % y los demás al 98 %.
- **Límite de la medición:** son 4 tareas, una corrida cada una, sin repetición. Sirve para
  ordenar la escalera, no para afirmar tasas de acierto. El registro de `agentes.py` la recalibra
  con las tareas reales.

## Reglas del interruptor

| Situación | Qué pasa |
|---|---|
| Codex semanal ≥ 98 % (o `usado + costo_estimado ≥ 98`) | Codex se apaga. Todo lo delegable va a Haiku o Sonnet hasta `resets_at`. |
| Claude 5 h ≥ 98 % | Los subagentes y lo delegable van a Codex. La conversación principal no se puede mover sola: el sistema escribe `TRASPASO.md` y avisa. La ventana de 5 h vuelve sola. |
| Claude semanal ≥ 98 % | Igual que el anterior, más el relevo E6: la conversación sigue en Codex, con el traspaso, hasta el reinicio. |
| Los dos apagados | Solo los modelos locales. Lo que no puedan hacer queda en cola con la fecha del primer reinicio, y se avisa. |
| Dato `privado: true` | Nunca va a Codex (OpenAI), con o sin cupo. |
| Dato viejo (Claude sin sesión hace más de 5 h) | Si `resets_at` ya pasó, esa ventana se da por reiniciada. Si no, se usa el último valor. |

**Por qué se corta antes de llegar:** el corte no es solo `usado ≥ 98`. Se apaga también si
`usado + costo_estimado(tarea, modelo) ≥ 98`. Codex reporta el uso en pasos de 1 % y una tarea
grande de Astra en esfuerzo `ultra` puede consumir varios puntos de golpe. Sin esta suma, el 98 %
llega tarde. Según la medición, `costo_estimado` es 1 punto para Astra y 0 para los demás
modelos.

**Aviso útil, no solo de nivel:** el aviso del 70 % calcula a qué ritmo se viene gastando el cupo
y la fecha estimada en que se agotaría. Avisa solo si esa fecha cae antes del reinicio. Un 70 % a
un día del reinicio no es problema; un 40 % el primer día sí puede serlo.

## Cómo se vuelve a encender (vigilante)

1. Cuando `ahora ≥ resets_at + 2 min`, el proveedor pasa a **prueba**.
2. En prueba se hace una lectura fresca:
   - Codex: con `account/rateLimits/read`; si no responde, se espera al primer `token_count` nuevo.
   - Claude: la escribe la barra de estado en el siguiente turno.
   - Si `used_percent < 98` y `resets_at` avanzó, pasa a **encendido** y avisa «Codex de vuelta».
3. Si la lectura sigue alta (la ventana no se reinició), vuelve a **apagado** con el nuevo
   `resets_at`. Así no rebota entre encendido y apagado.
4. `cupos.py forzar codex on` deja que el usuario lo encienda a mano. Queda registrado.

Cada cambio de estado se anota en `~/Library/Caches/agentes/registro.jsonl`, el mismo registro de
`agentes.py ahorro`. Así el reporte de ahorro muestra cuántas tareas se desviaron y a dónde.

## Enrutador en `agentes.py` (E3)

- Escalera (`ESCALERA` en `skills/agentes/scripts/agentes.py`): `nemotron → haiku → terra-medium →
  sol-medium → sonnet → astra-high → opus`. Luna no está (no arregla código) ni astra-ultra.
- Antes de cada peldaño: `cupos.disponible(proveedor, cupos.costo_estimado(modelo))`. `cupos.py` se
  carga con `importlib` (ruta: `AGENTES_CUPOS_PY`, `CUPOS_PY` o `herramientas/cupos.py`). Si no se
  puede cargar o la lectura es desconocida, nada se apaga.
- Claude apagado: quedan terra-medium y sol-medium donde estaban Haiku y Sonnet (y astra-high).
  Codex apagado: la escalera Claude de siempre. Los dos apagados: vuelve a la conversación (Opus).
- `--privado`: nunca Codex. Con Claude apagado, una tarea privada no sale del Mac: vuelve a Opus
  con el motivo «tarea privada con Claude apagado».
- `--hasta <peldaño>` corta la escalera (por defecto `astra-high`; `--hasta sonnet` = sin Astra).
- Codex se llama solo por `codex_delegar.delegar_codex()` de E2 (`herramientas/codex_delegar.py`,
  ruta cambiable con `AGENTES_CODEX_DELEGAR_PY`), con `escribir` según `--escribir` y el mismo
  `registrar` de `agentes.py`. Si el archivo no existe (E2 sin fusionar) los peldaños Codex se
  saltan con «sin conector Codex (E2)». Una negativa, error o timeout de E2 cuenta como rechazo y
  la escalera sigue.
- Registro: cada decisión es una fila `evento: "ruta"` con `peldano`, `proveedor`, `modelo_ruta`,
  `accion` ∈ salto, intento, rechazo, resuelto, fin, y `motivo`. No llevan `modelo`, así que no
  tocan el aprendizaje por tipo (que solo lee `evento: "intento"`).
- `agentes.py ahorro` separa tokens locales y de Codex y cuenta qué proveedor terminó cada subtarea.

## Relevo automático de Claude a Codex (E7)

Juan sigue trabajando en Claude Code. Al llegar al 98 % de la ventana de cinco horas
o de la semana, el siguiente control con un pedido pendiente abre una sesión persistente
de Codex. La app del Mac intenta mostrarla al terminar. No hace falta escribir «delega»
ni copiar el texto a otro chat. Una conversación ociosa no se reanuda por su cuenta.

### Cuándo se activa

- La barra de Claude deja el consumo en `~/.local/state/cupos/claude.json`. El control
  consulta esa lectura y el interruptor del kit. Una lectura ausente o vencida, un apagado
  manual sin lectura suficiente o `forzar claude on` no disparan el relevo.
- **App de escritorio.** No corre la barra, así que `claude.json` puede quedar viejo y el
  98 % no se ve antes de llegar. El respaldo es el rechazo mismo: cuando Claude contesta
  «You've hit your session/weekly/monthly spend limit · resets …», `cupos-turno.py` lo
  registra en `~/.local/state/cupos/claude-agotado.json` con la ventana y la hora de
  reinicio, y Claude queda apagado hasta esa hora más el margen. Lo toma de `StopFailure`
  o, si la app no lo dispara, del registro de la sesión al llegar el mensaje siguiente.
  El límite de un solo modelo (Fable) no apaga a Claude, un texto sin hora legible no
  registra nada, y una lectura de la barra con una ventana posterior deja sin efecto el
  rechazo. `forzar claude on` sigue mandando.
- `UserPromptSubmit` entrega el pedido al llegar y lo bloquea en Claude si Codex lo toma.
  Si el cruce ocurre trabajando, `PreToolUse` deniega la siguiente herramienta y detiene
  el turno. Ante `StopFailure` con `rate_limit` también se intenta retomar si se cumple
  el umbral. El control de E6 para subagentes `Agent|Task` se conserva.
- En mitad de un turno se necesita un pedido recuperable de la misma sesión. Se pasa
  el último pedido escrito, sin enviar la conversación completa, las salidas de herramientas
  ni los adjuntos. Un «sigue» puede recuperar el pedido inmediatamente anterior si es apto.
  Codex comprueba lo pendiente en la carpeta. Los acuerdos que solo constan en mensajes
  anteriores pueden faltar en la sesión nueva.
- Sin cupo de Codex se omite la ejecución. Si falla el inicio se conserva el aviso de E6
  y, para un pedido de texto apto al entrar, un `TRASPASO.md` de respaldo por ventana.
  Este archivo solo incluye el pedido actual y el estado de Git. Un arranque confirmado
  no modifica ese archivo.

### Qué puede cambiar

`herramientas/relevo_codex.py` usa el conector del kit y `gpt-6.1-terra` con esfuerzo medio.
El proceso se ejecuta separado de Claude. El modo habitual es `read-only`. Una petición
explícita de edición puede usar `workspace-write` sin red en la raíz de una rama `codex/*`.

En `main` o `claude/*`, `carpeta_relevo.py` prepara una carpeta hermana con una rama
`codex/relevo-…` desde el último commit de la tarea, si incluye el último `main` conocido
localmente. No cambia de rama en la carpeta de Claude. Puede trasladar al nuevo árbol
modificaciones de código ya versionado, sin alterar el índice original. Si hay archivos
nuevos, eliminados, cambios ajenos a código admitido o una base atrasada, Codex sigue en
lectura e indica qué quedaría pendiente. Las carpetas de relevo quedan disponibles para
revisión. Este mecanismo no publica cambios ni fusiona ramas.

No se delegan adjuntos, pedidos identificados como privados o peligrosos, carpetas con
`.sin-codex` en su ruta ni árboles internos de Claude. La detección por texto es preventiva
y no identifica todo dato sensible. Para excluir un proyecto confidencial completo se
usa `.sin-codex` en su raíz. Se conservan las reglas sobre secretos, dinero, borrados y
producción. Codex utiliza el cupo de la cuenta conectada.

### Cómo comprobarlo o desactivarlo

El manifiesto incluye E7. Para registrar únicamente el relevo con el kit actualizado
se usa el instalador siguiente. Sin argumentos muestra una vista previa.

```sh
python3 ~/.local/share/kit-cupos/herramientas/instalar_relevo.py --aplicar
python3 ~/.local/share/kit-cupos/herramientas/instalar_relevo.py --comprobar
```

Los instaladores se niegan a correr desde una copia de `kit-cupos.respaldos`. `--aplicar` retira
los hooks del relevo que hayan quedado apuntando a esas copias y `kit.py doctor` los señala.

Se guarda una copia privada de `~/.claude/settings.json` antes de cambiarlo y se respetan
los controles existentes. `--quitar` retira solo los agregados por este instalador y apaga
el arranque desde el control anterior. `CUPOS_SIN_RELEVO_CODEX=1` lo suspende para un
proceso. El archivo `~/.claude/apagar-hooks/cupos-turno` apaga el control de turno completo.

Cada pedido se identifica por sesión de Claude, ventana, reinicio y texto. Repetirlo en
esa ventana reutiliza la referencia. Los trabajos de una carpeta esperan su turno.
El control espera hasta cuatro segundos la confirmación `thread.started`. Si sigue
pendiente, frena el turno duplicado y deja que el proceso termine en segundo plano.
En `~/.local/state/cupos/sesiones-codex/` queda un JSON por pedido con estado, motivo,
identificador del hilo cuando lo hay, carpeta alternativa si aplica y métricas al terminar.
El texto del pedido se entrega por una tubería y no se guarda en ese JSON. La sesión
persiste en Codex y puede abrirse con `codex://threads/<thread_id>`.

Véanse la [referencia de controles de Claude Code](https://code.claude.com/docs/en/hooks)
y la [ejecución no interactiva de Codex](https://developers.openai.com/codex/noninteractive/).

## Escalera obligatoria (26-dic-2026)

**Qué falló la noche del 25 al 26 de diciembre.** Cero inferencias locales y Codex de 0 a 98 % de la semana en 5 h 17 min.

| Falla | Causa | Mecanismo |
|---|---|---|
| Nadie usó Nemotron | El hook solo recordaba. Además daba la escalera por cumplida con cualquier llamada `mcp__local__*` de toda la vida de la sesión, incluida `codex_delegar` | Boleta por encargo, emitida por una inferencia local real (`escalera.py`, `cupos-agente.py`) |
| Se arrancó en Sonnet con una frase | El skill aceptaba «decirlo en una línea» | Se quitó la excepción; Sonnet exige que Haiku haya intentado |
| Codex abrió 118 subagentes | El lanzador cargó `codex_delegar.py` del repositorio de trabajo, 21 cambios atrás, sin `agents.enabled=false` | Toda copia delega en la del kit; si aparece un subagente, se corta la tarea |
| Codex se llamó sin pasar por Nemotron ni Haiku | `codex_delegar` no pedía nada, y dos programas propios de la sesión (`cx.py`, `codex_bg.py`) lo lanzaban por fuera | La misma boleta rige para `codex_delegar` (terra exige Haiku; sol exige terra; astra exige Sonnet) y el guardia niega los programas ajenos al kit que lo llamen |
| El gasto no se veía | El registro sumaba solo la sesión directa | Se suma el árbol completo desde los registros de Codex |
| Los avisos no frenaron | Solo avisaban hasta el 98 % | Menos relectura por paso (abajo); de respaldo, 12 M de tokens por tarea y un aviso al gastar 20 puntos semanales en 24 h |
| Se reportó algo que no pasó | La sesión contó la orden dada como hecho | `uso_real.py` lee los registros |

**En qué se fue Codex.** De 1.111 M de tokens de entrada, 98,4 % fue contexto releído; texto nuevo, 17,8 M; respuestas, 3,2 M. Los subagentes pusieron 81 % del total. Fueron 11.634 pasos, con unos 276 tokens escritos y 95.000 releídos en cada uno. Lo releído, en tokens:

| Origen | Sesiones directas | Subagentes |
|---|---|---|
| Arranque fijo (instrucciones, herramientas, complementos) | 43 % | 37 % |
| Salidas de comandos que se quedaban en la conversación | 41 % | 44 % |
| Lo que Codex mismo escribió y razonó | 12 % | 17 % |
| Imágenes (estimado a 1.500 tokens cada una), encargo y otros | 4 % | 3 % |

**Cómo se optimiza.** El gasto es tamaño del contexto por número de pasos, y `codex_delegar.py` ataca los dos:

- Arranque limpio: sin complementos, apps, servidores MCP personales ni subagentes. Pasa de 102 KB a unos 56.
- Resumen automático a los 60.000 tokens (`COMPACTAR`), en vez de arrastrar la conversación hasta más de 150.000.
- El encargo le pide agrupar lecturas y comprobaciones en pocos pasos y no volcar archivos enteros.

Simulación de esa noche con los mismos pasos: de 1.114 M a unos 475 M (−57 %). Con las tarifas de la API como peso (lo releído vale la vigésima parte de lo nuevo), el ahorro estimado es de cerca de un tercio; cómo pesa ChatGPT Pro cada parte no se conoce. Se probó recortar las salidas de comandos a 4.000 y 2.500 tokens y se descartó: no ahorra si hay que volver a pedirlas. La tarea más grande quedaría en 10,8 M; por eso el tope de respaldo es 12 M y no corta trabajo normal.

Prueba con el Codex instalado (0.180.0-alpha.5.1) contra un servidor falso local, 14 pasos iguales: 1,20 M antes y 0,64 M ahora, con dos resúmenes y sin herramientas de subagentes. El servicio real de OpenAI hace el resumen por otra vía; queda por ver su calidad en una tarea larga.

**Los tres modelos locales.** Antes de dar la boleta intentan dos: Nemotron y, si falla, Qwen (cuentas) o GPT-OSS (lo demás). `agentes.py tarea` hace lo mismo antes de subir a Haiku; `lote` no, porque cambiar de modelo por cada ítem costaría minutos. Lo que la conversación principal calcula por su cuenta no pasa por aquí: el control ve herramientas, no razonamiento.

**Las cuentas las revisa el código.** En la primera prueba real (26 de diciembre, 8:25) Qwen planteó bien un presupuesto, falló la última multiplicación (29.655.625 en vez de 29.699.513) y el modelo verificador lo aprobó. Ahora los agentes locales tienen `calcular`, una calculadora exacta, y `aritmetica.py` rehace cada operación «a × b = c» de la respuesta: si una no da, se rechaza sin preguntarle a ningún modelo y Qwen recibe el resultado correcto para rehacerla una vez. Eso no basta: en una segunda prueba Nemotron olvidó los 23 días de una nómina con todas las operaciones exactas. Por eso, en `boleta` y `tarea`, una cuenta con cifras la hacen Nemotron y Qwen por separado y solo vale si llegan al mismo valor; si no, sube a Haiku con los dos resultados. El precio es tiempo: entre uno y cuatro minutos por cuenta. `lote` no lo hace: ahí solo se rehacen las operaciones escritas.

**Ollama colgado.** En esa misma prueba Ollama se quedó 10 minutos cargando Nemotron después de soltar GPT-OSS. La verificación se corta a los 60 s y se repite una vez.

**Modos.** `escalera.py modo observar` (de fábrica) anota lo que habría negado; `modo exigir` bloquea. Lo cambia Juan.

**Permisos.** Solo cuentan si Juan los escribe como mensaje completo: «permiso escalera», «permiso codex», con horas opcionales («permiso codex 6 h»; 12 por defecto, 24 máximo). «quitar permisos» los cierra.

**Comprobado.** 39 formas de saltarse el control, negadas; 17 órdenes de trabajo normal, admitidas. Con las 12.529 órdenes reales de tres días, habría negado 71 lanzamientos de `cx.py` y `codex_bg.py`; el resto de las negativas (51) son casi todas del desarrollo de este mismo kit. Con Claude sin cupo, a Codex solo se le pide el intento local.

**Límites conocidos.** El Codex instalado solo se ha probado contra un servidor falso; con el servicio de OpenAI, desde el 2 de enero, cuando vuelva el cupo. El guardia de Bash frena atajos, no a quien quiera engañarlo a propósito: un programa compilado o un texto cifrado pasarían. El cupo de Claude no se puede leer en vivo desde la app de escritorio; por eso su freno es la boleta y el tope de 12 agentes Sonnet por sesión en 24 h.

## Pruebas, en el mismo commit que cada pieza

Todas usan rollouts y JSON de barra sintéticos; ninguna gasta cupo.

- Con Codex en 97 % y una tarea de costo 2, la ruta no usa Codex.
- Con Codex en 98 %, `codex_delegar` se niega con un mensaje claro.
- Con `resets_at` vencido y lectura fresca de 0 %, se vuelve a encender. Con lectura de 99 %,
  sigue apagado.
- Con los dos apagados, solo quedan los modelos locales y la tarea se encola.
- Una tarea privada con Claude apagado no va a Codex: falla con un mensaje claro.
- El archivo de estado roto o ausente da "desconocido". Desconocido nunca apaga y avisa una vez.
- El hook `PreToolUse` niega `Agent` solo cuando Claude está apagado.
- E3 (`skills/agentes/tests/test_enrutador.py`, 22 pruebas): Claude apagado, Codex apagado, los dos
  encendidos, desconocido, tarea privada (también con Claude apagado), Astra al 97 % (el costo
  estimado de 1 la saca), Claude al 99 % medido, sin conector E2, filas del registro, `ahorro`, y de
  punta a punta con el `codex_delegar.py` real y un `codex` falso en el PATH.
- E4 (`tests/test_revision_codex.py`, `tests/test_sincronizar_agents.py`): `codex` falso en el
  PATH; repo con `.sin-codex` → Codex nunca se llama; cupo en 99 % o interruptor apagado → se
  salta; `.env` en el diff → se salta; bandera prohibida → error. El sincronizador no toca lo que
  está fuera del bloque, la vista previa no escribe y un bloque editado a mano exige `--forzar`.
- E6: `tests/test_cupos_hooks.py` (20 pruebas, `CUPOS_DIR` temporal, `CUPOS_SIN_AVISOS=1`,
  `CUPOS_SIN_APPSERVER=1`): encendido, apagado, desconocido, interruptor roto, cruce del 98 % que
  escribe `TRASPASO.md` una sola vez y avisa una vez, y `PreToolUse` en menos de 100 ms.

- E7 usa `tests/test_relevo_*.py` y `tests/test_instalar_relevo.py`. Simula cupos, sesiones
  y binarios en directorios temporales. Comprueba el corte, la privacidad, el aislamiento,
  la exclusión entre sesiones y la reinstalación sin duplicar entradas.

## Uso de `codex_delegar` (E2)

La lógica vive en `herramientas/codex_delegar.py`, una función reutilizable que la herramienta del
MCP `local` (`skills/llm-local/scripts/servidor_mcp.py`) solo envuelve y que `agentes.py` (E3)
importa directo:

```python
spec = importlib.util.spec_from_file_location("codex_delegar", RUTA_KIT + "/herramientas/codex_delegar.py")
cd = importlib.util.module_from_spec(spec); spec.loader.exec_module(cd)
res = cd.delegar_codex(tarea, cwd, nivel="terra-medium", privado=False, escribir=False,
                       timeout_s=None, registrar=None, tarea_id=None)  # -> dict, nunca lanza
```

`res["resultado"]`: `ok`, `error`, `timeout`, `negado` (con `motivo`: privado, modo, carpeta,
prohibido, sin_cupos, cupo, sin_codex) o `invalido` (falta tarea, nivel desconocido o carpeta
inexistente; no se registra). `res["exito"]` es `True` solo con `ok`. `escribir=True` da
`workspace-write` sin red; si no, `read-only`. `registrar` recibe la firma de `agentes.registrar`;
sin él, la fila va a `CODEX_DELEGAR_REGISTRO` o `~/Library/Caches/agentes/registro.jsonl`.
`cupos.py` se busca en `CUPOS_PY` o junto al módulo.

La herramienta MCP `codex_delegar` manda una tarea de código a
`codex exec` y devuelve un resumen corto en JSON: `resultado` (ok, error o timeout), `respuesta`
(el último mensaje de Codex, máximo 4.000 caracteres), `archivos` tocados, `tokens` (entrada,
cacheada, salida, razonamiento), `usd_equivalente`, `creditos` y `cupo_codex_pct` antes y después.

| Parámetro | Valor |
|---|---|
| `tarea` | Instrucción completa. Va a Codex por stdin, nunca como argumento. |
| `carpeta` | Carpeta de trabajo (repo). Se niega `/`, `~`, `~/.ssh`, `~/.codex` y rutas sensibles. |
| `nivel` | `terra-medium` (por defecto, `gpt-6.1-terra`), `sol-medium` (`gpt-6.2-sol`), `astra-high` (`gpt-6.3-astra`). |
| `modo` | `read-only` por defecto. `workspace-write` solo si se pide, y sin red. |
| `timeout_s` | 600 por defecto, tope 1.800 (`LOCAL_CODEX_TIMEOUT`). Al vencerse mata el grupo de procesos. |
| `privado` | `true` se niega siempre: los datos privados nunca van a OpenAI. |

Llamada armada (la misma de `medir.py`):
`codex exec -m MODELO -c model_reasoning_effort="ESFUERZO" -s MODO -C CARPETA --skip-git-repo-check --json -o ARCHIVO -`.

Se niega, sin llamar a Codex y dejando la fila en el registro con `resultado: "negado"` y `motivo`:
- `privado`: la tarea es privada.
- `cupo`: `cupos.disponible("codex", cupos.costo_estimado(modelo))` da falso (interruptor
  apagado o en prueba, o uso + costo ≥ 98 %). Astra reserva 1 punto. Cupo desconocido deja pasar.
- `sin_cupos`: no encuentra `herramientas/cupos.py` del kit (o `CUPOS_PY`), o falla al cargarlo.
- `modo`: cualquier modo distinto de `read-only` o `workspace-write`. Nunca usa
  `danger-full-access` ni `--dangerously-bypass-approvals-and-sandbox`.
- `carpeta`: carpeta vedada.
- `prohibido`: la tarea menciona SSH, scp, rsync, `ingenio-vps`, `remoto --produccion`,
  `docker exec`, `kubectl` o `git push`. En `workspace-write` también órdenes destructivas
  (`rm -rf`, `git branch -D`, `git reset --hard`, `git clean -f`, `drop table`). Palabras corrientes
  como «borra», «producción» o «pago» no bloquean: el sandbox no tiene red y las reglas que se
  agregan a cada tarea prohíben esos actos.

Cada llamada queda en `~/Library/Caches/agentes/registro.jsonl` con `evento: "delegar"`,
`tipo: "codex_delegar"`, `proveedor: "codex"`, modelo, tokens, `costo_usd`, `creditos`, segundos y
`resultado`. Usa otro evento distinto de `intento` para no mover las estadísticas del despachador;
`agentes.py ahorro` la cuenta por modelo.

Pruebas: `python3 -m unittest discover -s skills/llm-local/tests` (`test_codex_delegar.py`, con un
`codex` falso en el PATH y las rutas de `cupos` apuntando a un directorio temporal: no gastan cupo).

Prueba de humo real (20-dic-2026, una sola llamada): `terra-medium`, `read-only`, «di en una línea
qué hace `herramientas/cupos.py`». Respondió bien en 6,3 s con 48.334 tokens de entrada (23.825 en
caché) y 186 de salida: 0,027 USD equivalentes, 0,67 créditos. El cupo semanal de Codex quedó en
2 % antes y después: a la resolución de 1 % de los rollouts, una tarea corta de Terra no se nota.
Ojo: casi todo el costo es la entrada fija de Codex (instrucciones y `AGENTS.md`), no la tarea.

## Etapas de implementación (una por sesión)

1. `cupos.py`, la barra de estado, el vigilante y los avisos. Es la etapa E1 (medidor) más el
   interruptor, y se verifica que el costo de `app-server` sea cero.
2. `codex_delegar` en el MCP `local` consultando el interruptor (E2).
3. El enrutador dentro de `agentes.py` (E3, hecho) y `resolver_tarea` (hecho).
4. `codex review` como revisor barato y el `AGENTS.md` compartido (E4).
5. Instalador y doctor: un solo comando que instala y revisa todas las piezas (E5).
6. Los hooks `PreToolUse` y `UserPromptSubmit`, y el traspaso escrito (E6).
7. La sesión automática de Codex y la entrega a mitad del turno (E7).

## Dependencias y riesgos

- No hay dependencias nuevas: Python estándar, `launchd` y `osascript`.
- El formato de los rollouts de Codex no es una interfaz pública y puede cambiar en una
  actualización. `leer_codex()` debe fallar a "desconocido", nunca a 0 %, y el vigilante avisa si
  deja de poder leerlo.
- El cupo de Claude solo se conoce con una sesión abierta. Para decidir es suficiente, porque si no
  hay sesión no hay nada que enrutar.
