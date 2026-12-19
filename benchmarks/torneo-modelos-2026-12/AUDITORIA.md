# Auditoría del torneo (18-dic-2026)

Veredicto: el torneo NO sirve para escoger modelos tal como se reportó. Las claves de respuesta están bien
(las 30 cuentas se recalcularon desde el enunciado: 0 diferencias), pero el montaje sesgó los resultados.

## Fallas del montaje
1. Cuentas con JSON forzado desde el primer token (`format`). Phi-4 (0 caracteres de razonamiento, 11 tokens, 0,8 s)
   y Mistral (16 tokens) contestaron sin razonar. Sus 4/30 y 5/30 no miden su capacidad.
2. Temperatura 0 para todos. Los fabricantes de modelos de razonamiento recomiendan ~0,6; a 0 entran en bucle.
   Phi-4 repitió «We need to produce answer…» hasta 12.000 caracteres en la redacción; Gemma dejó 15 de 30 cuentas
   sin respuesta tras 8.000 tokens de razonamiento (probable bucle; no se guardó el texto para confirmarlo).
3. DeepSeek corrió de 01:40 a 07:40 a la par con el trabajo nocturno de Nati (swap de 40 GB): 12 cuentas y 7
   extracciones murieron por tiempo (900 s). Su puntaje y su velocidad no valen.
4. Formato colombiano mezclado con aritmética. Los 8 errores de gpt-oss y el único de Qwen3 son leer o escribir el
   punto de miles como decimal ($22.106 → 22,106). Su aritmética fue correcta. Es una debilidad real con nuestros
   datos, pero va en una columna aparte.
5. Clasificación de Nati: 13 de 120 etiquetas «correctas» están mal (p. ej. «Galletas de avena» = fuera_de_alcance;
   «Nati ayuda» = falla_autopago). Sin ellas, los 7 quedan entre 99 y 104 de 107: empate. Además, la mitad de los
   mensajes los escribió Nemotron y la otra mitad Qwen3: juegan de local.
6. Redacción a ciegas inservible: los textos de Phi-4 traen su razonamiento en inglés y delatan al modelo.
7. Muestras pequeñas: 5 problemas por tipo de cuenta. Diferencias de 1 o 2 aciertos son ruido.

## Qué sí se sostiene
- Qwen3 14B: 29/30 en cuentas (el error es de formato colombiano).
- Nemotron: 25/30, y es de verdad el más rápido (≈600 tokens en 2,7 s, medido con reloj).
- gpt-oss 20B: aritmética 30/30 salvo el punto de miles (8 casos); rápido (4,6 s por cuenta).
- Extracción de APU: ~99 % para todos los que no se cayeron por tiempo.

## Lo que se retira
«Phi-4 no sirve», «Mistral no razona», «DeepSeek es lentísimo» y la recomendación de borrar 4 modelos.

## Repetición v2 de los 4 dudosos (18-19 dic 2026, Mac en corriente, sin otra carga)
Protocolo corregido: muestreo propio de cada modelo, razonamiento libre y respuesta en la última línea, 12.000 tokens, 16k de contexto.

| Modelo | Cuentas bien | Formato | Sin respuesta | Mal | s/cuenta | Extracción |
|---|---|---|---|---|---|---|
| Qwen3 14B (v1) | 29 | 0 | 0 | 1 | 62 | 99,5 % |
| Nemotron e4b (v1) | 25 | 1 | 0 | 4 | 2,7 | 98,0 % |
| gpt-oss 20B (v1) | 22 | 4 | 0 | 4 | 4,6 | 99,5 % |
| Phi-4 reasoning 14B | 23 | 3 | 0 | 4 | 71 | 96,4 % (v1) |
| Mistral Small 3.2 24B | 23 | 0 | 0 | 7 | 28 | 100 % (v1) |
| Gemma 4 12B | 23 | 0 | 7 | 0 | 128 | 99,5 % (v1) |
| DeepSeek R1 8B | 14 | 3 | 10 | 3 | 179 | 70,4 % (3 de 12 sin JSON) |

- Phi-4 y Mistral subieron de 4-5 a 23: la v1 los castigó por el protocolo.
- Gemma no se equivoca cuando termina, pero 7 de 30 se quedan sin respuesta aun con 12k tokens.
- DeepSeek R1 8B es el más débil y el más lento también con protocolo justo.
- Un texto de Phi-4 se quedó razonando en inglés hasta agotar 6.000 tokens; en el archivo a ciegas quedó anotado como "no entregó".
