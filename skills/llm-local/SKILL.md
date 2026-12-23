---
name: llm-local
description: LLM propio en el Mac de Juan (Ollama + Nemotron 3.5 Bolt e4b sobre la GPU del M5 Pro) para clasificar, extraer, resumir, traducir o anonimizar texto sin gastar tokens de API y sin que los datos salgan de la máquina. Usar cuando el usuario pida "usa el LLM local", "el Nemotron", "sin gastar tokens", "que no salga del Mac", con datos confidenciales (nóminas, cédulas, expedientes de clientes), para pre-filtrar un lote grande de documentos que están en el Mac, o para probar una función de IA mientras se programa. No sirve para servicios de producción de los VPS ni para tareas donde la calidad importa más que el costo.
---

# LLM local (Mac M5 Pro)

Sirve igual para Claude Code y para Codex: todo se hace con los scripts de `scripts/` (junto a este archivo; en el Mac, `~/Developer/skills-optimizacion/skills/llm-local/scripts/`).

## Qué hay (instalado el 6-dic-2026)

- **Ollama**: el servidor lo levanta la **app Ollama** (`/Applications/Ollama.app`, cask `ollama-app`, desde el 6-dic-2026), que además trae ventana de chat con búsqueda web para que Juan lo use sin gastar Claude. El comando `ollama` viene de la fórmula de Homebrew; su servicio `brew services` quedó **apagado** a propósito: no lo arranque, chocaría con la app en el mismo puerto. Escucha **solo** en `http://127.0.0.1:11434`; nadie de afuera entra. API propia en `/api/chat` y compatible con OpenAI en `/v1`.
- **Modelo:** `nemotron-3.5-bolt:e4b` (7,2 GB), 100 % en la GPU con el motor MLX de Apple.
- **Medido:** carga en 4 s, escribe ~40–55 tokens/s y lee ~2.000 tokens/s. Contexto por defecto: 4.096 tokens.
- **Memoria:** cargado ocupa ~7 GB de los 24 GB del Mac y se suelta solo a los 5 minutos sin uso. No lo deje fijo en memoria.

## Herramientas MCP `local_*` (primera opción desde una sesión de Claude Code)

Un servidor MCP propio (`scripts/servidor_mcp.py`, Python estándar, sin dependencias) expone los modelos de Ollama como herramientas en toda sesión local. Si ves `mcp__local__local_*` entre tus herramientas, úsalas **antes** de `llm.sh` o de lanzar un agente de Claude:

| Herramienta | Modelo | Para qué |
|---|---|---|
| `local_resumir(rutas o texto, pregunta)` | Nemotron | Resumir o responder sobre archivos o texto largo; verifica que cada cifra y ruta del resumen exista en la fuente. |
| `local_clasificar(textos, etiquetas)` | Nemotron | Clasificar lotes en una lista cerrada de etiquetas (salida con `format`). |
| `local_extraer(texto, esquema)` | Nemotron | Sacar campos a JSON; cada valor debe aparecer en el texto fuente. |
| `local_cuentas(enunciado)` | Qwen3 14B | Cuentas con cifras (APU, AIU, cánones, porcentajes): razona libre y cierra con `RESPUESTA: <número>`; lee bien el punto de miles colombiano. ~1 min por cuenta. |
| `local_segunda_opinion(pregunta, respuesta_a, respuesta_b)` | gpt-oss 20B | Desempate entre dos respuestas; devuelve `VEREDICTO: A\|B\|AMBAS\|NINGUNA`. |

