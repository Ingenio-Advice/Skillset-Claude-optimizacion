# Mezcla de modelos, Etapa 1: configuración, hooks y medición

Política aprobada el 19-dic-2026, medida sobre 3.395 sesiones (`benchmarks/mezcla-modelos-2026-12/INFORME.md`):
87 % del cupo se va en releer contexto, 63 % de las llamadas de Opus en la conversación principal son
comandos de terminal, Fable se coló en subagentes (9 % del cupo) y la mitad del tiempo de máquina es esperar herramientas.
Todo se instala con `./install.sh`; no hay que activar nada a mano.

## 1. Configuración (`~/.claude/settings.json`, sección `env`)

| Variable | Valor | Para qué |
|---|---|---|
| `CLAUDE_CODE_SUBAGENT_MODEL` | `haiku` | Modelo de respaldo para agentes que no declaran uno. **No** cambia los agentes del kit (`model: claude-haiku-5-5` en su definición) ni obliga a todos (eso sería `CLAUDE_CODE_SUBAGENT_MODEL_FORCE`, que no se usa). El `model` que Claude pasa al lanzar un agente sí le gana: por eso existe el hook de Fable. |
| `CLAUDE_AUTOCOMPACT_PCT_OVERRIDE` | `30` | Compacta cerca de **300.000 tokens** (15 hasta el 23-dic-2026; 30 hasta el 26-dic; 50 hasta el 31-dic). |

**Por qué 30 otra vez (31-dic-2026).** Con 50, las sesiones largas promediaron unos 300.000 tokens por llamada y releer fue cerca del 56 % del gasto semanal en el Mac. Juan pidió compactar más seguido y abrir sesión nueva por etapa (`hooks/consumo.py`).

**Por qué no 15.** Se instaló en 15 el 19-dic-2026 para ahorrar cupo, pero cada chat ya arranca con unos 100.000 tokens (herramientas, skills y conectores), así que quedaban unos 50.000 útiles y al menos una sesión falló por compactar en bucle. Decisión de Juan (23-dic-2026): 30. A cambio, los chats largos releen más contexto por turno.

**Cómo se calcula.** Según https://code.claude.com/docs/en/env-vars.md el valor es el porcentaje (1 a 100) de la *ventana de compactación*. Los modelos con ventana nativa de 1M (Opus 4.7 en adelante, Sonnet 5, Haiku 5.5, Fable) compactan por defecto cerca de 400k, pero con esta variable puesta, fuera de la nube, la ventana pasa a ser 1M (https://code.claude.com/docs/en/model-config.md#default-auto-compact-thresholds). 30 % de 1M = 300k. Los porcentajes son sobre la ventana, no sobre 400k (400k × 30 % serían 120k) ni sobre 200k. Se eligió esta variable y no `CLAUDE_CODE_AUTO_COMPACT_WINDOW=300000` porque la documentación indica que la compactación real ocurre unos 33k tokens *antes* de la ventana (en 1M, "about 967K"): con la ventana fija, compactaría hacia 267k. Margen: el disparo real puede quedar unos pocos miles de tokens por debajo de 300k (con 50 se midió entre 490k y 495k). Para verificar en una sesión: `/autocompact` muestra la ventana vigente. Las sesiones en la nube ignoran esta variable local.

Para cambiarlo: edita el valor en `config/settings.json` y reinstala; o a mano en `~/.claude/settings.json`.

### `opusplan` (ACTIVO por defecto)

Decisión de Juan (19-dic-2026): «Sí, activa opusplan». `model: opusplan` = Opus al planear, Sonnet al ejecutar. El instalador lo escribe si `settings.json` no tiene un modelo fijado; si el usuario ya fijó otro (p. ej. `opus`), se respeta.

**Volver a Opus siempre** (cuando Juan lo pida):

```bash
cd ~/Developer/skills-optimizacion && ./install.sh --sin-opusplan   # fija "model": "opus" y las reinstalaciones lo respetan
./install.sh --opusplan                                              # vuelve a opusplan
```

También a mano: poner `"model": "opus"` en `~/.claude/settings.json`, o `/model opus` solo para la sesión en curso.

Antes de cada instalación se guarda `settings.json.bak-AAAAMMDD-HHMMSS` (y `settings.json.bak`, que se pisa).

## 2. Hooks

Todos son scripts de Python 3 estándar en `hooks/`, salen siempre con código 0 aunque fallen (nunca rompen la sesión) y se prueban con `python3 -m unittest discover -s tests -v`.

