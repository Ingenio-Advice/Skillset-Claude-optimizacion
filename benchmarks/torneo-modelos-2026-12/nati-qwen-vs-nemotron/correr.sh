#!/bin/bash
# Corre la comparación completa cuando termina la evaluación de la otra sesión. Un modelo cargado a la vez.
set -u
B=/private/tmp/claude-501/s/182926603339/scratchpad/bench
N="$(ls -d /Users/jj/Developer/JM*/nativo-minimarket/.claude/worktrees/compassionate-davinci-6ee619/herramientas/nati)"
PY="$N/.venv/bin/python"
NEM=nemotron-3.5-bolt:e4b
QW=qwen3:14b
CANT=${1:-200}
# Espera sin gastar tokens a que la otra sesión suelte a Nemotron
while kill -0 19353 2>/dev/null; do sleep 20; done
cd "$B"
caffeinate -i bash -c "
  '$PY' -I generar_clientes.py '$N' '$B/${NEM/:/_}' $NEM $CANT
  '$PY' -I generar_clientes.py '$N' '$B/${QW/:/_}' $QW $CANT
  curl -s http://127.0.0.1:11434/api/chat -d '{\"model\":\"$QW\",\"messages\":[{\"role\":\"user\",\"content\":\"hola\"}],\"think\":false,\"stream\":false,\"options\":{\"num_ctx\":4096}}' >/dev/null
  ollama ps > '$B/memoria.txt'
  for J in $QW $NEM; do for S in $NEM $QW; do
    '$PY' -I juzgar.py '$N' '$B/'\${S/:/_}/mensajes.jsonl \$J '$B/'\${S/:/_}/juez_\${J/:/_}.jsonl
  done; done
  '$PY' -I comparar.py '$N' '$B' '$B/nati.joblib' $NEM $QW
"
