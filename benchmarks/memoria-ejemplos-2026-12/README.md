# Memoria de ejemplos: con y sin (19-dic-2026)

`medir.py` corre las tareas del torneo de modelos (`../torneo-modelos-2026-12/tareas/`, fuera de git) por las herramientas `local_*`, todas con `privado: true` (costo de API cero), en dos fases: sin memoria (llena la memoria con lo verificado) y con memoria (los 3 ejemplos más parecidos, nunca el caso mismo). Resultado en `informe.json`.

| Tipo | Casos | Acierto sin memoria | Acierto con memoria | Escalaría (sin → con) |
|---|---|---|---|---|
| clasificar (Nemotron) | 120 | 88,3 % (106) | 85,0 % (102) | 0 % → 0 % |
| extraer (Nemotron, por campo) | 12 APU, 196 campos | 95,4 % (187) | 100 % (196) | 0 % → 0 % |
| cuentas (Qwen3 14B) | 30 | 96,7 % (29) | 100 % (30) | 0 % → 0 % |

Lectura:
- Ninguna tarea falló la verificación en ninguna fase, así que la escalada no podía bajar: ya era 0 %.
- Extracción mejora 9 campos de 196: los ejemplos fijan el formato colombiano de los números.
- Cuentas: 1 caso de 30, dentro del ruido de una sola corrida.
- Clasificación empeora 4 de 120. La verificación de clasificar solo exige que la etiqueta esté en la lista, así que la memoria guardó también los ~12 % de etiquetas equivocadas del propio Nemotron, y esos ejemplos arrastran errores. Por eso la memoria queda apagada por defecto en clasificar (`LOCAL_MEMORIA_SIN`); `medir.py` la prende en todos los tipos para seguir midiéndolos.
- Una sola corrida, muestras chicas: es indicio, no prueba.
- Tiempo: clasificar 48 → 57 s por 120 textos; cuentas 28 → 32 min por 30 (prompts más largos).
