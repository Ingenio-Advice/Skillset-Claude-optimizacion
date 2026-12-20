# Clasificador de intenciones de Nati: cuánto se puede subir un modelo local de 4 B

Banco de pruebas de la Etapa 5 del proyecto «mezcla de modelos» (diciembre de 2026). Pregunta: ¿puede
Nemotron 3.5 Bolt e4b, corriendo en el Mac, clasificar los mensajes de WhatsApp de los clientes de
NATIVO Minimarket con la calidad suficiente para no pagar un modelo en la nube por cada mensaje?

## Conclusión

**Sí, con un LoRA bien entrenado y un 6 % de mensajes enviados a Haiku.** Sobre 645 mensajes de prueba
que no se usaron para escoger nada:

| | Antes (prompt original) | Ahora: LoRA + caché + Haiku al 5,7 % | Meta |
|---|---|---|---|
| Exactitud | 90,2 % [87,9–92,6] | **96,0 % [94,4–97,5]** | ≥ 95 % ✔ (estimación puntual; el límite inferior del intervalo, 94,4 %, no la alcanza) |
| Recall de `fuera_de_alcance` | 74,6 % | **95,2 %** | ≥ 90 % ✔ |
| Segundos por mensaje | 0,43 | **0,34** en promedio (0,08 local; 4,4 los que suben a Haiku) | ≤ 1 s ✔ |
| Ninguna etiqueta peor que la base | — | 4 etiquetas bajan 1 o 2 casos de ~30 | ✘ (diferencias no significativas, ver §5.4) |

- La mejora es real: McNemar pareado contra la base, p < 0,001 (+5,7 puntos).
- **El LoRA solo, sin Haiku, ya da 94,7 % [93,0–96,4]** a 0,08 s por mensaje, con recall de fuera de
  alcance de 93,7 %. Es el adaptador que se escogió en dev (semilla 0). Las otras dos semillas dan
  96,1 % y 95,3 %: el promedio de las tres es **95,4 %**. Se reporta la semilla escogida en dev, no
  la mejor en test.
- **Lo que cambió el resultado fue entrenar bien el LoRA**, no los prompts: escala 2 en vez de 20,
  todas las capas, tasa de aprendizaje 5e-5 y parada temprana. Los prompts con ejemplos llegan a
  93,3 % y son más lentos.
- **La caché del system prompt hace el LoRA 7 veces más rápido** (0,57 → 0,08 s) con las mismas
  predicciones.
- **Haiku solo no es mejor**: 93,2 %, 4,4 s por mensaje, y confunde más los saludos. Sirve como
  segunda opinión para el 6 % de mensajes dudosos, no como clasificador principal.
- **En producción (Ollama, sin LoRA) hoy se puede ganar 2 puntos** con el mejor prompt y el umbral de
  confianza: 94,1 % con 5,6 % de escalamiento (`LOCAL_CLASIFICAR_UMBRAL=0.96`, ver §5.3).
- **El LoRA ya corre en Ollama** como `nemotron-intenciones:int8` y en dev da lo mismo que en MLX
  (95,6 % frente a 95,9 %, 98 % de etiquetas iguales), a 0,34 s por mensaje. Se activa en
  `local_clasificar` con `LOCAL_CLASIFICAR_MODELO`, apagado por defecto (§5.6).
- Todo es sobre **datos sintéticos**. Antes de dar la cifra por buena hace falta medir con mensajes
  reales de clientes.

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

## 5. Resultados

### 5.1 Tabla de ablación (test, 645 mensajes)

Filas principales. La tabla completa, con las 29 variantes y la memoria pico, está en
`resultados/tabla.md`, y los números exactos en `informe.json`. «Δ» está en puntos porcentuales
contra la base, con el p de McNemar.