- **`privado: true`** (en todas): el texto nunca sale del Mac. Si el modelo local falla, devuelve el fallo; no escala a Claude ni a Codex. `local_cuentas` y `local_segunda_opinion` son siempre locales.
- **Sin `privado`**, si Nemotron falla la verificación, la tarea sube a Haiku (`claude -p`), igual que en la escalera de `agentes`. Si Claude está sin cupo (`cupos.py`), sube a Codex terra-medium en solo lectura; si los dos están sin cupo, queda solo el modelo local.
- **Despachador que aprende:** por tipo de tarea mira las últimas 20 corridas de Nemotron en el registro (`~/Library/Caches/agentes/registro.jsonl`); si acertó menos del 50 %, arranca en Haiku y cada 10 tareas vuelve a probar Nemotron (y si acierta 3 seguidas, regresa). Con menos de 20 muestras siempre arranca en Nemotron.
- **Un modelo en memoria a la vez:** al cambiar de modelo descarga el anterior (`keep_alive` 60 s; `LOCAL_KEEP_ALIVE` lo cambia). Sin `caffeinate` para llamadas sueltas.
- **Ollama apagado:** devuelve un error claro («abre la app Ollama»); no cuenta como fallo del modelo en el despachador.
- **Rutas sensibles:** `local_resumir` se niega a leer `.ssh`, `.gnupg`, `.aws`, llaves, `.env*` y credenciales.
- Cada intento queda en el registro con `tipo`, `nivel`, `exito`, `privado`, segundos y tokens (`prompt_eval_count`, `eval_count`); `agentes.py ahorro` los suma.
- **Memoria de ejemplos** (`scripts/memoria.py`, Etapa 3): cada resultado que pasa la verificación (de Nemotron, Qwen3, Haiku o Codex) se guarda en `~/.claude/memoria-local/ejemplos.sqlite` (fuera de git, permisos 600); ante una tarea nueva del mismo tipo, los 3 ejemplos más parecidos (embeddings `qwen3-embedding:0.6b` en Ollama, coseno en Python) entran al prompt del modelo local. Lo fallido nunca se guarda. Un ejemplo privado solo entra en tareas privadas; el prompt que sube a Haiku o a Codex no lleva ejemplos. Sin el modelo de embeddings o con Ollama apagado, funciona igual que antes. Apagada por defecto en `clasificar` (su verificación deja pasar etiquetas equivocadas y con memoria acertó menos: 85,0 % contra 88,3 %); `LOCAL_MEMORIA_SIN` lista los tipos sin memoria (`""` la prende en todos). Variables: `LOCAL_MEMORIA=on|guardar|off`, `LOCAL_MEMORIA_SIN` (clasificar), `LOCAL_MEMORIA_K` (3), `LOCAL_MEMORIA_MIN` (0,5), `LOCAL_MODELO_EMBED`, `LOCAL_MEMORIA_DB`. Estado: `python3 scripts/memoria.py`. Medición: `benchmarks/memoria-ejemplos-2026-12/`.
- Registro del servidor (una vez por Mac): `claude mcp add --transport stdio --scope user local -- python3 ~/Developer/skills-optimizacion/skills/llm-local/scripts/servidor_mcp.py`.
- Pruebas: `python3 -m unittest discover -s skills/llm-local/tests` (sin Ollama) y `python3 skills/llm-local/tests/humo_ollama.py` (con Ollama, ~6 min).

## Chat con búsqueda web (para Juan, sin gastar Claude)

- **Ventana:** Open WebUI en `http://127.0.0.1:3000` (servicio `~/Library/LaunchAgents/com.ingenio.open-webui.plist`, instalado con `uv tool`, datos en `~/.open-webui`, sin cuenta). Juan pregunta ahí directamente; para buscar en la web activa el botón de búsqueda del chat.
- **Buscador:** SearXNG propio en **ingenio-backtest** (contenedor `searxng`, solo `127.0.0.1:8888`, config en `~/searxng/settings.yml`). El Mac llega por el túnel `~/Library/LaunchAgents/com.ingenio.tunel-searxng.plist` (`ssh -L 8888`). No borre ese contenedor ni lo abra a internet.
- **Búsqueda forzada:** `function_calling: legacy` en los parámetros por defecto de Open WebUI. En modo nativo Nemotron no llama la herramienta de búsqueda y contesta que no tiene datos.
- La búsqueda web de la app Ollama es de pago (error 402); no se usa.
- Desde un script, el mismo buscador: `curl "http://127.0.0.1:8888/search?q=<consulta>&format=json"`.

## Cuándo sí y cuándo no

