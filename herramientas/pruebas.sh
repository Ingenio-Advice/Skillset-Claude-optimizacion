#!/usr/bin/env bash
# Suite completa del kit: un proceso por archivo (varios comparten estado global), 4 a la vez.
# En el VPS: `remoto pruebas`. Un archivo suelto: herramientas/pruebas.sh tests/test_escalera.py
cd "$(dirname "$0")/.." || exit 1
REGISTROS=$(mktemp -d); export REGISTROS
[ $# -gt 0 ] || set -- tests/test_*.py skills/*/tests/test_*.py
printf '%s\0' "$@" | xargs -0 -P 4 -I{} bash -c '
  r="$REGISTROS/$(echo "{}" | tr / _)"
  if python3 -m pytest -q "{}" >"$r" 2>&1; then echo "ok     {}: $(tail -1 "$r")"
  else echo "FALLA  {}"; tail -40 "$r"; touch "$REGISTROS/falla"; fi'
if [ -e "$REGISTROS/falla" ]; then echo "HAY FALLAS"; exit 1; fi
echo "TODO PASA: $# archivos"
