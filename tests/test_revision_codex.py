"""Pruebas de herramientas/revision_codex.py con un `codex` falso en PATH y cupos sintéticos: no gastan cupo."""
import importlib.util
import json
import os
import stat
import subprocess
import tempfile
import time
import unittest

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(RAIZ, "herramientas", "revision_codex.py")

spec = importlib.util.spec_from_file_location("revision_codex", SCRIPT)
rc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rc)

CODEX_FALSO = r'''#!/usr/bin/env python3
import json, os, sys
argv = sys.argv[1:]
with open(os.environ["FALSO_ARGV"], "a") as fh:
    fh.write(json.dumps(argv) + "\n")
if os.environ.get("FALSO_FALLA"):
    sys.stderr.write("error: algo falló\n")
    sys.exit(3)
salida = argv[argv.index("-o") + 1]
with open(salida, "w") as fh:
    fh.write(os.environ.get("FALSO_MENSAJE", "[P1] Falta validar la entrada — a.py:3\nDetalle largo.\n"))
print(json.dumps({"type": "thread.started", "thread_id": "x"}))
if os.environ.get("FALSO_FINDINGS"):
    print(json.dumps({"type": "item.completed", "item": {"review_output": {"findings": json.loads(os.environ["FALSO_FINDINGS"])}}}))
if os.environ.get("FALSO_SUBHILO"):
    cwd = argv[argv.index("-C") + 1]
    carpeta = os.path.join(os.environ["CUPOS_CODEX_SESSIONS"], "2026", "12", "20")
    os.makedirs(carpeta, exist_ok=True)
    with open(os.path.join(carpeta, "rollout-2026-12-20T09-00-00-review.jsonl"), "w") as fh:
        fh.write(json.dumps({"type": "session_meta", "payload": {"cwd": cwd, "source": {"subagent": "review"}}}) + "\n")
        fh.write(json.dumps({"type": "event_msg", "payload": {"type": "token_count", "info": {"total_token_usage": {
            "input_tokens": 50000, "cached_input_tokens": 30000, "output_tokens": 700,
            "reasoning_output_tokens": 50}}}}) + "\n")
    print(json.dumps({"type": "turn.completed"}))
else:
    print(json.dumps({"type": "turn.completed", "usage": {"input_tokens": 20000, "cached_input_tokens": 8000,
                      "output_tokens": 900, "reasoning_output_tokens": 300}}))
'''


