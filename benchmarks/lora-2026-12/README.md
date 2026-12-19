# Piloto LoRA para clasificar (Etapa 4, 19-dic-2026)

**Veredicto: el adaptador no gana y no se integra.** Con 96 ejemplos de entrenamiento acierta 104 de 120, lo mismo que el modelo base sin adaptador (104/120, 86,7 %). El umbral era 114/120 (95 %) sin ningún pliegue peor que el base, y el pliegue 4 empeora de 21 a 18.

## Qué se midió

- **Tarea:** la misma clasificación de la Etapa 3: 120 textos sintéticos, 21 etiquetas (`../torneo-modelos-2026-12/tareas/`, fuera de git).
- **Prompt:** el del servidor MCP (`h_clasificar`), con la instrucción de `intenciones.json`.
- **Salida:** decodificación restringida a `{"etiqueta": "<una de las 21>"}`, equivalente al enum de Ollama.
- **Validación:** cruzada estratificada en 5 pliegues. Cada caso se evalúa una sola vez, con un adaptador que no lo vio al entrenar.
- **Curva de aprendizaje:** 24, 48 y 96 ejemplos de entrenamiento por pliegue, anidados y con las etiquetas alternadas.
- **Base de comparación:** el mismo modelo sin adaptador, con el mismo prompt y el mismo runtime (MLX, 4 bits).
- **Entrenamiento:** LoRA rango 8 en 16 capas, lr 1e-4, 4 épocas, solo sobre la respuesta (`--mask-prompt`). Lote 1 con acumulación de 4 y gradient checkpointing.

## Resultados

| | Aciertos | % | Por pliegue (de 24) | Entrenar (por pliegue) | Clasificar |
|---|---|---|---|---|---|
| Base (sin adaptador) | 104 | 86,7 % | 21 · 20 · 21 · 21 · 21 | — | 0,49 s/texto |
| LoRA, 24 ejemplos | 100 | 83,3 % | 19 · 19 · 22 · 21 · 19 | ~1,7 min | 0,54 s/texto |
| LoRA, 48 ejemplos | 99 | 82,5 % | 17 · 18 · 21 · 21 · 22 | ~3,2 min | 0,51 s/texto |
| LoRA, 96 ejemplos | 104 | 86,7 % | 20 · 20 · 23 · 23 · 18 | ~6,3 min | 0,52 s/texto |

Como referencia, Nemotron en Ollama acertó 88,3 % (106/120) sin memoria y 85,0 % con memoria. La diferencia con el base en MLX (104) son 2 casos, dentro del ruido (±6 puntos con n=120).

Lectura:
- **Más ejemplos no suben el acierto.** La curva baja con 24 y 48 ejemplos y con 96 apenas vuelve al punto de partida.
- **El adaptador memoriza.** La pérdida de entrenamiento termina en ~0,02, pero en los casos que no vio rinde igual que el base.
- **El error es de definición, no de capacidad.** `fuera_de_alcance` concentra la mayoría de los fallos en todas las variantes. El base la confunde con `saludo` (5 de 16 errores), y los adaptadores la mueven a `sugerir_producto`, `horario_punto` o `queja_general`. Se cambian unos errores por otros sin que bajen. Lo que más promete es afinar la definición de `fuera_de_alcance` en `intenciones.json` y medirlo con este mismo script, que no requiere entrenar.
- **Costo:** entrenar los 15 adaptadores tomó ~56 min de GPU. Con adaptador, clasificar es igual de rápido que sin él. La memoria pico fue de ~6 GB.

## Cautelas

- Los 120 casos son sintéticos (60 los escribió Nemotron y 60 Qwen3). Con datos reales el resultado puede cambiar.
- Fue una sola corrida con semilla 0. Una diferencia de ±3 aciertos es ruido.
- La memoria real de ejemplos (`~/.claude/memoria-local/ejemplos.sqlite`) todavía no existe en el Mac. Hoy no hay ejemplos reales verificados para entrenar. El registro de `agentes` (`registro.jsonl`) guarda solo tokens, no textos, así que tampoco sirve como datos de entrenamiento.
- Solo se probó clasificar. Extraer y cuentas ya pasan el 95 % sin adaptador (Etapa 3).

## Problema encontrado y corrección

La primera corrida se quedó sin memoria en la GPU con lote 4 (`kIOGPUCommandBufferCallbackErrorOutOfMemory`). El vocabulario de 262 mil tokens hace enormes los logits de cada secuencia de ~900 tokens. Se resolvió con lote 1, acumulación de 4 (el lote efectivo sigue siendo 4) y gradient checkpointing.

## Descargas e instalación

| Qué | Fuente | Tamaño | Licencia |
|---|---|---|---|
| `nvidia/NVIDIA-Nemotron-3.5-Bolt-E4B-BF16`, revisión `45cdd367821cb229f1484dfa665954f738f710dc` | Hugging Face, cuenta oficial de NVIDIA (sin restricción de acceso) | 16,06 GB (15 GB en disco) | OpenMDW-1.1 |
| Cuantización local a 4 bits (`mlx_lm.convert -q --q-bits 4`, 4,5 bits por peso) | generada en el Mac | 3,9 GB | la misma |
| `mlx-lm` 0.32.2 + `mlx` 0.33.0 en un venv propio (Python 3.12) | PyPI | 394 MB | MIT |

No se descargó nada de terceros (como mlx-community).

La licencia OpenMDW-1.1 se leyó completa:
- Permite usar, modificar y distribuir el modelo sin restricción.
- Si se redistribuye, hay que conservar la licencia y los avisos de origen.
- Termina si se demanda por patentes o derechos de autor sobre el modelo.
- No impone obligaciones sobre lo que el modelo genera.
- Se entrega sin garantía.

El modelo de origen, google/gemma-4-E4B-it, es Apache 2.0, y la ficha permite uso comercial.

El `handler.py` del repositorio nunca se ejecutó: no se usó `trust_remote_code`.

Todo vive fuera de git, en `~/.local/share/`:
- `modelos-mlx/nemotron-e4b-bf16` (15 GB)
- `modelos-mlx/nemotron-e4b-4bit` (3,9 GB)
- `modelos-mlx/lora-piloto` (927 MB, los 15 adaptadores y sus datos)
- `venvs/lora-mlx` (394 MB)

No se borra nada sin visto bueno de Juan.

## Cómo repetirlo

```bash
~/.local/share/venvs/lora-mlx/bin/python benchmarks/lora-2026-12/piloto.py            # completo, ~1 h
~/.local/share/venvs/lora-mlx/bin/python benchmarks/lora-2026-12/piloto.py --solo-base  # solo el base, ~1 min
```

Opciones útiles: `--tamanos`, `--pliegues`, `--epocas`, `--capas`, `--lr` y `--tareas` (otra carpeta de casos).