| Variante | Exactitud [IC 95 %] | Recall fuera de alcance | Macro-F1 | Δ vs base (p) | Sube a Haiku | s/mensaje | Legado (120) |
|---|---|---|---|---|---|---|---|
| **LoRA + caché + Haiku por umbral** | **96,0 % [94,4–97,5]** | **95,2 %** | 0,958 | +5,7 (< 0,001) | 5,7 % | 0,34 | 88,3 % |
| Embeddings → LoRA → Haiku | 96,0 % [94,4–97,4] | 93,7 % | 0,958 | +5,7 (< 0,001) | 4,8 % | 0,27 | 88,3 % |
| LoRA semilla 1 | 96,1 % [94,6–97,5] | 90,5 % | 0,962 | +5,9 (< 0,001) | — | 0,56 | 90,0 % |
| LoRA semilla 2 | 95,3 % [93,6–96,9] | 90,5 % | 0,954 | +5,1 (< 0,001) | — | 0,56 | 89,2 % |
| **LoRA semilla 0 (escogido en dev) + caché** | **94,7 % [93,0–96,4]** | 93,7 % | 0,946 | +4,5 (< 0,001) | — | **0,08** | 90,0 % |
| LoRA + kNN en el prompt | 94,7 % [93,0–96,3] | 85,7 % | 0,950 | +4,5 (< 0,001) | — | 0,91 | 85,8 % |
| Ollama, mejor prompt + Haiku por umbral | 94,1 % [92,2–95,8] | 87,3 % | 0,942 | +3,9 (0,004) | 5,6 % | 0,72 | 88,3 % |
| Mejor prompt (definiciones contrastivas + 8 ejemplos kNN) | 93,3 % [91,3–95,2] | 84,1 % | 0,934 | +3,1 (0,013) | — | 0,99 | 84,2 % |
| Haiku 5.5 solo, definiciones contrastivas | 93,2 % [91,2–95,0] | 95,2 % | 0,930 | +2,9 (0,045) | 100 % | 4,40 | 90,8 % |
| LoRA con prompt corto (1 época) | 92,9 % [90,8–94,9] | 87,3 % | 0,928 | +2,6 (0,043) | — | 0,17 | 84,2 % |
| Ollama, mejor prompt | 92,1 % [89,9–94,1] | 84,1 % | 0,922 | +1,9 (0,182) | — | 0,44 | 86,7 % |
| Ollama, prompt original + Haiku al 4 % | 90,7 % [88,4–92,9] | 68,2 % | 0,906 | +0,5 (0,788) | 4,2 % | 0,45 | 90,8 % |
| **Base: Nemotron, prompt original** | 90,2 % [87,9–92,6] | 74,6 % | 0,899 | — | — | 0,43 | 86,7 % |
| Ollama, prompt original | 90,1 % [87,8–92,4] | 61,9 % | 0,901 | −0,2 (1,000) | — | 0,25 | 88,3 % |
| Embeddings + regresión logística (sin LLM) | 85,6 % [83,0–88,2] | 60,3 % | 0,859 | −4,7 (0,004) | — | 0,02 | 77,5 % |
| Embeddings + kNN (sin LLM) | 78,3 % [75,0–81,4] | 12,7 % | 0,786 | −11,9 (< 0,001) | — | 0,02 | 73,3 % |

![Exactitud en test con intervalo de confianza](graficos/exactitud_test.svg)

Cómo leerla:

- **El LoRA es lo que mueve la aguja.** Tres semillas dan 94,7 %, 96,1 % y 95,3 %. Todas superan a la
  base con p < 0,001 y a cualquier prompt. La dispersión entre semillas (1,4 puntos) es parecida al
  ancho de medio intervalo, así que no tiene sentido escoger semilla mirando test.
- **Los ejemplos en el prompt ayudan a Nemotron sin LoRA (+3 puntos) pero no al LoRA**: LoRA + kNN
  queda igual (94,7 %), baja el recall de fuera de alcance a 85,7 % y tarda 11 veces más.
- **Los clasificadores sobre embeddings no bastan solos** (85,6 % el mejor, 60 % en fuera de alcance),
  pero como primer filtro de una cascada deciden un tercio de los mensajes casi gratis.
- La columna **legado** (los 120 casos de etapas anteriores, escritos a mano y usados para ajustar
  prompts) se mueve poco: de 86,7 % a 88–90 %. Son pocos casos (±6 puntos de intervalo); no contradicen el
  resultado en test.

### 5.2 LoRA: la tasa de aprendizaje decide

![Exactitud en dev durante el entrenamiento](graficos/lora_curvas.svg)

| Tasa de aprendizaje | Mejor exactitud en dev |
|---|---|
| **5e-5** | **95,9 %** (semillas 1 y 2: 95,0 % y 95,6 %) |
| 1e-4 | 95,0 % |
| 2e-4 | 93,0 % |
| 5e-4 | 5,8 % (diverge) |

Con tasas altas el modelo se desestabiliza. Con 5e-5 el mejor punto en dev llega pronto (entre 1/6 y
2/3 de época según la semilla) y después no mejora, de ahí la parada temprana. Cada entrenamiento
(2 épocas, con evaluación en dev cada 1/3 de época) tarda ≈ 1,5 h en el Mac y usa ≈ 12 GB de memoria.

### 5.3 Cascadas: cuánto mandar a Haiku

La probabilidad de la etiqueta escogida sale de los logits. Si queda por debajo de un umbral, el
mensaje sube a Haiku. **Los umbrales se escogieron en dev** (el que maximiza exactitud con a lo sumo
5 % de escalamiento en dev) y se aplicaron una sola vez en test.

