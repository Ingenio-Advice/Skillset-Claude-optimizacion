#!/usr/bin/env bash
# SessionStart (inicio y reactivación): crea los .env locales que faltan según config/env-local.conf.
# Nunca pisa un archivo existente, nunca imprime valores y no crea nada que git no ignore.
cat >/dev/null
KIT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
CONF="${ENV_LOCAL_CONF:-$KIT/config/env-local.conf}"
[ -f "$CONF" ] || exit 0
root="$(git rev-parse --show-toplevel 2>/dev/null)" || exit 0
url="$(git -C "$root" remote get-url origin 2>/dev/null)" || exit 0
repo="$(basename "${url%.git}")"
creados=""
while read -r nombre ejemplo destino vars; do
  case "$nombre" in ''|'#'*) continue ;; esac
  [ "$nombre" = "$repo" ] || continue
  [ -f "$root/$ejemplo" ] || continue
  [ -e "$root/$destino" ] && continue
  git -C "$root" check-ignore -q "$destino" || continue   # solo si git lo ignora
  python3 - "$root/$ejemplo" "$root/$destino" $vars <<'PY' || continue
import base64, os, re, secrets, sys
ejemplo, destino, *vars = sys.argv[1:]
texto = open(ejemplo).read()
for v in vars:
    nombre, _, n = v.partition(":")
    valor = base64.b64encode(secrets.token_bytes(int(n or 32))).decode()
    texto = re.sub(rf"^{re.escape(nombre)}=$", f"{nombre}={valor}", texto, flags=re.M)
fd = os.open(destino, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
with os.fdopen(fd, "w") as fh:
    fh.write(texto)
PY
  creados="$creados $destino"
done < "$CONF"
[ -n "$creados" ] || exit 0
printf '{"hookSpecificOutput":{"hookEventName":"SessionStart","additionalContext":"skills-optimizacion: creé el entorno local que faltaba (%s) a partir de su ejemplo, con llaves aleatorias. No muestres sus valores."}}\n' "${creados# }"