Desde el 13-dic-2026 es el primer escalón de la escalera Nemotron → Haiku → Sonnet → Opus (regla global y skill `agentes`): lo que ahorra en cupo de Claude es grande (un lote como el de Erwin del 12–13 dic habría costado varios cupos semanales). Úselo siempre que la tarea quepa, y en especial cuando:
- **Datos que no deben salir del Mac:** nóminas y datos personales (TUNOM), expedientes y documentos de clientes. Ej.: quitar nombres, cédulas y direcciones *antes* de mandar el texto a una API.
- **Pre-filtro de un lote grande** de documentos que ya están en el Mac (corpus de Elector, jurisprudencia, pliegos): el modelo local descarta o etiqueta, y solo lo dudoso pasa a Haiku.
- **Desarrollo y pruebas** de funciones de IA sin gastar tokens.

No lo use:
- **En servicios de producción** (bot de Telegram del ERP, cron de Elector, agentcore, nada del VPS): el Mac se duerme, viaja y anda con batería. Producción sigue con Haiku 5.5 por API.
- **Sin verificación cuando importa la calidad:** razonamiento, redacción para un cliente o análisis jurídico pasan por el verificador del skill `agentes`, que escala a Haiku o Sonnet lo que Nemotron no resuelve.

Antes de confiar en él para un proceso nuevo, mida la calidad contra una muestra (20–50 casos revisados a mano o comparados con Haiku) y diga al usuario el porcentaje de acierto.

## Cómo llamarlo

Primero, `bash scripts/estado.sh` (versión, modelos, memoria). Luego:

```bash
bash scripts/llm.sh "Clasifica en laboral, tributario, penal o civil y responde solo la categoría: ..."
cat contrato.txt | bash scripts/llm.sh -s "Extrae partes, objeto, valor y plazo" -j -c 16384
```

`-s` instrucción de sistema · `-j` respuesta en JSON · `-c` contexto en tokens · `-m` otro modelo. El texto viaja por entrada estándar o variable de entorno, nunca por la URL.

Desde código, sin dependencias nuevas: `POST http://127.0.0.1:11434/api/chat` con `{"model": "nemotron-3.5-bolt:e4b", "messages": [...], "stream": false, "think": false}`; la respuesta está en `message.content`. Para JSON, `"format": "json"`. Un cliente que ya habla el formato de OpenAI puede usar `http://127.0.0.1:11434/v1` con el mismo nombre de modelo.

Reglas:
- Mande siempre `"think": false`; si no, el modelo gasta cientos de tokens "pensando".
- Máximo 2 llamadas a la vez (`OLLAMA_NUM_PARALLEL=2`); para orquestar varias tareas use el skill `agentes`, que respeta ese tope con candados.
- Lotes de más de unos minutos: con el Mac enchufado, en segundo plano, escribiendo resultados a archivo a medida que avanza.
- Los contenedores de Docker (Colima) no lo alcanzan tal como está, porque escucha solo en 127.0.0.1. Abrirlo a la red es un cambio de seguridad: pida visto bueno.

## Lo que decide el usuario

- **Instalar o descargar modelos:** si `estado.sh` dice que falta Ollama o el modelo, explique y espere el sí (`brew install --cask ollama-app`, `ollama pull nemotron-3.5-bolt:e4b`). Otro modelo ocupa disco y memoria: dígale el tamaño antes.
- **Cambiar la configuración del servicio** (dejar el modelo fijo, abrirlo a la red, más contexto por defecto).
- **Apagarlo:** cerrar la app Ollama desde la barra de menú.
- **Alquilar una GPU de afuera:** es una compra. La RTX 4090 de Hostinger (destruida el 5-dic-2026) enseñó: cobra por hora aunque esté ociosa (pasó días con la tarjeta quieta y solo los núcleos ocupados), muere sin aviso si se acaban los créditos, comparte la huella SSH entre instancias (regenerarla) y su primera inicialización de CUDA tardó ~90 s, más que la espera de Ollama. `~/.ssh/config` solo se toca con orden expresa, respaldo y prueba de los VPS.
