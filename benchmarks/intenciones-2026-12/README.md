# Clasificador de intenciones de Nati: cuánto se puede subir un modelo local de 4 B

Banco de pruebas de la Etapa 5 del proyecto «mezcla de modelos» (diciembre de 2026). Pregunta: ¿puede
Nemotron 3.5 Bolt e4b, corriendo en el Mac, clasificar los mensajes de WhatsApp de los clientes de
NATIVO Minimarket con la calidad suficiente para no pagar un modelo en la nube por cada mensaje?

<!-- CONCLUSION -->

## 1. El problema en una línea

Cada mensaje que llega a Nati (la asistente de WhatsApp de NATIVO) se clasifica en una de **21
intenciones**: 20 temas del negocio (pago rechazado, cobro doble, equipo dañado, factura…) y
`fuera_de_alcance` para todo lo demás. La etiqueta decide qué responde el bot, así que un error
manda al cliente por el camino equivocado. El punto de partida (Etapas 3 y 4) era **86,7 %
(104 de 120)** con Nemotron y un prompt de definiciones.

## 2. Por qué no bastaba con los 120 casos de antes

Con 120 casos, un acierto más o menos mueve la exactitud 0,8 puntos y el intervalo de confianza
del 95 % mide ±6 puntos: no se puede distinguir un 87 % de un 92 %. Además los 120 casos se usaron
para ajustar los prompts de las etapas anteriores, así que ya no son una prueba limpia. Se armó un
banco nuevo con estas reglas:

| Regla | Cómo se cumplió |
|---|---|
| Datos de prueba que nadie usó para entrenar ni para escoger | `test` (645 casos) se evalúa **una sola vez**, al final; todas las decisiones se toman en `dev` (343) |
| Otro modelo escribe la prueba | La prueba la escribe **gpt-oss:20b**; el entrenamiento, **qwen3:14b**. Así el clasificador no aprende las muletillas del autor de la prueba |
| Mensajes con ruido real | 6 estilos (claro, mala ortografía, nota de voz transcrita, jerga regional, largo con dos temas, muy corto o solo emojis) × 15 personas (señora mayor, costeño, portero, estudiante…) |
| Negativos difíciles | `fuera_de_alcance` incluye mensajes que *parecen* del negocio pero no lo son (pedir un domicilio a otra tienda, preguntar por la factura de la luz…), siguiendo a Li, Larson y Leach (LREC-COLING 2024, arXiv 2403.05640). Los temas de prueba y de entrenamiento son **listas disjuntas** |
| Etiquetas limpias | Dos jueces ciegos (gpt-oss y qwen3, sin ver la etiqueta pedida) re-etiquetan la prueba; se descarta un caso solo si **los dos** coinciden en otra etiqueta (67 de 1.056). Los 136 donde discrepa uno quedan marcados como «disputados» |
| Sin duplicados ni fuga | Casi duplicados fuera (coseno ≥ 0,95 entre embeddings); se borra de entrenamiento todo lo que se parezca a la prueba (coseno ≥ 0,92). El máximo que quedó fue 0,911 |
| Continuidad | Los 120 casos de las etapas anteriores se reportan aparte como `legado` |

Resultado: **dev 343** (34 fuera de alcance), **test 645** (63 fuera de alcance), **entrenamiento
1.375**, legado 120. Detalle en `datos/preparacion.json`.

## 3. Qué se probó

Cada idea entra como una fila de la tabla de ablación. Todas se escogieron mirando solo `dev`.

1. **Definiciones contrastivas.** En vez de describir cada intención por separado, cada definición
   dice también con qué se confunde y cómo distinguirla («pago rechazado: el banco no aprobó;
   si sí cobró dos veces es cobro doble»). Archivo `definiciones_contrastiva.json`.
2. **Ejemplos en el prompt (kNN few-shot).** Para cada mensaje se buscan los k mensajes de
   entrenamiento más parecidos (embeddings `qwen3-embedding:0.6b`) y se ponen como ejemplos. Se
   probó k = 4, 8 y 16, con y sin balance (máximo 2 ejemplos por etiqueta).
3. **Clasificadores sobre embeddings, sin LLM** (kNN, centroide por etiqueta y regresión logística).
   Son casi gratis (milisegundos) y dan una probabilidad calibrable. La pregunta es si sirven como
   primer filtro de una cascada (arXiv 2410.01627, 2507.01541).
4. **LoRA hecho bien.** La Etapa 4 había memorizado el entrenamiento. Se encontró la causa:
   mlx-lm 0.32 trae por defecto escala 20 (α = 160 con rango 8) y solo las últimas 16 capas. Aquí:
   todas las capas lineales (atención y MLP) de las 42 capas, rango 8, α = 2r, dropout 0,1,
   coseno con calentamiento, barrido de tasa de aprendizaje (5e-5 a 5e-4), parada temprana por
   exactitud en dev y varias semillas. Los datos de entrenamiento no repiten las palabras de las
   etiquetas (arXiv 2410.01953).