| Hook | Evento (matcher) | Qué hace |
|---|---|---|
| `bloquear-fable.py` | PreToolUse (`Agent\|Task`) | Niega lanzar un agente si `tool_input.model` es `fable` o `claude-fable-*`, o si el agente pedido (`subagent_type`) declara `model: fable` en su definición. Devuelve el motivo al modelo en español. Se autoriza creando `~/.claude/permitir-fable` (`touch ~/.claude/permitir-fable`; bórralo para volver a bloquear). |
| `bloquear-esperas.py` | PreToolUse (`Bash`) | Niega esperas por sondeo: `sleep` de más de 5 s, bucles `until`/`while`/`for` que contengan `sleep`, y `watch`. Motivo: «usa run_in_background y espera el aviso». No bloquea `sleep` corto aislado (≤ 5 s), ni texto entre comillas o heredocs (un mensaje de commit con «sleep 30» pasa), ni nada con `run_in_background: true`. Analiza por dentro `bash -c '…'`. |
| `contar-bash.py` | PostToolUse y PostToolUseFailure (todas las herramientas) | Cuenta llamadas `Bash` seguidas del hilo principal por `session_id` (estado en `~/.claude/state/bash-seguidos/<session_id>.json`, se limpia a los 7 días). Cualquier otra herramienta lo reinicia. Al llegar a 6 (y a 12, 18…) devuelve `additionalContext` recordando delegar en un agente que devuelva un resumen corto. Si la entrada trae `agent_id` (subagente), ni cuenta ni reinicia. El umbral se puede cambiar con la variable `KIT_BASH_UMBRAL`. |

`hooks/_comun.py` tiene lo compartido (lectura del JSON, respuestas, interruptor de apagado).

### Cómo apagar un hook

- **Durable (sobrevive a reinstalar):** crea un archivo vacío con el nombre del hook en `~/.claude/apagar-hooks/`:
  ```bash
  mkdir -p ~/.claude/apagar-hooks && touch ~/.claude/apagar-hooks/bloquear-esperas   # o bloquear-fable, contar-bash
  rm ~/.claude/apagar-hooks/bloquear-esperas                                          # para volver a encenderlo
  ```
- **Fable, autorización puntual:** `touch ~/.claude/permitir-fable`.
- **Quitarlo del todo:** borra su entrada en `hooks` de `~/.claude/settings.json` (el próximo `./install.sh` lo vuelve a poner; para que no vuelva, usa el archivo de arriba).
- Un hook que falla no bloquea nada: ante un error, el comando sigue.

Los hooks se ven en `/hooks` dentro de Claude Code y toman efecto en sesiones nuevas.

## 3. Medición semanal: `herramientas/medir_semana.py`

Nace de los scripts de `benchmarks/mezcla-modelos-2026-12/`. Lee las transcripciones locales de los últimos 7 días y escribe `~/Documents/Reportes-disco/medicion-semanal-AAAA-MM-DD.md` con: cupo equivalente por modelo y por proyecto (precios de API, no factura), horas de máquina (modelo + herramientas), rachas de Bash seguidas, uso de Fable y escalamientos de la escalera local (`~/Library/Caches/agentes/registro.jsonl`). Sin dependencias.

```bash
python3 herramientas/medir_semana.py --stdout          # ver el reporte ahora, sin escribir
python3 herramientas/medir_semana.py                   # escribirlo
python3 herramientas/medir_semana.py --dias 30 --hasta 2026-12-31
```

Programación: `install.sh` instala el LaunchAgent `co.ingenio.medir-semana` (`~/Library/LaunchAgents/co.ingenio.medir-semana.plist`), domingos a las 21:00; si el Mac está dormido, corre al despertar. Registro de errores: `/tmp/medir-semana.launchd.log`.

```bash
launchctl print gui/$(id -u)/co.ingenio.medir-semana        # ver que está cargado
launchctl bootout gui/$(id -u)/co.ingenio.medir-semana      # apagarlo
./install.sh --sin-medicion                                  # reinstalar sin él
```

Los precios están en la tabla `PRECIOS` del script (al 19-dic-2026); un modelo nuevo de una familia conocida se cobra al precio de esa familia y el reporte lo avisa.

## Pruebas

```bash
python3 -m unittest discover -s tests -v    # hooks, medición e instalador (en carpeta temporal, no tocan ~/.claude)
```
