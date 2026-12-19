"""Pruebas de herramientas/medir_semana.py con transcripciones y registro inventados."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(RAIZ, "herramientas", "medir_semana.py")
AHORA = datetime(2026, 12, 20, 21, 0, tzinfo=timezone.utc)


def iso(minutos):
    return (AHORA - timedelta(minutes=minutos)).isoformat().replace("+00:00", "Z")


def asistente(minutos, rid, modelo, herramientas=(), salida=100, cache_lect=10000):
    return {"type": "assistant", "timestamp": iso(minutos), "requestId": rid,
            "message": {"id": rid, "model": modelo,
                        "usage": {"input_tokens": 10, "cache_creation_input_tokens": 1000, "cache_read_input_tokens": cache_lect, "output_tokens": salida},
                        "content": [{"type": "tool_use", "id": f"{rid}-{i}", "name": n, "input": {}} for i, n in enumerate(herramientas)]}}


def resultado(minutos, rid, n):
    return {"type": "user", "timestamp": iso(minutos),
            "message": {"content": [{"type": "tool_result", "tool_use_id": f"{rid}-{i}"} for i in range(n)]}}


def escribir(ruta, eventos):
    os.makedirs(os.path.dirname(ruta), exist_ok=True)
    with open(ruta, "w") as fh:
        for e in eventos:
            fh.write(json.dumps(e) + "\n")


class MedirSemana(unittest.TestCase):
    def setUp(self):
        self._t = tempfile.TemporaryDirectory()
        self.dir = self._t.name
        self.proy = os.path.join(self.dir, "projects")
        p = os.path.join(self.proy, "-Users-jj-Developer-EyA-erp-eya")
        ev = []
        for i in range(7):   # 7 Bash seguidos y luego un Read: una racha de 6 o más
            ev += [asistente(100 - i * 2, f"a{i}", "claude-opus-5-5", ["Bash"]), resultado(100 - i * 2 - 1, f"a{i}", 1)]
        ev += [asistente(80, "r1", "claude-opus-5-5", ["Read"]), resultado(79, "r1", 1)]
        ev += [asistente(60, "f1", "claude-fable-5-2", salida=50)]
        ev += [asistente(60 * 24 * 30, "viejo", "claude-opus-5-5")]   # fuera de la ventana
        escribir(os.path.join(p, "sesion1.jsonl"), ev)
        escribir(os.path.join(p, "sesion1", "subagents", "ag1.jsonl"),
                 [asistente(50, "s1", "claude-haiku-5-5", ["Bash", "Bash", "Bash", "Bash", "Bash", "Bash", "Bash"])])
        w = os.path.join(self.proy, "-Users-jj-Developer-EyA-erp-eya--claude-worktrees-algo-123456")
        escribir(os.path.join(w, "s2.jsonl"), [asistente(30, "w1", "claude-sonnet-5-5")])
        self.registro = os.path.join(self.dir, "registro.jsonl")
        with open(self.registro, "w") as fh:
            for nivel, tarea in (("nemotron", "1"), ("nemotron", "verif-1"), ("nemotron", "2"), ("haiku", "2"), ("nemotron", "3")):
                fh.write(json.dumps({"fecha": iso(40), "nivel": nivel, "tarea_id": tarea, "prompt_eval_count": 100, "eval_count": 10,
                                     **({"costo_usd": 0.5} if nivel == "haiku" else {})}) + "\n")

    def tearDown(self):
        self._t.cleanup()

    def correr(self, *extra, registro=None):
        r = subprocess.run([sys.executable, SCRIPT, "--hasta", "2026-12-21", "--proyectos", self.proy,
                            "--registro", registro or self.registro, "--stdout", *extra], capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout

    def test_reporte_completo(self):
        t = self.correr()
        for esperado in ("# Medición semanal", "## 1. Cupo por modelo", "Opus", "Fable", "Haiku", "Sonnet",
                         "EyA-erp-eya", "Rachas de 6 o más seguidas: **1**; la más larga, 7",
                         "Escalamientos: 1 de 4 (25 %)"):
            self.assertIn(esperado, t)
        self.assertNotIn("claude-worktrees", t)             # el worktree se suma a su proyecto
        self.assertIn("1 llamadas en el hilo principal, 0 en subagentes", t)   # solo Fable de esta semana

    def test_la_ventana_deja_fuera_lo_viejo(self):
        t = self.correr()
        # 8 de Opus + 1 de Fable + 1 de Sonnet + 1 de Haiku dentro; la de hace 30 días no cuenta
        self.assertIn("en 11 llamadas", t)
        self.assertEqual(self.correr("--dias", "1").count("Escalamientos"), 1)

    def test_subagentes_no_cuentan_en_rachas(self):
        self.assertIn("la más larga, 7", self.correr())     # no 14

    def test_sin_registro_ni_uso(self):
        t = self.correr(registro=os.path.join(self.dir, "no-existe.jsonl"))
        self.assertIn("No existe el registro", t)
        vacio = os.path.join(self.dir, "vacio")
        os.makedirs(vacio)
        r = subprocess.run([sys.executable, SCRIPT, "--hasta", "2026-12-21", "--proyectos", vacio, "--registro", "/no/existe", "--stdout"],
                           capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0)
        self.assertIn("Sin uso registrado", r.stdout)

    def test_escribe_archivo_en_la_carpeta_de_reportes(self):
        salida = os.path.join(self.dir, "Reportes-disco")
        r = subprocess.run([sys.executable, SCRIPT, "--hasta", "2026-12-21", "--proyectos", self.proy, "--registro", self.registro,
                            "--salida", salida], capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(os.listdir(salida), ["medicion-semanal-2026-12-20.md"])


if __name__ == "__main__":
    unittest.main()
