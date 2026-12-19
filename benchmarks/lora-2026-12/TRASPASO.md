# Traspaso: Etapa 4 (LoRA) cerrada, 19-dic-2026

**Estado:** el piloto LoRA para clasificar no gana (104/120 = base 104/120; umbral 114 y ningún pliegue peor). No se integra al servidor MCP. Detalle en `README.md` e `informe.json`.

**Qué queda en el Mac** (fuera de git, nada borrado):
- Pesos oficiales de NVIDIA en BF16 (15 GB) y su versión de 4 bits (3,9 GB), en `~/.local/share/modelos-mlx/`.
- Los 15 adaptadores del piloto (927 MB), en `lora-piloto/`.
- El venv `~/.local/share/venvs/lora-mlx` (394 MB).
- Borrar cualquiera de estos pide visto bueno de Juan.

**Siguientes pasos posibles**, ninguno en curso:
1. Afinar la definición de `fuera_de_alcance` en `intenciones.json`. Concentra la mayoría de los errores en todas las variantes. Medirlo con `piloto.py --solo-base` toma ~1 min y no requiere entrenar.
2. Repetir el LoRA solo si aparecen datos reales. Antes hay que crear y llenar `~/.claude/memoria-local/ejemplos.sqlite`, que hoy no existe.
3. Si no se va a repetir, liberar ~20 GB borrando el BF16 y los adaptadores (con visto bueno).

**Para retomar:** leer solo este archivo y `README.md`. El script es `piloto.py`. Corre con el python del venv `lora-mlx`.