![Exactitud contra fracción de mensajes que se quedan en el Mac](graficos/cobertura_precision.svg)

| Cascada | Umbral (dev) | Decide el Mac | Sube a Haiku | Exactitud test |
|---|---|---|---|---|
| LoRA → Haiku | 0,951 | 94,3 % | 5,7 % | 96,0 % |
| Embeddings → LoRA → Haiku | 0,997 / 0,951 | 33 % embeddings + 62 % LoRA | 4,8 % | 96,0 % |
| Ollama mejor prompt → Haiku | 0,964 | 94,4 % | 5,6 % | 94,1 % |
| Ollama prompt original → Haiku | 0,969 | 95,8 % | 4,2 % | 90,7 % |

- El umbral funciona porque **los errores del LoRA se concentran en los casos de baja confianza**:
  mandar el 6 % menos seguro a Haiku sube 1,3 puntos y el recall de fuera de alcance de 93,7 % a 95,2 %.
- Con el prompt original de Ollama la confianza está mal calibrada: casi todo sale con probabilidad
  ≈ 1, y hay que mandar el 19 % a Haiku para llegar a 94,9 %.
- **Recomendación para el MCP de hoy** (Ollama, sin LoRA): usar el mejor prompt con
  `LOCAL_CLASIFICAR_UMBRAL=0.96`. El umbral ya está implementado en
  `skills/llm-local/scripts/servidor_mcp.py` (`umbral_clasificar`), apagado por defecto: sin la
  variable de entorno nada cambia. Con ella, lo que quede por debajo sube a Haiku; en modo privado se
  devuelve como fallo, sin salir del Mac.

### 5.4 La meta de «ninguna etiqueta peor» no se cumple, y por qué no preocupa

Ninguna variante la cumple. En la mejor cascada bajan cuatro etiquetas: `saludo` −9,5 puntos (2 de
21 mensajes), `pago_rechazado` −3,3, `consulta_precio` −3,2 y `proveedor_ofrecer_productos` −3,2 (un
caso de ~30 cada una). Con 30 casos por etiqueta, un caso es 3,3 puntos y el intervalo de una
proporción mide ±10 puntos, así que ninguna de esas bajas es distinguible del ruido. Haiku solo tiene
bajas mayores (`saludo` −19, `proveedor_ofrecer_productos` −16). Para afirmar algo por etiqueta haría
falta un banco de ≈ 300 casos por etiqueta.

### 5.5 Velocidad

| Variante | s/mensaje | Por qué |
|---|---|---|
| LoRA sin caché | 0,57 | procesa ≈ 860 tokens de instrucciones en cada mensaje |
| **LoRA + caché del system prompt** | **0,08** | las instrucciones se procesan una vez; mismas predicciones en dev |
| LoRA con prompt corto | 0,17 | 222 tokens, pero pierde 1,8 puntos: descartado |
| Cascada LoRA → Haiku | 0,34 | 94 % a 0,08 s + 6 % a ≈ 4,4 s |
| Embeddings → LoRA → Haiku | 0,27 | un tercio se resuelve en 0,02 s |
| Haiku solo | 4,40 | red + API |

Medido de a un mensaje en el Mac M5 Pro, con el modelo ya cargado. La memoria pico de MLX es
5–6 GB; la de Ollama aparece como 17–19 GB porque se mide el proceso completo, con todos los
modelos que tenía cargados.

### 5.6 Ollama: el LoRA en producción

El adaptador se fusionó en el modelo base con `mlx_lm fuse --dequantize` (bf16, 14 GB fuera del repo)
y se importó a Ollama con `ollama create --quantize`, sin llama.cpp ni descargas. Ollama 0.40 solo
cuantiza a int4, int8, nvfp4, mxfp4 o mxfp8 (no a los GGUF `q4_K_M`). Se probaron nvfp4 (el formato
del Nemotron base) e int8. Dev, 343 mensajes, mismo prompt y mismas definiciones que en MLX:

| | LoRA en MLX (4 bits + caché) | Ollama nvfp4 | Ollama int8 |
|---|---|---|---|
| Exactitud | 95,9 % (329) | 95,3 % (327) | **95,6 % (328)** |
| Recall fuera de alcance (34) | 94,1 % (32) | 82,4 % (28) | **91,2 % (31)** |
| Macro F1 | 0,962 | 0,959 | 0,960 |
| Confianza media (aciertos / errores) | 0,995 / 0,894 | 0,990 / 0,883 | 0,993 / 0,911 |
| ECE | 0,032 | 0,036 | 0,033 |
| Misma etiqueta que MLX | — | 96,5 % | **98,3 %** |
| McNemar contra MLX | — | p = 0,77 | p = 1,00 |
| s/mensaje (mediana) | 0,08 | 0,26 | 0,34 |
| Tamaño en Ollama | — | 8,9 GB | 10 GB |

