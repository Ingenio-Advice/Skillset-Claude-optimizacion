# Mezcla de modelos: qué hubiera costado cada metodología (19-dic-2026)

Datos reales: 3.395 sesiones de Claude Code en este Mac (23-ago a 19-dic-2026), ~222.000 llamadas al modelo, historia git de 17 repos y el registro de la escalera local (`~/Library/Caches/agentes/registro.jsonl`). Precios oficiales de la API al 19-dic-2026. El plan Max de US$200/mes es cupo, no factura: el "equivalente API" mide cuánto cupo se gastó.

**No están:** sesiones en la nube, Codex y chats de claude.ai. Por eso Elector, OpenFinance y parte de FULTR salen subrepresentados (Elector: 667 commits, solo US$228 locales).

## 1. Dónde se fue el gasto (real)

| Concepto | Equivalente API | % |
|---|---|---|
| Total ago-dic | US$25.981 | 100 % |
| Releer el contexto (lectura de caché) | 13.890 | 53 % |
| Escribir el contexto en caché | 8.874 | 34 % |
| Lo que el modelo escribe (salida) | 3.210 | 12 % |
| Conversación principal | ~20.800 | 80 % |
| Subagentes | ~5.200 | 20 % |
| Opus (5.5 y 5) | 19.890 | 77 % |
| Fable 5.1/5.2 (sin autorización explícita; sobre todo subagentes de UltraQuote) | 2.454 | 9 % |
| Haiku 5.5 (todo el periodo) | 28 | 0,1 % |

- **El 87 % es releer y reescribir contexto, no "pensar".** La conversación principal de Opus carga en promedio **345.000 tokens de contexto por llamada**.
- **63 % de las llamadas de Opus principal son comandos de terminal** (78.564 clasificados): leer/buscar archivos 27 %, git 18 %, VPS/ssh/remoto 17 %, scripts 12 %, pruebas/build 8 %, esperas/sondeos 3,5 %. Cada uno relee los 345k tokens a precio de Opus.
- Ediciones de código: solo 5 % de las llamadas. Lanzar agentes: 4 %. Conversación y decisiones: ~24 %.

## 2. Escalera local medida (13-16 dic)

- 551 tareas: Nemotron resolvió **414 (75 %)**; 134 subieron a Haiku; 3 a Sonnet.
- Lo que Haiku gastó en esas 137 tareas: ~US$0,90. **Haiku 5.5 cuesta US$0,10 / 0,50 por millón: 40 veces menos que Opus.** En dólares, Nemotron le ahorra muy poco a Haiku; su valor es otro (ver §5).
- Torneo (cuentas de obra): Qwen3 29/30, Nemotron 25/30 y 2,7 s, gpt-oss 22/30 (falla el punto de miles colombiano).

## 3. Escenarios simulados (equivalente API, US$, ago-dic)

`simular.py` reparte las llamadas principales por tipo de trabajo (medido) y aplica a cada tipo cuánto se puede delegar y a qué modelo. Supuestos en la cabecera del script.

| Escenario | Qué cambia | Cupo (equiv. US$) | vs real | Horas de máquina (medido) | vs real |
|---|---|---|---|---|---|
| S0 Real | Lo que pasó | 25.981 | — | 778 | — |
| S1 Solo Opus | Sin subagentes | 33.950 | +31 % | ~1.456 (cota alta) | +87 % |
| S2 Opus + Claude barato | Delegar a Haiku/Sonnet (60/40) | 15.303 | −41 % | 682 | −12 % |
| S2b Escalera Claude | Haiku primero, sube a Sonnet | 13.345 | −49 % | 680 | −13 % |
| S3 Escalera local | Nemotron → Haiku → Sonnet → Opus | 12.802 | −51 % | 621 | −20 % |
| S4 Escalera + higiene | S3 + una etapa por sesión, contexto ≤150k | 7.831 | −70 % | 612 | −21 % |
| **S5 Reina** | S4 + Sonnet como conversación principal en etapas de ejecución | **6.312** | **−76 %** | **581** | **−25 %** |

Horas de máquina = lo que el hilo principal hace mientras usted espera (llamadas al modelo + herramientas), sin contar su tiempo de lectura. Ver §3b.

