#!/bin/bash
# apuntar.sh <ip> <puerto>
# Deja el alias `gpu-ingenio` de ~/.ssh/config apuntando a la instancia GPU nueva
# y comprueba que la llave del Mac entra. Fuente única de IP y puerto para la skill.
set -euo pipefail
IP="${1:?uso: apuntar.sh <ip> <puerto>}"; PUERTO="${2:?uso: apuntar.sh <ip> <puerto>}"
CFG="$HOME/.ssh/config"
touch "$CFG"
if grep -q '^Host gpu-ingenio$' "$CFG"; then
  # Reemplaza HostName y Port solo dentro del bloque gpu-ingenio
  awk -v ip="$IP" -v p="$PUERTO" '
    /^Host /{dentro=($0=="Host gpu-ingenio")}
    dentro && /^[[:space:]]*HostName /{print "  HostName " ip; next}
    dentro && /^[[:space:]]*Port /{print "  Port " p; next}
    {print}' "$CFG" > "$CFG.tmp" && mv "$CFG.tmp" "$CFG"
else
  printf '\nHost gpu-ingenio\n  HostName %s\n  Port %s\n  User ubuntu\n  IdentityFile ~/.ssh/id_ed25519\n  IdentitiesOnly yes\n' "$IP" "$PUERTO" >> "$CFG"
fi
chmod 600 "$CFG"
echo "gpu-ingenio -> $IP:$PUERTO"
if ssh -o BatchMode=yes -o ConnectTimeout=15 -o StrictHostKeyChecking=accept-new gpu-ingenio 'echo LLAVE_OK' 2>/dev/null; then
  exit 0
fi
cat <<EOF
La llave del Mac todavía no entra. Una de dos (la hace Juan, no Claude):
  - En el panel de Hostinger, agregar la llave pública ~/.ssh/id_ed25519.pub a la instancia, o
  - Correr en la Terminal:  ssh-copy-id -i ~/.ssh/id_ed25519.pub -p $PUERTO ubuntu@$IP
    (pide la contraseña del panel una sola vez)
EOF
exit 1
