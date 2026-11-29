#!/bin/bash
# preparar_llm.sh [modelo]
# Requisito: Ollama ya instalado en gpu-ingenio (el instalador lo corre Juan, ver SKILL.md).
# Configura Ollama, comprueba que USA LA TARJETA (si cae a procesador, lo apaga y falla),
# descarga el modelo, lo deja cargado y mide la velocidad.
set -euo pipefail
MODELO="${1:-nemotron-3.5-bolt:e4b-q8_0}"
ssh -o BatchMode=yes gpu-ingenio "MODELO='$MODELO' bash -s" <<'REMOTO'
set -euo pipefail
command -v ollama >/dev/null || { echo "Ollama no está instalado: falta el paso del instalador."; exit 3; }
sudo mkdir -p /etc/systemd/system/ollama.service.d
sudo tee /etc/systemd/system/ollama.service.d/override.conf >/dev/null <<'CONF'
[Service]
Environment=OLLAMA_KEEP_ALIVE=-1
Environment=OLLAMA_CONTEXT_LENGTH=32768
Environment=OLLAMA_NUM_PARALLEL=4
Environment=OLLAMA_FLASH_ATTENTION=1
Environment=OLLAMA_KV_CACHE_TYPE=q8_0
Nice=-10
CPUWeight=1000
CONF
sudo systemctl daemon-reload
sudo systemctl enable ollama >/dev/null 2>&1
# Ollama se rinde a los 30 s buscando la tarjeta. En algunas instancias la PRIMERA
# inicialización de CUDA tarda ~90 s (medido con torch en GPU-IngenioIA-2), así que
# se reintenta: los intentos siguientes encuentran CUDA ya caliente.
for intento in 1 2 3; do
  DESDE=$(date '+%Y-%m-%d %H:%M:%S')
  sudo systemctl restart ollama
  L=""
  for i in $(seq 1 18); do
    L=$(sudo journalctl -u ollama --no-pager --since "$DESDE" | grep 'msg="inference compute"' | tail -1 || true)
    [ -n "$L" ] && break; sleep 5
  done
  echo "intento $intento: $(echo "$L" | grep -oE 'library=[a-z0-9_]+' || echo 'sin respuesta')"
  if [ -n "$L" ] && ! echo "$L" | grep -q 'library=cpu'; then break; fi
  L=""
done
if [ -z "$L" ]; then
  sudo systemctl disable --now ollama >/dev/null 2>&1
  echo "FALLA: Ollama no detectó la tarjeta en 3 intentos (cae a procesador). Lo dejé APAGADO."
  echo "Pistas (29-nov-2026): la primera inicialización de CUDA puede tardar ~90 s, más que la"
  echo "espera de 30 s de Ollama; calentar CUDA antes (p. ej. un torch.randn(1, device='cuda'))"
  echo "y reintentar, o buscar en la versión instalada cómo alargar esa espera. Preparar el LLM"
  echo "con la máquina vacía, antes de lanzar otros trabajos."
  exit 2
fi
ollama pull "$MODELO" 2>&1 | tail -1
curl -s -m 300 http://127.0.0.1:11434/api/generate -d "{\"model\":\"$MODELO\",\"keep_alive\":-1}" >/dev/null
ollama ps | tail -1
curl -s http://127.0.0.1:11434/api/generate -d "{\"model\":\"$MODELO\",\"prompt\":\"Escribe un parrafo de 120 palabras sobre logistica urbana.\",\"stream\":false,\"think\":false}" \
  | python3 -c 'import json,sys; r=json.load(sys.stdin); print("velocidad:", round(r["eval_count"]/(r["eval_duration"]/1e9),1), "tokens/s")'
nvidia-smi --query-gpu=memory.used,memory.total --format=csv,noheader | sed 's/^/VRAM (puede marcar 0 si otro proceso usa otro namespace): /'
REMOTO
