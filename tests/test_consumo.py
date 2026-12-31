"""Pruebas de hooks/consumo.py: lectura real del cupo, pedido de lectura y aviso de etapas."""
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HOOK = os.path.join(RAIZ, "hooks", "consumo.py")
USO = "mcp__ccd_session_mgmt__get_usage"


class Consumo(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = self.tmp.name
        self.env = dict(os.environ, CUPOS_DIR=self.d, CLAUDE_CONFIG_DIR=os.path.join(self.d, "cfg"),
                        CLAUDE_CODE_ENTRYPOINT="claude-desktop", CUPOS_SIN_AVISOS="1")
        self.env.pop("CUPOS_PY", None)

    def tearDown(self):
        self.tmp.cleanup()

    def correr(self, entrada, **env):
        r = subprocess.run([sys.executable, HOOK], input=json.dumps(entrada), text=True, capture_output=True,
                           env=dict(self.env, **env))
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        return json.loads(r.stdout)["hookSpecificOutput"]["additionalContext"] if r.stdout else ""

    def uso(self, pct=54, status="ok"):
        plan = {"status": status, "windows": [
            {"label": "Weekly · all models", "percentUsed": pct, "resetsAt": "2027-01-02T06:00:00.000Z"},
            {"label": "Weekly · Fable", "percentUsed": 99, "resetsAt": "2027-01-02T06:00:00.000Z"}]}
        return [{"type": "text", "text": json.dumps({"plan": plan}, ensure_ascii=False)}]

    def leer(self):
        with open(os.path.join(self.d, "claude.json")) as fh:
            return json.load(fh)

    def test_guarda_la_cifra_real_y_cupos_la_lee(self):
        for respuesta in (self.uso(), {"content": self.uso()}, self.uso()[0]["text"]):
            self.correr({"hook_event_name": "PostToolUse", "tool_name": USO, "tool_response": respuesta})
            d = self.leer()
            self.assertEqual(d["rate_limits"], {"seven_day": {"used_percentage": 54, "resets_at": 1798869600}})
            os.unlink(os.path.join(self.d, "claude.json"))
        self.correr({"hook_event_name": "PostToolUse", "tool_name": USO, "tool_response": self.uso(61)})
        r = subprocess.run([sys.executable, os.path.join(RAIZ, "herramientas", "cupos.py"), "estado", "--json"],
                           text=True, capture_output=True, env=dict(self.env, CUPOS_CODEX_SESSIONS=self.d))
        self.assertEqual(json.loads(r.stdout)["proveedores"]["claude"]["lectura"]["ventanas"]["sem"]["usado"], 61)

    def test_no_pisa_el_dato_bueno_con_uno_ilegible(self):
        self.correr({"hook_event_name": "PostToolUse", "tool_name": USO, "tool_response": self.uso()})
        self.correr({"hook_event_name": "PostToolUse", "tool_name": USO, "tool_response": self.uso(0, "unavailable")})
        self.assertEqual(self.leer()["rate_limits"]["seven_day"]["used_percentage"], 54)

    def test_pide_lectura_una_vez_y_solo_si_es_vieja(self):
        e = {"hook_event_name": "UserPromptSubmit", "prompt": "hola", "session_id": "s"}
        self.assertEqual(self.correr(e, CLAUDE_CODE_ENTRYPOINT="cli"), "")
        self.assertIn(USO, self.correr(e))
        self.assertEqual(self.correr(e), "")
        os.unlink(os.path.join(self.d, "lectura-pedida.json"))
        self.correr({"hook_event_name": "PostToolUse", "tool_name": USO, "tool_response": self.uso()})
        self.assertEqual(self.correr(e), "")

    def transcripcion(self, *horas, trigger="auto"):
        ruta = os.path.join(self.d, "t.jsonl")
        with open(ruta, "w") as fh:
            for i, h in enumerate(horas):
                t = (datetime.now(timezone.utc) + timedelta(hours=h)).isoformat().replace("+00:00", "Z")
                fh.write(json.dumps({"type": "system", "uuid": str(i), "timestamp": t,
                                     "compactMetadata": {"trigger": trigger}}) + "\n")
        return {"hook_event_name": "SessionStart", "source": "compact", "transcript_path": ruta}

    def test_aviso_de_etapa(self):
        self.assertIn("compactó 1 vez.", self.correr(self.transcripcion(1)))
        self.assertIn("TRASPASO.md", self.correr(self.transcripcion(1, 2)))
        self.assertEqual(self.correr(self.transcripcion(1, trigger="manual")), "")
        self.assertEqual(self.correr(dict(self.transcripcion(1), source="startup")), "")

    @unittest.skipUnless(sys.platform == "darwin", "la fecha de creación del archivo solo está en macOS")
    def test_una_bifurcacion_no_hereda_la_cuenta(self):
        self.assertIn("compactó 1 vez.", self.correr(self.transcripcion(-5, -4, -3, 1)))

    def test_entrada_rota_no_rompe_la_sesion(self):
        r = subprocess.run([sys.executable, HOOK], input="{{{", text=True, capture_output=True, env=self.env)
        self.assertEqual((r.returncode, r.stdout), (0, ""))


if __name__ == "__main__":
    unittest.main()
