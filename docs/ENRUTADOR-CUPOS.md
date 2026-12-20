# Enrutador Claude ↔ Codex con interruptor de cupo (diseño, 20-dic-2026)

Estado: diseño. No hay código todavía. Antes de fijar los umbrales finos falta el costo
por tarea en % de cupo, que sale de la medición real que está corriendo
(`medicion/resultados.jsonl`).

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
4. **Enrutador**: la función `elegir(tipo, privado, costo)` en `cupos.py`. La usan:
   - `agentes.py: resolver()`: la escalera pasa de `nemotron → haiku → sonnet` a
     la escalera medida (ver «Medición real»). Cada peldaño cuyo proveedor esté apagado se salta.
   - `servidor_mcp.py: resolver_tarea()`: si Claude está apagado, `nube()` llama a
     `codex_delegar` en lugar de Haiku. Si los dos están apagados, queda solo Nemotron, como ya
     ocurre cuando Claude no responde.
   - La herramienta nueva `codex_delegar` del MCP `local` (etapa E2) pregunta `disponible("codex")`
     antes de lanzar `codex exec`.
5. **Hooks de Claude**:
   - `PreToolUse` en `Agent|Task`: si Claude está apagado, niega el subagente con el mensaje
     «Claude al 98 %: usa `codex_delegar`». La documentación permite negar, no redirigir; el
     modelo lee el motivo y redirige.
   - `UserPromptSubmit`: inyecta `additionalContext` con el semáforo solo desde el 85 %, para no
     gastar contexto cuando todo está en verde.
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
- E4 (`tests/test_revision_codex.py`, `tests/test_sincronizar_agents.py`): `codex` falso en el
  PATH; repo con `.sin-codex` → Codex nunca se llama; cupo en 99 % o interruptor apagado → se
  salta; `.env` en el diff → se salta; bandera prohibida → error. El sincronizador no toca lo que
  está fuera del bloque, la vista previa no escribe y un bloque editado a mano exige `--forzar`.

## Etapas de implementación (una por sesión)

1. `cupos.py`, la barra de estado, el vigilante y los avisos. Es la etapa E1 (medidor) más el
   interruptor, y se verifica que el costo de `app-server` sea cero.
2. `codex_delegar` en el MCP `local` consultando el interruptor (E2).
3. El enrutador dentro de `agentes.py` y `resolver_tarea`, con el orden que dicte la medición (E3).
4. `codex review` como revisor barato y el `AGENTS.md` compartido (E4).
5. Instalador y doctor: un solo comando que instala y revisa todas las piezas (E5).
6. Los hooks `PreToolUse` y `UserPromptSubmit`, y el relevo a Codex (E6).

## Dependencias y riesgos

- No hay dependencias nuevas: Python estándar, `launchd` y `osascript`.
- El formato de los rollouts de Codex no es una interfaz pública y puede cambiar en una
  actualización. `leer_codex()` debe fallar a "desconocido", nunca a 0 %, y el vigilante avisa si
  deja de poder leerlo.
- El cupo de Claude solo se conoce con una sesión abierta. Para decidir es suficiente, porque si no
  hay sesión no hay nada que enrutar.
