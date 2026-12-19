#!/bin/zsh
# Repetición de los 4 modelos dudosos con el protocolo corregido (AUDITORIA.md).
# Corre solo con el Mac en corriente; deja en el registro la swap y los procesos pesados al empezar cada modelo.
cd "$(dirname "$0")"
export TORNEO_V2=1 TORNEO_RES="$PWD/resultados_v2"
L=torneo_v2.log
echo "$(date '+%d-%m %H:%M') arranca" >> $L
for m in phi4-reasoning:14b mistral-small3.2:24b gemma4:12b deepseek-r1:8b; do
  until pmset -g batt | grep -q "AC Power"; do sleep 60; done
  T=cuentas,redaccion; [[ $m == deepseek* ]] && T=cuentas,redaccion,extraccion
  echo "$(date '+%H:%M') $m ($T) | $(sysctl -n vm.swapusage | cut -d' ' -f4-6) | otros: $(ps -axo %cpu,comm | awk '$1>50' | wc -l | tr -d ' ') procesos >50% CPU" >> $L
  TORNEO_TAREAS=$T caffeinate -i python3 torneo.py correr "$m" >> $L 2>&1
done
python3 informe_v2.py >> $L 2>&1
echo "$(date '+%H:%M') fin" >> $L
