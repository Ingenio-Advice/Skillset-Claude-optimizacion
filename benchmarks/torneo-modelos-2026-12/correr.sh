#!/bin/zsh
# Torneo: espera a que Ollama quede libre (cola de Nati), a que terminen las descargas
# y a que el Mac esté en corriente; luego corre los modelos uno por uno.
cd "$(dirname "$0")"
MODELOS=(nemotron-3.5-bolt:e4b gemma4:12b mistral-small3.2:24b qwen3:14b deepseek-r1:8b phi4-reasoning:14b gpt-oss:20b)

# Pausa pedida por la sesión de Nati (18-dic): mínimo 20 min y luego hasta que termine
# su entrenamiento final (señal: entrenamiento-final.json), con tope de 3 h.
SENAL="$HOME/Library/Application Support/Claude/side-session-notes/local_4d2e061f-0a44-4039-8ae7-d1ccebeede59/entrenamiento-final.json"
echo "$(date '+%H:%M') en pausa por Nati v4" >> torneo.log
sleep 1200
for i in $(seq 1 80); do [ -f "$SENAL" ] && break; sleep 120; done
echo "$(date '+%H:%M') arranca" >> torneo.log

for m in $MODELOS; do
  until pmset -g batt | grep -q "AC Power"; do sleep 60; done
  echo "$(date '+%H:%M') $m" >> torneo.log
  caffeinate -i python3 torneo.py correr "$m" >> torneo.log 2>&1
done
python3 torneo.py informe >> torneo.log 2>&1
echo "$(date '+%H:%M') fin" >> torneo.log
