#!/usr/bin/env bash
# Instala el kit en ~/.claude para que aplique a TODOS los proyectos de este computador.
# Usa enlaces simbólicos: un `git pull` en este repo actualiza todo sin reinstalar.
set -euo pipefail

KIT="$(cd "$(dirname "$0")" && pwd)"
SIN_CODEX=0
OPUSPLAN=""          # ""=por defecto: opusplan si `model` no está fijado | "si"=forzar opusplan | "no"=volver a Opus (model: opus)
SIN_AGENTE_MEDICION=0
for a in "$@"; do
  case "$a" in
    --sin-codex) SIN_CODEX=1 ;;
    --opusplan) OPUSPLAN="si" ;;
    --sin-opusplan) OPUSPLAN="no" ;;
    --sin-medicion) SIN_AGENTE_MEDICION=1 ;;
  esac
done
DEST="${CLAUDE_CONFIG_DIR:-$HOME/.claude}"
mkdir -p "$DEST/agents" "$DEST/skills"

echo "→ Agentes"
for f in "$KIT"/agents/*.md; do
  ln -sfn "$f" "$DEST/agents/$(basename "$f")"
  echo "   $(basename "$f" .md)"
done

echo "→ Skills"
for d in "$KIT"/skills/*/; do
  n="$(basename "$d")"
  ln -sfn "${d%/}" "$DEST/skills/$n"
  echo "   $n"
done

echo "→ Reglas globales (~/.claude/CLAUDE.md)"
MD="$DEST/CLAUDE.md"
touch "$MD"
if grep -q "skills-optimizacion:inicio" "$MD"; then
  # Reemplaza el bloque existente por la versión actual
  awk '/skills-optimizacion:inicio/{skip=1} !skip{print} /skills-optimizacion:fin/{skip=0}' "$MD" > "$MD.tmp" && mv "$MD.tmp" "$MD"
fi
# Quita las líneas en blanco del final antes de agregar el bloque (antes se sumaba una por instalación)
awk '{l[NR]=$0} END{n=NR; while (n>0 && l[n] ~ /^[[:space:]]*$/) n--; for (i=1;i<=n;i++) print l[i]}' "$MD" > "$MD.tmp" && mv "$MD.tmp" "$MD"
{ [ -s "$MD" ] && echo; cat "$KIT/config/CLAUDE.md"; } >> "$MD"

echo "→ Modelo, entorno y hooks (~/.claude/settings.json)"
S="$DEST/settings.json"
[ -f "$S" ] || echo '{}' > "$S"
cp "$S" "$S.bak"
# Respaldo con fecha: el .bak se pisa en cada instalación, este no.
RESPALDO="$S.bak-$(date +%Y%m%d-%H%M%S)"
cp "$S" "$RESPALDO"
if command -v python3 >/dev/null 2>&1 && python3 -c 'import json' 2>/dev/null; then
  python3 - "$S" "$KIT/config/hooks.json" "$KIT" "$KIT/config/settings.json" "$OPUSPLAN" <<'PY'
import json, sys
p, hooks_json, kit, env_json, opusplan = sys.argv[1:6]
with open(p) as fh:
    s = json.load(fh)
# `model`: opusplan por defecto (decisión de Juan, 19-dic-2026) cuando no hay modelo fijado;
# un modelo que el usuario ya fijó se respeta. --opusplan fuerza opusplan; --sin-opusplan
# fija "opus" (volver a Opus siempre) y las instalaciones siguientes lo respetan.
if opusplan == "si":
    s["model"] = "opusplan"
elif opusplan == "no":
    if s.get("model") in (None, "opusplan"):
        s["model"] = "opus"
elif not s.get("model"):
    s["model"] = "opusplan"
# Variables de entorno de la política de mezcla (config/settings.json, sección "env").
s.setdefault("env", {}).update(json.load(open(env_json))["env"])
kit_hooks = json.loads(open(hooks_json).read().replace("__KIT__", kit))
hooks = s.setdefault("hooks", {})
for ev, entries in kit_hooks.items():
    # Quita versiones anteriores del kit y conserva los hooks propios del usuario
    keep = [e for e in hooks.get(ev, []) if "skills-optimizacion" not in json.dumps(e) and kit not in json.dumps(e)
            and ".claude/ganchos/trabajo-afuera.sh" not in json.dumps(e)]
    hooks[ev] = keep + entries
with open(p, "w") as fh:
    json.dump(s, fh, indent=2, ensure_ascii=False)
    fh.write("\n")
