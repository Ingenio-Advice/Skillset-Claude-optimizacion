#!/bin/bash
# tunel_vps.sh
# Conecta el VPS de EyA (eya-vps) con el Ollama de gpu-ingenio por un túnel SSH permanente.
# Host del VPS: http://127.0.0.1:11434 · contenedores Docker: http://172.16.0.1:11434 (/v1 compatible OpenAI).
# La llave del túnel solo sirve para llegar al puerto 11434 de la GPU (no da consola).
set -euo pipefail
IP=$(ssh -G gpu-ingenio | awk '/^hostname /{print $2}')
PUERTO=$(ssh -G gpu-ingenio | awk '/^port /{print $2}')
PUB=$(ssh -o BatchMode=yes eya-vps 'test -f /root/.ssh/gpu_ingenio_tunel || ssh-keygen -q -t ed25519 -N "" -C tunel-ollama-eya-vps -f /root/.ssh/gpu_ingenio_tunel; cat /root/.ssh/gpu_ingenio_tunel.pub')
ssh -o BatchMode=yes gpu-ingenio "grep -q tunel-ollama-eya-vps ~/.ssh/authorized_keys 2>/dev/null || echo 'restrict,port-forwarding,permitopen=\"127.0.0.1:11434\",command=\"/bin/false\" $PUB' >> ~/.ssh/authorized_keys"
ssh -o BatchMode=yes eya-vps "IP=$IP PUERTO=$PUERTO bash -s" <<'REMOTO'
set -euo pipefail
cat > /etc/systemd/system/tunel-ollama-gpu.service <<UNIT
[Unit]
Description=Tunel SSH al modelo local (Ollama) en la maquina GPU
After=network-online.target docker.service
Wants=network-online.target

[Service]
ExecStart=/usr/bin/ssh -N -i /root/.ssh/gpu_ingenio_tunel -p $PUERTO -o ExitOnForwardFailure=yes -o ServerAliveInterval=30 -o ServerAliveCountMax=3 -o StrictHostKeyChecking=accept-new -o IdentitiesOnly=yes -o GatewayPorts=yes -L 127.0.0.1:11434:127.0.0.1:11434 -L 172.16.0.1:11434:127.0.0.1:11434 ubuntu@$IP
Restart=always
RestartSec=10

[Install]
WantedBy=multi-user.target
UNIT
ssh-keygen -R "[$IP]:$PUERTO" -f /root/.ssh/known_hosts >/dev/null 2>&1 || true
systemctl daemon-reload
systemctl enable tunel-ollama-gpu.service >/dev/null 2>&1
systemctl restart tunel-ollama-gpu.service
sleep 4
for d in 127.0.0.1 172.16.0.1; do
  curl -s -m 10 -o /dev/null -w "$d:11434 -> HTTP %{http_code}\n" http://$d:11434/api/tags || echo "$d:11434 -> sin respuesta"
done
ufw status | grep -q "172.16.0.1 11434" || echo "AVISO: faltan las reglas de ufw para contenedores (pedir visto bueno a Juan antes de crearlas)."
REMOTO