def _git(d, *args):
    subprocess.run(["git", "-C", d, *args], check=True, capture_output=True,
                   env={**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
                        "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"})


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = self.tmp.name
        self.env_previo = dict(os.environ)
        bin_dir = os.path.join(d, "bin")
        os.makedirs(bin_dir)
        falso = os.path.join(bin_dir, "codex")
        with open(falso, "w") as fh:
            fh.write(CODEX_FALSO)
        os.chmod(falso, os.stat(falso).st_mode | stat.S_IEXEC)
        for var in ("REVISION_CODEX_BIN", "CUPOS_CODEX_BIN", "LOCAL_CODEX_BIN", "CUPOS_PY",
                    "FALSO_FALLA", "FALSO_FINDINGS", "FALSO_MENSAJE", "FALSO_SUBHILO"):
            os.environ.pop(var, None)
        os.environ.update({
            "PATH": bin_dir + os.pathsep + os.environ["PATH"],
            "FALSO_ARGV": os.path.join(d, "argv.jsonl"),
            "CUPOS_DIR": os.path.join(d, "estado"),
            "CUPOS_CODEX_SESSIONS": os.path.join(d, "sessions"),
            "CUPOS_REGISTRO": os.path.join(d, "registro.jsonl"),
            "CUPOS_SIN_AVISOS": "1",
            "CUPOS_SIN_APPSERVER": "1",
        })
        self.repo = os.path.join(d, "repo")
        os.makedirs(self.repo)
        _git(self.repo, "init", "-q", "-b", "main")
        self.escribir("a.py", "x = 1\n")
        _git(self.repo, "add", "-A")
        _git(self.repo, "commit", "-q", "-m", "base")
        _git(self.repo, "checkout", "-q", "-b", "claude/prueba")
        self.escribir("a.py", "x = 2\n")
        _git(self.repo, "commit", "-qam", "cambio")
        self.lineas = []

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self.env_previo)
        self.tmp.cleanup()

    def escribir(self, nombre, texto):
        ruta = os.path.join(self.repo, nombre)
        os.makedirs(os.path.dirname(ruta), exist_ok=True)
        with open(ruta, "w") as fh:
            fh.write(texto)

    def rollout(self, usado):
        carpeta = os.path.join(os.environ["CUPOS_CODEX_SESSIONS"], "2026", "12", "20")
        os.makedirs(carpeta, exist_ok=True)
        ev = {"timestamp": "2026-12-20T08:00:00Z", "type": "event_msg", "payload": {
            "type": "token_count", "info": None, "rate_limits": {
                "limit_id": "codex", "primary": {"used_percent": usado, "window_minutes": 10080,
                                                 "resets_at": int(time.time()) + 86400},
                "secondary": None, "plan_type": "prolite"}}}
        with open(os.path.join(carpeta, "rollout-2026-12-20T08-00-00-x.jsonl"), "w") as fh:
            fh.write(json.dumps({"type": "session_meta", "payload": {}}) + "\n" + json.dumps(ev) + "\n")

    def llamadas(self):
        ruta = os.environ["FALSO_ARGV"]
        if not os.path.exists(ruta):
            return []
        with open(ruta) as fh:
            return [json.loads(x) for x in fh if x.strip()]

    def registro(self):
        ruta = os.environ["CUPOS_REGISTRO"]
        if not os.path.exists(ruta):
            return []
        with open(ruta) as fh:
            return [json.loads(x) for x in fh if x.strip()]

    def revisar(self, **kw):
        return rc.revisar(self.repo, salida=self.lineas.append, **kw)


class Revision(Base):
    def test_revisa_en_solo_lectura_y_registra_tokens_y_cupo(self):
        self.rollout(12)
        codigo, fila = self.revisar()
        self.assertEqual(codigo, 0)
        argv = self.llamadas()[0]
        self.assertEqual(argv[:4], ["exec", "-s", "read-only", "-C"])
        self.assertIn("review", argv)
        self.assertEqual(argv[argv.index("-m") + 1], "gpt-6.1-terra")
        self.assertIn('model_reasoning_effort="medium"', argv)
        self.assertEqual(argv[argv.index("--base") + 1], "main")
        for mala in rc.PROHIBIDAS:
            self.assertFalse(any(mala in x for x in argv), mala)
        reg = self.registro()[-1]
        self.assertEqual(reg["tipo"], "codex_review")
        self.assertEqual(reg["prompt_eval_count"], 20000)
        self.assertEqual(reg["eval_count"], 900)
        self.assertEqual(reg["cupo_antes"], 12)
        self.assertEqual(reg["hallazgos"], 1)
        self.assertGreater(reg["creditos"], 0)
        self.assertIn("1 hallazgos", self.lineas[0])
        self.assertIn("[P1] Falta validar la entrada", self.lineas[1])

    def test_hallazgos_estructurados_del_json(self):
        os.environ["FALSO_FINDINGS"] = json.dumps([{
            "title": "[P2] Fuga de archivo", "priority": 2,
            "code_location": {"absolute_file_path": os.path.realpath(self.repo) + "/a.py",
                              "line_range": {"start": 7, "end": 9}}}])
        codigo, fila = self.revisar()
        self.assertEqual(fila["hallazgos"], 1)
        self.assertEqual(self.lineas[1].strip(), "[P2] Fuga de archivo — a.py:7")

    def test_sol_medium_usa_su_modelo(self):
        self.revisar(nivel="sol-medium")
        argv = self.llamadas()[0]
        self.assertEqual(argv[argv.index("-m") + 1], "gpt-6.2-sol")

    def test_falla_de_codex_queda_registrada(self):
        os.environ["FALSO_FALLA"] = "1"
        codigo, fila = self.revisar()
        self.assertEqual(codigo, 1)
        self.assertEqual(self.registro()[-1]["resultado"], "error")
        self.assertIn("algo falló", self.lineas[-1])

    def test_salida_larga_se_recorta(self):
        os.environ["FALSO_MENSAJE"] = "\n".join("línea %d" % i for i in range(40))
        self.revisar()
        self.assertLessEqual(len(self.lineas), 1 + rc.MAX_LINEAS + 1)
        self.assertIn("más", self.lineas[-1])