PY
elif command -v plutil >/dev/null 2>&1; then
  case "$OPUSPLAN" in
    si|"") plutil -extract model raw "$S" >/dev/null 2>&1 && [ "$OPUSPLAN" = "" ] || plutil -replace model -string opusplan "$S" ;;
    no) plutil -replace model -string opus "$S" ;;
  esac
  plutil -extract env raw "$S" >/dev/null 2>&1 || plutil -insert env -dictionary "$S"
  plutil -replace env.CLAUDE_CODE_SUBAGENT_MODEL -string haiku "$S"
  plutil -replace env.CLAUDE_AUTOCOMPACT_PCT_OVERRIDE -string 30 "$S"
  # Sin python3 no se pueden fusionar hooks: se reemplaza la sección completa
  plutil -replace hooks -json "$(sed "s#__KIT__#$KIT#g" "$KIT/config/hooks.json" | tr -d '\n')" "$S"
else
  echo "   No encontré python3 ni plutil. Agrega a mano en $S:"
  cat "$KIT/config/settings.json"
fi
case "$OPUSPLAN" in
  si) echo "   model: opusplan ACTIVADO (--opusplan)" ;;
  no) echo "   model: opus (--sin-opusplan; para volver a opusplan: ./install.sh --opusplan)" ;;
  *) echo "   model: opusplan por defecto si no había modelo fijado (volver a Opus: ./install.sh --sin-opusplan)" ;;
esac
echo "   Respaldo con fecha: $RESPALDO"
echo "   Respaldo del archivo anterior: $S.bak"

if [ "$SIN_AGENTE_MEDICION" = 1 ]; then
  echo "→ Medición semanal: omitida (--sin-medicion)"
elif [ "$(uname -s)" = "Darwin" ] && command -v python3 >/dev/null 2>&1; then
  echo "→ Medición semanal (LaunchAgent, domingos 21:00 → ~/Documents/Reportes-disco/)"
  LA_DIR="${KIT_LAUNCHAGENTS_DIR:-$HOME/Library/LaunchAgents}"
  LA_ETQ="co.ingenio.medir-semana"
  LA="$LA_DIR/$LA_ETQ.plist"
  mkdir -p "$LA_DIR"
  cat > "$LA" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>$LA_ETQ</string>
  <key>ProgramArguments</key>
  <array>
    <string>$(command -v python3)</string>
    <string>$KIT/herramientas/medir_semana.py</string>
  </array>
  <key>StartCalendarInterval</key>
  <dict><key>Weekday</key><integer>0</integer><key>Hour</key><integer>21</integer><key>Minute</key><integer>0</integer></dict>
  <key>EnvironmentVariables</key>
  <dict>
    <key>PATH</key>
    <string>/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin</string>
  </dict>
  <key>StandardOutPath</key>
  <string>/tmp/medir-semana.launchd.log</string>
  <key>StandardErrorPath</key>
  <string>/tmp/medir-semana.launchd.log</string>
</dict>
</plist>
PLIST
  if [ "${KIT_SIN_LAUNCHCTL:-0}" = 1 ]; then
    echo "   $LA (sin cargar: KIT_SIN_LAUNCHCTL=1)"
  else
    launchctl bootout "gui/$(id -u)/$LA_ETQ" >/dev/null 2>&1 || true
    if launchctl bootstrap "gui/$(id -u)" "$LA" 2>/dev/null; then
      echo "   cargado: $LA_ETQ (prueba ya: python3 $KIT/herramientas/medir_semana.py)"
    else
      echo "   Aviso: no pude cargar el LaunchAgent; queda el plist en $LA (launchctl bootstrap gui/$(id -u) $LA)"
    fi
  fi
fi

if [ "$SIN_CODEX" = 1 ]; then
  echo "→ Codex: omitido (--sin-codex)"
elif [ -d "${CODEX_HOME:-$HOME/.codex}" ] || command -v codex >/dev/null 2>&1; then
  echo "→ Codex (skills, agentes, reglas compartidas y hooks)"
  PY=""
  for c in python3.13 python3.12 python3.11 python3; do
    if command -v "$c" >/dev/null 2>&1 && "$c" -c 'import sys; sys.exit(sys.version_info < (3, 11))' 2>/dev/null; then PY="$c"; break; fi
  done
  if [ -z "$PY" ]; then
    echo "   Aviso: Codex necesita Python 3.11 o superior y no lo encontré; omito Codex. Luego: python3 $KIT/codex/install.py"
  else
    "$PY" "$KIT/codex/install.py" || echo "   Aviso: la instalación de Codex falló; Claude quedó configurado."
  fi
fi

echo
echo "Listo. Cierra y vuelve a abrir Claude Code para que tome la configuración."
