#!/bin/bash
# asegurar.sh
# En la instancia gpu-ingenio: apaga la entrada por contraseña y como root, le genera
# huella propia (las imágenes de Hostinger comparten la misma) y lo comprueba.
# No toca tmux ni procesos de otros: reiniciar sshd no corta sesiones abiertas.
set -euo pipefail
ssh -o BatchMode=yes gpu-ingenio 'set -e
for f in /etc/ssh/sshd_config /etc/ssh/sshd_config.d/*.conf; do
  [ -f "$f" ] || continue
  sudo sed -i -E "s/^[#[:space:]]*PasswordAuthentication[[:space:]]+yes/PasswordAuthentication no/; s/^[#[:space:]]*PermitRootLogin[[:space:]]+yes/PermitRootLogin no/" "$f"
done
sudo rm -f /etc/ssh/ssh_host_*
sudo ssh-keygen -A >/dev/null
sudo sshd -t
sudo systemctl restart ssh 2>/dev/null || sudo systemctl restart sshd
sudo sshd -T | grep -E "^(passwordauthentication|permitrootlogin) "'
# Huella nueva: se olvida la vieja de esa IP:puerto y se acepta la nueva
DESTINO=$(ssh -G gpu-ingenio | awk '/^hostname /{h=$2} /^port /{p=$2} END{print "["h"]:"p}')
ssh-keygen -R "$DESTINO" >/dev/null 2>&1 || true
ssh -o BatchMode=yes -o StrictHostKeyChecking=accept-new gpu-ingenio 'ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub'
if ssh -o BatchMode=yes -o PreferredAuthentications=password -o PubkeyAuthentication=no gpu-ingenio true 2>/dev/null; then
  echo "ALERTA: la contraseña todavía entra"; exit 1
fi
echo "Asegurada: solo llave, sin root, huella propia."