- **int8 es el recomendado.** nvfp4 suma una segunda cuantización (4 bits afín → bf16 → nvfp4) y
  pierde la frontera de «fuera de alcance»: 4 de los 34 casos pasan a precios, medios de pago o
  cobros. int8 la conserva salvo un caso y casi no cambia la confianza (|Δ| medio 0,01), así que el
  umbral escogido en MLX sirve.
- **Es más lento que MLX** (0,34 s frente a 0,08 s) porque Ollama no reusa el prefijo del system
  prompt como la caché KV de MLX. Sigue muy por debajo de 1 s y es más rápido que la cascada actual
  de producción (0,72 s).
- Las diferencias de exactitud son de 1 a 2 mensajes: ninguna es significativa. Test no se corrió con
  Ollama (el encargo pedía dev); la cifra de test sigue siendo la de MLX.

**Cómo recrearlo** (desde `benchmarks/intenciones-2026-12`, con el venv de `mlx-lm`):

```bash
mlx_lm fuse --model ~/.local/share/modelos-mlx/nemotron-e4b-4bit \
  --adapter-path adaptadores/lr5e-5_s0/mejor --dequantize \
  --save-path ~/.local/share/modelos-mlx-fusionados/nemotron-intenciones-bf16
# El modelo MLX es solo texto: sin esto Ollama busca la torre de audio y falla al cargar.
python -c "import json,pathlib; d=pathlib.Path.home()/'.local/share/modelos-mlx-fusionados/nemotron-intenciones-bf16'; c=d/'config.json'; (d/'config.original.json').write_text(c.read_text()); j=json.loads(c.read_text()); j['audio_config']=None; c.write_text(json.dumps(j, indent=2))"
ollama create nemotron-intenciones:int8 --quantize int8 -f ollama/Modelfile
python evaluar.py --motor ollama --modelo-ollama nemotron-intenciones:int8 --conjunto dev --nombre ollama_lora_int8
```

El `Modelfile` copia `RENDERER`, `PARSER` y los parámetros del
`nemotron-3.5-bolt:e4b`, que no se toca.

**Uso en el MCP.** `local_clasificar` usa el Nemotron base salvo que se defina
`LOCAL_CLASIFICAR_MODELO=nemotron-intenciones:int8` en el entorno del servidor `local`. El LoRA está
afinado para las 21 etiquetas de Nati: con otras listas hay que medirlo antes de dejarlo puesto. El
umbral (`LOCAL_CLASIFICAR_UMBRAL`) sigue apagado hasta medir con mensajes reales.

### 5.7 Limitaciones

1. **Datos sintéticos.** Los escribieron gpt-oss y qwen3 imitando 15 personas y 6 estilos. Mensajes
   reales pueden ser más raros, más largos o mezclar temas de otra forma.
2. **Solo 63 mensajes fuera de alcance en test.** El recall de 95,2 % tiene un intervalo de ±5 puntos.
3. **El LoRA en Ollama solo se midió en dev.** En int8 iguala a MLX (§5.6), pero test no se repitió
   con Ollama y el MCP sigue con el Nemotron base hasta que se active `LOCAL_CLASIFICAR_MODELO`.
4. **El adaptador es para estas 21 etiquetas.** Si Nati agrega o cambia intenciones, hay que
   reentrenar (≈ 1,5 h con evaluación en dev; menos si se para en el punto ya conocido).
5. **Haiku cuesta y saca datos del Mac.** El 6 % que sube son mensajes de clientes que van a la API.
   Con `privado: true` no suben y se devuelven como no resueltos.
6. **La semilla 1 se volvió a entrenar** tras un reinicio del Mac a mitad de la cola. El
   adaptador que se reporta es el de esa segunda corrida.
7. `resultados/dev/mejor_prompt.json` es una copia de `knn8.json`: el prompt ganador en dev fue
   definiciones contrastivas + 8 ejemplos kNN (94,5 % en dev).
8. Haiku se usó con presupuesto: 1.108 llamadas de un tope de 2.000, todas con tokens registrados.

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

Para el modelo de Ollama con el LoRA, ver la sección «Ollama».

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
| `ollama/Modelfile` | Crea `nemotron-intenciones` en Ollama a partir del LoRA fusionado (ver «Ollama») |
| `informe.json`, `resultados/tabla.md`, `graficos/` | Salidas |
