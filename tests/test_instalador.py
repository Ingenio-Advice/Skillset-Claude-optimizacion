"""Pruebas del instalador en una carpeta de configuración temporal (no toca ~/.claude)."""
import json
import os
import shutil
import subprocess
import tempfile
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

    def test_model_no_se_toca_por_defecto_y_opusplan_es_interruptor(self):
        self.assertEqual(self.instalar()["model"], "opus")
        self.assertEqual(self.instalar("--opusplan")["model"], "opusplan")
        self.assertNotIn("model", self.instalar("--sin-opusplan"))

    def test_sin_opusplan_no_quita_otro_modelo(self):
        self.assertEqual(self.instalar("--sin-opusplan")["model"], "opus")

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


if __name__ == "__main__":
    unittest.main()
