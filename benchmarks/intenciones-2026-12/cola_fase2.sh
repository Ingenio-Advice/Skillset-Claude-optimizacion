#!/bin/zsh
# Fase 2 (GPU): ruta Ollama en dev, semillas de LoRA, LoRA + kNN y, al final, la única pasada por test.
# Lee la selección hecha en dev por seleccionar.py. Reanudable. Correr con: caffeinate -i ./cola_fase2.sh
cd "$(dirname "$0")"
PY=~/.local/share/venvs/lora-mlx/bin/python
SEMILLAS=${SEMILLAS:-"1 2"}
eval "$($PY seleccionar.py | tail -1)"   # PROMPT DEFS K POR LR LORA
echo "seleccion: PROMPT=$PROMPT DEFS=$DEFS K=$K POR=$POR LR=$LR LORA=$LORA"
ev() {  # ev <conjunto> <nombre> [args...]
  local c=$1 n=$2; shift 2
  [[ -f resultados/$c/$n.json ]] && { echo "ya: $c/$n"; return; }
  echo "== $c/$n $(date +%H:%M)"; $PY evaluar.py --conjunto $c --nombre $n "$@" || echo "FALLO $c/$n"
}
KNN=(--k $K --por-etiqueta $POR)

# 1) ruta de producción (Ollama, la del MCP) en dev: base y con la mejor variante de prompt
ev dev ollama_base --motor ollama
ev dev ollama_mejor --motor ollama --defs $DEFS $KNN

# 2) LoRA + kNN en inferencia (el adaptador de la mejor semilla 0, con ejemplos en el prompt)
AD=adaptadores/$LORA/mejor
PRE=${LORA%_s0}   # nombre de las semillas: mismo prefijo que la semilla 0 (p. ej. lr5e-5)
ev dev lora_knn --adaptador $AD --defs orig $KNN

# 2b) velocidad (a): mismo adaptador con caché KV del system prompt; dev sin caché para comprobar
#     que las predicciones coinciden
ev dev lora_s0 --adaptador $AD --defs orig
ev dev lora_cache --adaptador $AD --defs orig --cache-prefijo

# 2c) velocidad (b): LoRA con prompt corto (solo la lista de etiquetas, sin definiciones), 1 época
if [[ ! -f resultados/lora/corto_s0.json ]]; then
  echo "== LoRA corto_s0 $(date +%H:%M)"
  $PY lora.py --nombre corto_s0 --lr $LR --semilla 0 --defs ninguna --epocas 1 || echo "FALLO corto_s0"
fi

# 3) semillas adicionales del mejor lr
for s in ${=SEMILLAS}; do
  n=${PRE}_s$s
  [[ -f resultados/lora/$n.json ]] && { echo "ya: $n"; continue; }
  echo "== LoRA $n $(date +%H:%M)"; $PY lora.py --nombre $n --lr $LR --semilla $s --defs orig --epocas 2 || echo "FALLO $n"
done

# 4) la única pasada por test (y legado): variantes fijadas en dev
for c in test legado; do
  ev $c base
  ev $c mejor_prompt --defs $DEFS $KNN
  for s in 0 ${=SEMILLAS}; do
    [[ -d adaptadores/${PRE}_s$s/mejor ]] && ev $c lora_s$s --adaptador adaptadores/${PRE}_s$s/mejor --defs orig
  done
  ev $c lora_knn --adaptador $AD --defs orig $KNN
  ev $c lora_cache --adaptador $AD --defs orig --cache-prefijo
  [[ -d adaptadores/corto_s0/mejor ]] && ev $c lora_corto --adaptador adaptadores/corto_s0/mejor --defs ninguna
  ev $c ollama_base --motor ollama
  ev $c ollama_mejor --motor ollama --defs $DEFS $KNN
done

# 5) latencia del embedding de la consulta (para kNN y el clasificador de embeddings)
[[ -f resultados/latencia_embed.json ]] || $PY latencia_embed.py
curl -s localhost:11434/api/generate -d '{"model":"qwen3-embedding:0.6b","keep_alive":0}' >/dev/null || true
curl -s localhost:11434/api/generate -d '{"model":"nemotron-3.5-bolt:e4b","keep_alive":0}' >/dev/null || true
echo LISTO-FASE2 $(date)
