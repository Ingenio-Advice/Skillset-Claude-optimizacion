---
name: gpu-bajo-demanda
description: Protocolo para levantar, preparar y apagar la GPU alquilada de Ingenio (Hostinger, RTX 4090) y, si hace falta, el LLM propio (Nemotron en Ollama) con su túnel al VPS de EyA. Usar cuando el usuario pida "levanta la GPU", "crea una instancia GPU", "prende el LLM propio / Nemotron", "dale un boost con GPU", "apaga el LLM", o cuando la GPU nueva cambie de IP y puerto. Para mandar trabajos a una GPU ya lista se usa el comando `gpu` (ingenio-devops/gpu/LEEME.md), no esta skill.
---

# GPU bajo demanda

La GPU cobra **por hora, se use o no** (~46 créditos/h en la RTX 4090), y si los créditos llegan a cero Hostinger **destruye** la instancia (no la pausa): cambian IP y puerto y se pierde todo lo que no se haya traído. Los scripts de esta skill están en `scripts/` (junto a este archivo) y usan dos alias de `~/.ssh/config`: `gpu-ingenio` (la GPU, fuente única de IP y puerto) y `eya-vps`.

## 0. ¿Hace falta? — decidir antes de gastar

Con los precios de nov-2026, **el LLM propio no le gana a la API en costo**: Claude Haiku 5.5 cuesta US$0,10/M de entrada y US$0,50/M de salida (la mitad por Batch API). La GPU al 100 % produce ~0,3–0,7 M tokens/h (59 tok/s medidos con una consulta; el resto es estimado con 4 en paralelo): eso en Haiku 5.5 vale ~US$0,30–0,65/h. Solo empata si el crédito vale menos de ~US$0,01 **y** la tarjeta está ocupada todo el tiempo; ociosa, pierde varias veces. Y Haiku 5.5 es bastante más capaz que Nemotron (4.000 millones de parámetros efectivos).

Levante la GPU solo si se cumple al menos una:
- **Cómputo que no es LLM:** entrenar o evaluar modelos (PyTorch), Whisper, procesamiento de imagen o video.
- **Datos que no deben salir** de máquinas propias (p. ej. expedientes con datos personales sensibles).
- **Un lote enorme y de una vez** (millones de documentos para clasificar o pre-filtrar) donde la calidad de un modelo pequeño alcanza, medida contra una muestra.

Si no, diga al usuario que lo barato es Haiku 5.5 por API (o por lotes) y no levante nada. Si la tarea es LLM, la instancia vive horas, no semanas: se crea, se procesa el lote, se traen resultados, se borra.

## 1. Crear la instancia — es una compra

- Confirme con el usuario en el chat: tipo de GPU, región y costo por hora. Sin un sí explícito no se crea nada.
- Con el conector de Hostinger autorizado (`/mcp`), se puede crear desde aquí; si no, la crea el usuario en el panel. En ambos casos, **agregar la llave pública del Mac** (`~/.ssh/id_ed25519.pub`) en el campo «Clave SSH» al crear: evita el paso de contraseña.
- Recuerde al usuario: saldo suficiente o recarga automática, o la instancia muere sin aviso.

## 2. Apuntar y asegurar (Claude)

`apuntar.sh` modifica `~/.ssh/config`: córralo solo con la orden expresa del usuario. Toca únicamente el bloque `Host gpu-ingenio`, deja un respaldo, restaura si el archivo queda ilegible y al final prueba que los demás servidores (VPS) sigan entrando.

```bash
bash scripts/apuntar.sh <ip> <puerto>    # alias gpu-ingenio + prueba de la llave y de los VPS
bash scripts/asegurar.sh                 # sin contraseña, sin root, huella propia
```

Si `apuntar.sh` dice que la llave no entra, el usuario corre el `ssh-copy-id` que el script imprime (pide la contraseña del panel; Claude nunca la escribe). Luego `asegurar.sh`.

Avise a la sesión que mantiene `ingenio-devops/gpu` (`gpu.sh` y `LEEME.md`) la IP y el puerto nuevos, para que el comando `gpu` y la guía queden alineados. Esta skill no edita esos archivos.

## 3. LLM propio (solo si el paso 0 lo justificó)

1. **El instalador de Ollama lo corre el usuario** (el control de permisos bloquea a Claude ejecutar un instalador bajado de internet). Que pegue en su Terminal:
   ```bash
   ssh gpu-ingenio 'curl -fsSL https://ollama.com/install.sh | sh'
   ```
2. **Antes de lanzar otros trabajos en la máquina**, Claude corre:
   ```bash
   bash scripts/preparar_llm.sh             # por defecto nemotron-3.5-bolt:e4b-q8_0
   ```
   Deja: contexto de 32.768 tokens, 4 consultas a la vez, caché q8_0, modelo siempre cargado (~9,6 GB de VRAM), prioridad de procesador. Si Ollama no detecta la tarjeta, el script lo **apaga y falla** en vez de dejarlo corriendo en el procesador (lento y les quita núcleos a los demás).
3. Si el VPS de EyA debe usarlo:
   ```bash
   bash scripts/tunel_vps.sh
   ```
   Host del VPS: `http://127.0.0.1:11434/v1` · contenedores: `http://172.16.0.1:11434/v1`. Las reglas de ufw para contenedores ya existen (aprobadas el 29-nov-2026); si el script avisa que faltan, pedir visto bueno antes de crearlas: es un cambio de firewall de producción.
4. Las llamadas mandan `"think": false`; si no, el modelo gasta cientos de tokens "pensando".

## 4. Apagar

```bash
bash scripts/apagar_llm.sh               # Ollama y túnel quietos; el modelo queda en disco
```

Borrar la instancia (lo que de verdad deja de cobrar) es decisión del usuario: antes, `gpu traer` de todo lo que haya que conservar y confirmar que ninguna otra sesión tiene trabajos corriendo (`gpu estado`).

## Lo aprendido (29-nov-2026)

- **Ollama no detectó la tarjeta en una máquina ya cargada.** En la instancia vacía funcionó a la primera; en otra, con barridos de procesador (tekton, trading) y un proceso de PyTorch usando la tarjeta desde su propio namespace, la detección se colgó a los 30 s cada vez, con `OLLAMA_LLM_LIBRARY` y `CUDA_VISIBLE_DEVICES` fijados también. Causa más probable, medida después con PyTorch en esa misma instancia: la **primera inicialización de CUDA tardó ~90 s** (luego, operaciones en fracciones de segundo), más que la espera de 30 s de Ollama. `preparar_llm.sh` reintenta tres veces; si aun así falla, calentar CUDA antes o alargar esa espera. Prepare el LLM primero, con la máquina vacía.
- **`nvidia-smi` puede marcar 0 MiB** aunque la tarjeta esté ocupada por un proceso en otro namespace de montaje; la memoria real libre la da CUDA (`cuMemGetInfo`).
- **Las imágenes de Hostinger comparten la huella SSH** entre instancias: por eso `asegurar.sh` la regenera.
- **La primera consulta tras un reinicio tarda ~76 s** (carga del modelo); con `KEEP_ALIVE=-1` no se repite.
- **No pare trabajos ajenos** para liberar la tarjeta sin el visto bueno del usuario.