5. **LoRA + kNN.** El adaptador ganador con los ejemplos en el prompt.
6. **Confianza y enrutamiento.** La salida está restringida a las 21 etiquetas (decodificación con
   gramática), así que la probabilidad de la etiqueta escogida sale de los logits sin costo extra.
   Si la confianza es baja, el mensaje sube a **Haiku 5.5**. Se mide cuánto sube y con qué exactitud
   queda el conjunto (arXiv 2608.20371).
7. **Motor de producción.** Todo lo anterior corre en MLX (4 bits) por velocidad de experimento.
   Producción usa Ollama (`local_clasificar` del servidor MCP), así que las variantes ganadoras se
   repiten en Ollama para comprobar que el resultado se sostiene.
8. **Velocidad.** Casi todo el tiempo por mensaje se va en leer el prompt fijo (≈1.360 tokens de
   instrucciones y definiciones), no en el mensaje ni en la respuesta. Dos variantes atacan eso:
   (a) **caché KV del system prompt**: el prompt fijo se procesa una vez y su estado se copia en
   cada mensaje, de modo que solo se procesan los tokens del mensaje (mismo adaptador y mismas
   predicciones; se comprueba en dev comparando con y sin caché); (b) **LoRA con prompt corto**:
   se entrena con un prompt que solo lista las 21 etiquetas, sin definiciones, para que el
   adaptador aprenda las fronteras en vez de leerlas (1 época). Ollama, en producción, ya reutiliza
   el prefijo del prompt mientras el modelo esté cargado, así que (a) mide lo que se gana en ese
   régimen.

## 4. Cómo se mide

- **Exactitud** con intervalo de confianza del 95 % por bootstrap (10.000 remuestreos).
- **Recall de `fuera_de_alcance`**: de los mensajes que no son del negocio, cuántos se reconocen
  como tales. Importa porque un mensaje ajeno clasificado como, por ejemplo, «pago rechazado» dispara
  una respuesta equivocada. Meta: ≥ 90 %.
- **Macro-F1**: promedio por etiqueta, para que las intenciones raras pesen igual que las comunes.
- **Prueba de McNemar pareada** contra la base: compara los mismos mensajes, caso por caso. Con
  p < 0,05 la mejora no es suerte del muestreo.
- **Ninguna etiqueta peor que la base**: se lista toda etiqueta cuyo recall baje, y cuánto.
- **Latencia** (segundos por mensaje en el Mac M5 Pro), **memoria pico** y **tokens** de cada
  llamada (todo queda en `resultados/tokens.jsonl`).

<!-- RESULTADOS -->

## Cómo replicarlo

Requisitos: Mac con Apple Silicon, Ollama con `nemotron-3.5-bolt:e4b`, `gpt-oss:20b`, `qwen3:14b` y
`qwen3-embedding:0.6b`; un entorno de Python con `mlx-lm 0.32` y `numpy`; el modelo MLX de Nemotron
en `~/.local/share/modelos-mlx/nemotron-e4b-4bit`; `claude` en la terminal para el escalón de Haiku.

```bash
cd benchmarks/intenciones-2026-12
caffeinate -i ./correr_datos.sh          # datos: generar, juzgar, limpiar (≈2 h)
caffeinate -i ./cola_fase1.sh            # prompts, kNN, embeddings y barrido de LoRA en dev (≈8 h)
python haiku.py --conjunto dev           # Haiku en dev (también test y legado)
python seleccionar.py                    # escoge variantes en dev, sin mirar test
caffeinate -i ./cola_fase2.sh            # semillas, LoRA+kNN, Ollama y la evaluación única en test
python cascada.py --nombre ...           # cascadas con umbrales escogidos en dev
python informe.py                        # tabla, McNemar, intervalos y gráficos
```

Cada script es reanudable: si se corta, se vuelve a correr y salta lo ya hecho.

## Archivos

| Archivo | Qué hace |
|---|---|
| `generar.py`, `adjudicar.py`, `preparar.py`, `correr_datos.sh` | Datos sintéticos, jueces ciegos, limpieza y partición |
| `evaluar.py` | Evalúa una variante de Nemotron (MLX u Ollama) en dev, test o legado |
| `emb_clf.py` | Clasificadores sobre embeddings |
| `lora.py` | Entrenamiento LoRA con parada temprana en dev |
| `haiku.py` | Haiku 5.5 por `claude -p`, con tokens registrados |
| `cascada.py` | Cascadas por umbral de confianza, sin volver a correr modelos |
| `seleccionar.py` | Selección determinista de variantes en dev |
| `latencia_embed.py` | Latencia de un embedding por mensaje |
| `informe.py` | Métricas, McNemar, tabla y gráficos SVG |
| `informe.json`, `resultados/tabla.md`, `graficos/` | Salidas |