class Negativas(Base):
    def test_repo_privado_no_llama_a_codex(self):
        self.escribir(rc.MARCA_PRIVADO, "")
        codigo, fila = self.revisar()
        self.assertEqual(codigo, 0)
        self.assertEqual(self.llamadas(), [])
        self.assertEqual(fila["resultado"], "privado")
        self.assertIn("repo privado", self.lineas[0])

    def test_codex_apagado_sigue_sin_codex(self):
        rc.cargar_cupos().apagar("codex", "prueba")
        codigo, fila = self.revisar()
        self.assertEqual(codigo, 0)
        self.assertEqual(self.llamadas(), [])
        self.assertEqual(fila["resultado"], "sin_cupo")
        self.assertEqual(len(self.lineas), 1)

    def test_cupo_casi_lleno_sigue_sin_codex(self):
        self.rollout(99)
        self.revisar()
        self.assertEqual(self.llamadas(), [])

    def test_diff_con_secretos_no_va_a_codex(self):
        self.escribir(".env", "CLAVE=1\n")
        _git(self.repo, "add", "-f", ".env")
        _git(self.repo, "commit", "-qm", "env")
        codigo, fila = self.revisar()
        self.assertEqual(self.llamadas(), [])
        self.assertEqual(fila["resultado"], "secretos")

    def test_sin_cambios_no_llama(self):
        _git(self.repo, "checkout", "-q", "main")
        self.revisar()
        self.assertEqual(self.llamadas(), [])
        self.assertIn("sin cambios", self.lineas[0])

    def test_lee_tokens_del_subhilo_de_review(self):
        os.environ["FALSO_SUBHILO"] = "1"
        codigo, fila = self.revisar()
        self.assertEqual(codigo, 0)
        reg = self.registro()[-1]
        self.assertEqual(reg["prompt_eval_count"], 50000)
        self.assertEqual(reg["eval_count"], 700)

    def test_secreto_renombrado_no_sale(self):
        _git(self.repo, "checkout", "-q", "main")
        self.escribir(".env", "CLAVE=x\n")
        _git(self.repo, "add", "-A")
        _git(self.repo, "commit", "-qm", "env")
        _git(self.repo, "checkout", "-q", "-b", "claude/renombra")
        _git(self.repo, "mv", ".env", "notas.txt")
        _git(self.repo, "commit", "-qm", "renombra")
        codigo, fila = self.revisar()
        self.assertEqual(self.llamadas(), [])
        self.assertEqual(fila["resultado"], "secretos")

    def test_avisa_cambios_sin_commit(self):
        self.escribir("b.py", "y = 1\n")
        codigo, _ = self.revisar()
        self.assertEqual(codigo, 0)
        self.assertTrue(any("sin commit" in x for x in self.lineas), self.lineas)

    def test_bandera_prohibida_aborta(self):
        with self.assertRaises(RuntimeError):
            rc.comando("codex", "/r", "--dangerously-bypass-approvals-and-sandbox", "low", "main", "/tmp/x")


class Piezas(unittest.TestCase):
    def test_secretos(self):
        self.assertEqual(rc.secretos([".env", "a/.env.local", "k.pem", "credentials.json", ".env.example",
                                      "docs/secretos.md", "src/app.py"]),
                         [".env", "a/.env.local", "k.pem", "credentials.json"])

    def test_costo(self):
        usd, creditos = rc.costo_codex({"entrada": 1_000_000, "cache": 0, "salida": 0, "razonamiento": 0},
                                       "gpt-6.1-terra")
        self.assertEqual((usd, creditos), (1.0, 25.0))


if __name__ == "__main__":
    unittest.main()