Sensibilidad de S5: entre **US$5.484** (higiene fuerte) y **US$9.389** (higiene floja y 40 % menos trabajo delegable): **−64 % a −79 %**.

Lo que aporta cada palanca (de S0 a S5):

| Palanca | Ahorro |
|---|---|
| Delegar lo mecánico a Claude barato (S0→S2b) | ~US$12.600 |
| Modelos locales primero (S2b→S3) | ~US$540 (2-4 %) |
| Higiene de contexto (S3→S4) | ~US$5.000 |
| Sonnet como principal en ejecución (S4→S5) | ~US$1.500 |

## 3b. Tiempo de máquina, medido (19-dic)

Fuente: 470.825 eventos con hora en las transcripciones (`tiempos.py`, `tiempos_analisis.py`, `paralelismo.py`, `simular_tiempo.py`).

- **Real (ago-dic): 778 horas de máquina en el hilo principal.** 382 h son llamadas a Opus (132.891 llamadas, 10,3 s cada una) y 396 h son herramientas: VPS/ssh/scripts 141 h, pruebas y git 110 h, esperas con `sleep` 41 h, agentes y mensajes 77 h, leer archivos 20 h, editar 7 h.
- **La mitad del tiempo no es el modelo: es esperar herramientas.** Ningún cambio de modelo acelera un `ssh`, una prueba o un build.
- **El contexto largo casi no frena:** Opus tarda 3,6 s por llamada con 100k tokens y 4,1 s con 800k. Lo que pesa es lo que escribe: 9,3 s por cada 1.000 tokens de salida. Por eso la higiene de contexto ahorra mucho cupo (−39 puntos) pero poco tiempo (−1 punto).
- **Velocidad por paso:** Nemotron 1,3 s (registro de la escalera; mediana 0,5 s), Haiku subagente 8,4 s, Sonnet subagente 9,0 s, Opus principal 10,3 s. Sonnet escribe 35 % más rápido que Opus por token.
- **Paralelismo real:** dentro de una sesión corren en promedio 1,58 agentes a la vez (mediana 1,3; el 10 % de las sesiones pasa de 2,8). No 4.
- **Aquí los modelos locales sí pesan:** pasar de la escalera de Claude a la escalera local (S2b→S3) ahorra 7 puntos de tiempo, porque Nemotron responde en un segundo y Haiku en ocho.

Sensibilidad del tiempo de S5:

| Supuesto | S5 |
|---|---|
| Paralelismo 1,3 y Nemotron lento (5 s por paso) | −14 % |
| Medido: paralelismo 1,58 y Nemotron 2 s por paso | −25 % |
| Paralelismo 2,8 y Nemotron 1,3 s | −37 % |

Lo que no se mide con datos históricos: cuánta tarea de verdad se puede delegar sin perder calidad, y cuánto acierta Nemotron como agente en tareas de código (el 75 % medido es en tareas cortas de leer, clasificar y extraer). Eso solo se mide con un piloto: aplicar la política una semana y volver a correr estos scripts.

## 4. Por proyecto

