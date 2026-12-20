"""Pruebas del instalador en una carpeta de configuración temporal (no toca ~/.claude)."""
import json
import os
import shutil
import subprocess
import tempfile
import tomllib
import unittest

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class Instalador(unittest.TestCase):
    def setUp(self):
        self._t = tempfile.TemporaryDirectory()
        self.cfg = os.path.join(self._t.name, "claude")
        self.la = os.path.join(self._t.name, "LaunchAgents")
        os.makedirs(self.cfg)
        self.previo = {"model": "opus", "env": {"MIA": "1"}, "permissions": {"allow": ["Bash(ls)"]},
                       "hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "/otro/mio.sh"}]}]}}
        with open(os.path.join(self.cfg, "settings.json"), "w") as fh:
            json.dump(self.previo, fh)

    def tearDown(self):
        self._t.cleanup()

    def instalar(self, *args):
        env = dict(os.environ, CLAUDE_CONFIG_DIR=self.cfg, KIT_LAUNCHAGENTS_DIR=self.la, KIT_SIN_LAUNCHCTL="1")
        r = subprocess.run(["bash", os.path.join(RAIZ, "install.sh"), "--sin-codex", *args], capture_output=True, text=True, env=env, timeout=120)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        with open(os.path.join(self.cfg, "settings.json")) as fh:
            return json.load(fh)

    def test_env_hooks_y_respaldo(self):
        s = self.instalar()
        self.assertEqual(s["env"]["CLAUDE_CODE_SUBAGENT_MODEL"], "haiku")
        self.assertEqual(s["env"]["CLAUDE_AUTOCOMPACT_PCT_OVERRIDE"], "15")
        self.assertEqual(s["env"]["MIA"], "1")                       # no pisa lo del usuario
        self.assertEqual(s["permissions"], self.previo["permissions"])
        pre = json.dumps(s["hooks"]["PreToolUse"])
        for h in ("/otro/mio.sh", "bloquear-fable.py", "bloquear-esperas.py"):
            self.assertIn(h, pre)
        for ev in ("PostToolUse", "PostToolUseFailure"):
            self.assertIn("contar-bash.py", json.dumps(s["hooks"][ev]))
        respaldos = [f for f in os.listdir(self.cfg) if f.startswith("settings.json.bak-")]
        self.assertEqual(len(respaldos), 1)
        with open(os.path.join(self.cfg, respaldos[0])) as fh:
            self.assertEqual(json.load(fh), self.previo)

    def test_opusplan_por_defecto_si_no_hay_modelo_fijado(self):
        ruta = os.path.join(self.cfg, "settings.json")
        with open(ruta) as fh:
            s = json.load(fh)
        del s["model"]
        with open(ruta, "w") as fh:
            json.dump(s, fh)
        self.assertEqual(self.instalar()["model"], "opusplan")
        self.assertEqual(self.instalar()["model"], "opusplan")        # idempotente

    def test_modelo_fijado_por_el_usuario_se_respeta_y_opusplan_se_puede_forzar(self):
        self.assertEqual(self.instalar()["model"], "opus")
        self.assertEqual(self.instalar("--opusplan")["model"], "opusplan")

    def test_sin_opusplan_vuelve_a_opus_y_es_duradero(self):
        self.assertEqual(self.instalar("--opusplan")["model"], "opusplan")
        self.assertEqual(self.instalar("--sin-opusplan")["model"], "opus")
        self.assertEqual(self.instalar()["model"], "opus")            # la instalación normal no lo revierte

    def test_sin_opusplan_no_pisa_otro_modelo(self):
        ruta = os.path.join(self.cfg, "settings.json")
        with open(ruta) as fh:
            s = json.load(fh)
        s["model"] = "sonnet"
        with open(ruta, "w") as fh:
            json.dump(s, fh)
        self.assertEqual(self.instalar("--sin-opusplan")["model"], "sonnet")

    def test_idempotente(self):
        a = self.instalar()
        b = self.instalar()
        self.assertEqual(json.dumps(a["hooks"], sort_keys=True), json.dumps(b["hooks"], sort_keys=True))
        self.assertEqual(len(b["hooks"]["PreToolUse"]), len(a["hooks"]["PreToolUse"]))

    def test_launchagent(self):
        self.instalar()
        plist = os.path.join(self.la, "co.ingenio.medir-semana.plist")
        self.assertTrue(os.path.exists(plist))
        with open(plist) as fh:
            texto = fh.read()
        self.assertIn("herramientas/medir_semana.py", texto)
        self.assertIn("<key>Weekday</key><integer>0</integer>", texto)
        if shutil.which("plutil"):
            self.assertEqual(subprocess.run(["plutil", "-lint", plist], capture_output=True).returncode, 0)

    def test_sin_medicion(self):
        self.instalar("--sin-medicion")
        self.assertFalse(os.path.exists(self.la))


class InstaladorCodex(unittest.TestCase):
    def setUp(self):
        self._t = tempfile.TemporaryDirectory()
        self.home = self._t.name
        self.codex = os.path.join(self.home, ".codex")
        os.makedirs(self.codex)
        self.config = os.path.join(self.codex, "config.toml")

    def tearDown(self):
        self._t.cleanup()

    def instalar(self, *args):
        r = subprocess.run(["python3", os.path.join(RAIZ, "codex", "install.py"),
                            "--home", self.home, *args], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return r

    def leer(self):
        with open(self.config, "rb") as fh:
            return tomllib.load(fh)

    def test_registro_preservacion_idempotencia_y_respaldo(self):
        previo = ('model = "gpt-6"\n[mcp_servers.node_repl]\ncommand = "node"\n'
                  '[mcp_servers.node_repl.env]\nOTRA = "valor"\n'
                  '[mcp_servers.computer-use]\ncommand = "cua"\n')
        with open(self.config, "w") as fh:
            fh.write(previo)
        self.instalar()
        data = self.leer()
        local = data["mcp_servers"]["local"]
        self.assertEqual(local["command"], "python3")
        self.assertEqual(local["args"], [os.path.join(RAIZ, "skills", "llm-local", "scripts", "servidor_mcp.py")])
        self.assertEqual(local["env"], {"LOCAL_CLASIFICAR_MODELO": "nemotron-intenciones:int8"})
        self.assertEqual(data["mcp_servers"]["node_repl"]["env"]["OTRA"], "valor")
        self.assertEqual(data["mcp_servers"]["computer-use"]["command"], "cua")
        backups = os.path.join(self.codex, "backups", "eficiencia-codex")
        dirs = os.listdir(backups)
        self.assertEqual(len(dirs), 1)
        with open(os.path.join(backups, dirs[0], "codex", "config.toml")) as fh:
            self.assertEqual(fh.read(), previo)
        with open(self.config) as fh:
            first = fh.read()
        self.instalar()
        with open(self.config) as fh:
            self.assertEqual(fh.read(), first)
        self.assertEqual(os.listdir(backups), dirs)

    def test_args_multilinea_correctos_y_final_sin_salto(self):
        script = os.path.join(RAIZ, "skills", "llm-local", "scripts", "servidor_mcp.py")
        with open(self.config, "w") as fh:
            fh.write('[mcp_servers.local]\ncommand = "python3"\nargs = [\n  "' + script + '",\n]')
        self.instalar()
        self.assertEqual(self.leer()["mcp_servers"]["local"]["args"], [script])
        with open(self.config) as fh:
            first = fh.read()
        self.instalar()
        with open(self.config) as fh:
            self.assertEqual(fh.read(), first)

    def test_tabla_vacia_final_sin_salto_y_env_ajena(self):
        with open(self.config, "w") as fh:
            fh.write('[agents]\n[mcp_servers.local]\ncommand = "otro"\n'
                     'args = ["viejo"]\n[mcp_servers.local.env]\nOTRA = "conservar"')
        self.instalar()
        data = self.leer()
        self.assertEqual(data["mcp_servers"]["local"]["command"], "python3")
        self.assertEqual(data["mcp_servers"]["local"]["env"]["OTRA"], "conservar")
        self.assertTrue(data["agents"]["enabled"])

    def test_agentes_vacios_al_final_sin_salto(self):
        with open(self.config, "w") as fh:
            fh.write("[agents]")
        self.instalar()
        self.assertTrue(self.leer()["agents"]["enabled"])


if __name__ == "__main__":
    unittest.main()
