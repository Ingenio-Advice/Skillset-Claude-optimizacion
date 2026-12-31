"""Pruebas de hooks/conector-encargo.py: ElevenLabs se apaga tras 1 h sin uso."""
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HOOK = os.path.join(RAIZ, "hooks", "conector-encargo.py")
INTERRUPTOR = "mcp__ccd_connectors__set_session_connector_enabled"
VOZ = "mcp__fbeb5476-cfcf-4449-bb09-abdf97681ec0__creative_generate_speech"


class Conector(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ruta = os.path.join(self.tmp.name, "conector-elevenlabs.json")
        self.env = dict(os.environ, CUPOS_DIR=self.tmp.name, CLAUDE_CONFIG_DIR=os.path.join(self.tmp.name, "cfg"),
                        CLAUDE_CODE_ENTRYPOINT="claude-desktop")

    def correr(self, entrada, **env):
        r = subprocess.run([sys.executable, HOOK], input=json.dumps(entrada), text=True, capture_output=True,
                           env=dict(self.env, **env))
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        return r.stdout

    def usar(self, herramienta, **datos):
        self.correr({"hook_event_name": "PostToolUse", "tool_name": herramienta, "tool_input": datos})

    def mensaje(self, **env):
        return self.correr({"hook_event_name": "UserPromptSubmit", "prompt": "hola"}, **env)

    def envejecer(self, seg):
        with open(self.ruta) as fh:
            d = json.load(fh)
        d["ultimo"] = int(time.time()) - seg
        with open(self.ruta, "w") as fh:
            json.dump(d, fh)

    def test_sin_estado_calla(self):
        self.assertEqual(self.mensaje(), "")

    def test_pide_apagar_tras_una_hora_y_una_sola_vez(self):
        self.usar(INTERRUPTOR, connector="Elevenlabs MCP", enabled=True)
        self.assertEqual(self.mensaje(), "")
        self.envejecer(3500)
        self.assertEqual(self.mensaje(), "")
        self.envejecer(3700)
        self.assertIn(INTERRUPTOR, self.mensaje())
        self.assertEqual(self.mensaje(), "")

    def test_usarlo_reinicia_la_hora(self):
        self.usar(VOZ, text="hola")
        self.envejecer(3700)
        self.usar(VOZ, text="otra")
        self.assertEqual(self.mensaje(), "")

    def test_apagado_calla(self):
        self.usar(VOZ, text="hola")
        self.usar(INTERRUPTOR, connector="fbeb5476-cfcf-4449-bb09-abdf97681ec0", enabled=False)
        self.envejecer(9000)
        self.assertEqual(self.mensaje(), "")

    def test_otro_conector_no_cuenta(self):
        self.usar(INTERRUPTOR, connector="Spotify", enabled=True)
        self.assertFalse(os.path.exists(self.ruta))

    def test_fuera_de_la_app_o_con_interruptor_calla(self):
        self.usar(VOZ, text="hola")
        self.envejecer(3700)
        self.assertEqual(self.mensaje(CLAUDE_CODE_ENTRYPOINT="cli"), "")
        os.makedirs(os.path.join(self.tmp.name, "cfg", "apagar-hooks"))
        open(os.path.join(self.tmp.name, "cfg", "apagar-hooks", "conector-encargo"), "w").close()
        self.assertEqual(self.mensaje(), "")


if __name__ == "__main__":
    unittest.main()
