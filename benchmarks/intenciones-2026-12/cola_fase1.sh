#!/bin/zsh
# Fase 1 (GPU, MLX): variantes de prompt en dev, clasificador de embeddings y barrido de lr de LoRA.
# Reanudable: salta lo que ya tiene resultado. Correr con: caffeinate -i ./cola_fase1.sh
cd "$(dirname "$0")"
PY=~/.local/share/venvs/lora-mlx/bin/python
set -e
ev() {  # ev <nombre> [args...]
  local n=$1; shift
  [[ -f resultados/dev/$n.json ]] && { echo "ya: $n"; return; }
  echo "== $n $(date +%H:%M)"; $PY evaluar.py --conjunto dev --nombre $n "$@"
}
ev base
ev contrastiva --defs contrastiva
for k in 4 8 16; do
  ev knn${k} --defs contrastiva --k $k
  ev knn${k}_bal2 --defs contrastiva --k $k --por-etiqueta 2
done
[[ -f resultados/emb_seleccion.json ]] || { echo "== emb_clf $(date +%H:%M)"; $PY emb_clf.py; }
curl -s localhost:11434/api/generate -d '{"model":"qwen3-embedding:0.6b","keep_alive":0}' >/dev/null || true
for lr in 1e-4 5e-5 2e-4 5e-4; do
  n=lr${lr}_s0
  [[ -f resultados/lora/$n.json ]] && { echo "ya: $n"; continue; }
  echo "== LoRA $n $(date +%H:%M)"; $PY lora.py --nombre $n --lr $lr --semilla 0 --defs orig --epocas 2 || echo "FALLO $n"
done
echo LISTO-FASE1 $(date)
