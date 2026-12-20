# Enrutador Claude ↔ Codex con interruptor de cupo (diseño, 20-dic-2026)

Estado: E1 fusionada en #46 (medidor e interruptor). E2 (`herramientas/codex_delegar.py`) en el
PR #47. E3 (escalera medida en `agentes.py`) hecha en `claude/cupos-e3`; ver «Enrutador en
`agentes.py` (E3)». Falta `resolver_tarea` del MCP `local` y la etapa E4 (hooks y relevo E6).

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

## Etapas de implementación (una por sesión)

1. `cupos.py`, la barra de estado, el vigilante y los avisos. Es la etapa E1 (medidor) más el
   interruptor, y se verifica que el costo de `app-server` sea cero.
2. `codex_delegar` en el MCP `local` consultando el interruptor (E2).
3. El enrutador dentro de `agentes.py` (E3, hecho) y `resolver_tarea` (pendiente, pasa a E4).
4. Los hooks `PreToolUse` y `UserPromptSubmit`, y el relevo E6.

## Dependencias y riesgos

- No hay dependencias nuevas: Python estándar, `launchd` y `osascript`.
- El formato de los rollouts de Codex no es una interfaz pública y puede cambiar en una
  actualización. `leer_codex()` debe fallar a "desconocido", nunca a 0 %, y el vigilante avisa si
  deja de poder leerlo.
- El cupo de Claude solo se conoce con una sesión abierta. Para decidir es suficiente, porque si no
  hay sesión no hay nada que enrutar.