| Proyecto | Real | S2b | S3 | S5 | Mezcla recomendada (lo que cambia respecto a la regla general) |
|---|---|---|---|---|---|
| EyA herramientas (sin clasificar) | 7.693 | 3.846 | 3.659 | 1.932 | Igual que Tekton/UltraQuote según la etapa |
| EyA UltraQuote/costos | 3.196 | 1.335 | 1.292 | 864 | Prohibido Fable en subagentes (US$1.352 aquí). Lotes de precios: Nemotron extrae, Qwen3 verifica cuentas |
| ERP EyA | 3.187 | 1.640 | 1.598 | 751 | Mucho CRUD: Sonnet principal en ejecución, Haiku verifica; Opus solo arquitectura |
| EyA Erwin/Nerson | 1.999 | 1.084 | 1.027 | 479 | Corpus en volumen (clasificar, extraer providencias): Nemotron; razonamiento jurídico y redacción: Opus; citas: verificador determinista |
| EyA Tekton/estructuras | 1.410 | 773 | 729 | 338 | Diseño de ingeniería: Opus. Verificación numérica: pruebas deterministas + Qwen3 |
| M1 | 1.147 | 634 | 614 | 258 | Regla general |
| TUNOM | 903 | 495 | 479 | 205 | Regla general; datos de empleados: solo local |
| FULTR | 723 | 403 | 387 | 165 | Regla general |
| Video Emma | 710 | 369 | 359 | 166 | Regla general |
| OpenFinance | 693 | 379 | 370 | 155 | Sin Fable (US$304 aquí); datos financieros de personas: solo local |
| Bot de trading | 538 | 297 | 287 | 122 | Backtests con código determinista en el VPS; sin Fable (US$218) |
| Agencia de marketing | 537 | 313 | 292 | 127 | Borradores de copy: Nemotron; versión final: Sonnet/Opus |
| Ventanita TV | 394 | 202 | 193 | 96 | Curaduría y clasificación de contenido: Nemotron |
| Elector | 228 | 129 | 123 | 52 | Datos personales de votantes: obligatorio local |
| NATIVO / Nati | 221 | 130 | 119 | 54 | Conversaciones sintéticas: Nemotron genera, Qwen3 juzga; producción: Haiku en el VPS |

Cifras por proyecto en `escenarios.json` (lo regenera `python3 simular.py`). EyA herramientas sin clasificar: 7.693 / 3.846 / 3.659 / 1.932; otros y scratch: 1.929 / 1.042 / 1.017 / 436; EyA estudio y web: 315 / 182 / 170 / 74; EyA equipo-agente: 159 / 94 / 87 / 38.

**Sí hay una combinación reina (S5) y sirve para todos los proyectos.** Lo que cambia de un proyecto a otro es solo a qué modelo local va el volumen y qué datos no pueden salir del Mac.

## 5. Política propuesta

Principio: **el modelo caro piensa con poco contexto; el barato hace el volumen; el código determinista repite.**

| Escalón | Para qué | No para |
|---|---|---|
| 0. Código determinista | Todo lo repetible: operaciones del VPS, git, pruebas, transformaciones de datos, verificación de citas | — |
| 1. Nemotron (local) | Leer y resumir, buscar, clasificar, extraer, borradores, correr pruebas y reportar, lotes. **Obligatorio con datos personales o confidenciales** | Escribir código de varios archivos |
| 1b. Qwen3 (local) | Cuentas y números (APU, AIU, canon, liquidaciones); juez a ciegas de Nemotron | Volumen (es 9 veces más lento) |
| 1c. gpt-oss (local) | Desempate cuando Nemotron y Qwen3 no coinciden; segunda opinión rápida | Leer cifras con punto de miles sin normalizarlas antes |
| 2. Haiku 5.5 | Explorador, verificador, revisor de diffs, implementación de especificación cerrada y corta; lo que Nemotron no resuelve | Diseño |
| 3. Sonnet 5.5 | **Conversación principal en etapas de ejecución** (implementar un plan ya decidido); implementador de cambios de varios archivos | Decisiones de arquitectura o de negocio |
| 4. Opus 5.5 | Diseño, decisiones, conversación con Juan, integración y revisión final | Correr comandos, leer archivos en volumen, esperar procesos |
| Fable | Solo con autorización explícita de Juan | Subagentes |

Reglas de contexto (la palanca más grande después de delegar):
1. Una etapa por sesión. Al cerrar, `TRASPASO.md` y sesión nueva.
2. Si la conversación principal pasa de ~150k tokens, compactar o traspasar.
3. Opus no corre comandos en serie: si una tarea necesita más de ~5 comandos, la hace un agente que devuelve un resumen corto.
4. Nada de sondeos: `run_in_background` y esperar el aviso.

Valor real de los modelos locales (no es plata): privacidad (datos que no pueden salir), volumen sin cupo (lotes de millones de tokens), funcionar sin internet y respuesta en segundos para tareas chicas. En dólares aportan 2-4 %.

## Archivos

`uso_claude.py` (extrae el uso de las transcripciones), `costos.py` (precio por proyecto), `bash_tipos.py` (clasifica comandos), `simular.py` (escenarios), `sensibilidad.py`, `uso.csv`, `por_proyecto.json`, `escenarios.json`.
