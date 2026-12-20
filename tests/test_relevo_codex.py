"""Relevo con Codex y cupos ficticios; jamás invoca el binario real."""
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
from unittest import mock
import unittest
import uuid

RAIZ = os.path.dirname(os.path.dirname(__file__))
HERRAMIENTAS = os.path.join(RAIZ, "herramientas")
sys.path.insert(0, HERRAMIENTAS)
spec = importlib.util.spec_from_file_location("relevo_codex", os.path.join(HERRAMIENTAS, "relevo_codex.py"))
relevo = importlib.util.module_from_spec(spec)
spec.loader.exec_module(relevo)

FAKE = '''#!/usr/bin/env python3
import json, os, sys, time
args = sys.argv[1:]
with open(os.environ["FAKE_LOG"], "a") as f:
    f.write(json.dumps({"args": args, "activo": os.environ.get("CUPOS_RELEVO_ACTIVO"),
                        "prompt": sys.stdin.read(), "inicio": time.monotonic()}) + "\\n")
if os.environ.get("FAKE_FAIL") == "1":
    sys.exit(4)
with open(args[args.index("-o") + 1], "w") as f:
    f.write("terminado")
print(json.dumps({"type": "thread.started", "thread_id": os.environ["FAKE_THREAD"]}), flush=True)
if os.environ.get("FAKE_DELAY"):
    time.sleep(float(os.environ["FAKE_DELAY"]))
if os.environ.get("FAKE_FAIL_AFTER") == "1":
    sys.exit(4)
with open(os.environ["FAKE_LOG"], "a") as f:
    f.write(json.dumps({"fin": time.monotonic()}) + "\\n")
print(json.dumps({"type": "turn.completed", "usage": {"input_tokens": 4,
      "cached_input_tokens": 0, "output_tokens": 2}}), flush=True)
'''

CUPOS = '''import os
def _dir_estado(): return os.environ["CUPOS_DIR"]
def costo_estimado(modelo): return 1
def disponible(proveedor, costo): return os.environ.get("FAKE_CUPO") != "0"
def leer(proveedor): return {"conocido": False}
def avisar(*args): pass
'''


class RelevoTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        previo = dict(os.environ)
        self.addCleanup(lambda: (os.environ.clear(), os.environ.update(previo)))
        # Espera la terminación real del proceso de prueba antes de limpiar el directorio.
        popen = subprocess.Popen
        def lanzar(*args, **kwargs):
            proceso = popen(*args, **kwargs)
            if "--worker" in args[0]:
                self.addCleanup(proceso.wait, timeout=10)
            return proceso
        parche = mock.patch.object(subprocess, "Popen", side_effect=lanzar)
        parche.start()
        self.addCleanup(parche.stop)
        d = self.tmp.name
        self.bin = os.path.join(d, "codex-falso")
        with open(self.bin, "w") as f:
            f.write(FAKE)
        os.chmod(self.bin, 0o700)
        cupos = os.path.join(d, "cupos.py")
        with open(cupos, "w") as f:
            f.write(CUPOS)
        os.environ.update(CUPOS_PY=cupos, CUPOS_DIR=os.path.join(d, "estado"),
                          CODEX_DELEGAR_BIN=self.bin, CODEX_DELEGAR_REGISTRO=os.path.join(d, "registro"),
                          CUPOS_SIN_AVISOS="1", FAKE_THREAD=str(uuid.uuid4()),
                          FAKE_LOG=os.path.join(d, "llamadas"))
        self.repo = os.path.realpath(os.path.join(d, "repo"))
        os.mkdir(self.repo)
        subprocess.run(["git", "init", "-q", "-b", "codex/prueba", self.repo], check=True)
        self.clave = "a" * 64

    def test_lanzar_persistente_y_deduplicar(self):
        uno = relevo.lanzar(self.repo, "Revisa archivo público", self.clave, escribir=True)
        self.assertEqual(uno["estado"], "lanzado")
        self.assertEqual(uno["thread_id"], os.environ["FAKE_THREAD"])
        dos = relevo.lanzar(self.repo, "Revisa archivo público", self.clave, escribir=True)
        self.assertIn(dos["estado"], ("lanzado", "completado"))
        with open(os.environ["FAKE_LOG"]) as f:
            llamadas = [json.loads(x) for x in f]
        llamadas = [x for x in llamadas if "args" in x]
        self.assertEqual(len(llamadas), 1)
        self.assertEqual(llamadas[0]["activo"], "1")
        self.assertIn("workspace-write", llamadas[0]["args"])
        self.assertNotIn("--ephemeral", llamadas[0]["args"])
        self.assertEqual(os.stat(os.path.dirname(uno["ruta"])).st_mode & 0o777, 0o700)
        self.assertEqual(os.stat(uno["ruta"]).st_mode & 0o777, 0o600)
        with open(uno["ruta"]) as f:
            self.assertNotIn("Revisa archivo", f.read())

    def test_esperar_y_reanudar_misma_conversacion(self):
        uno = relevo.lanzar(self.repo, "Revisa archivo público", self.clave, sesion="sesion-1")
        final = relevo.esperar(uno["ruta"], 20)
        self.assertEqual(final["estado"], "completado")
        self.assertEqual(final["respuesta"], "terminado")
        self.assertEqual([x["clave"] for x in relevo.pendientes("sesion-1")], [self.clave])
        relevo.entregado("sesion-1", self.clave)
        self.assertEqual(relevo.pendientes("sesion-1"), [])
        dos = relevo.lanzar(self.repo, "Ahora el otro archivo", "b" * 64, sesion="sesion-1")
        relevo.esperar(dos["ruta"], 20)
        with open(os.environ["FAKE_LOG"]) as f:
            llamadas = [json.loads(x)["args"] for x in f if '"args"' in x]
        self.assertNotIn("resume", llamadas[0])
        self.assertEqual(llamadas[1][:2], ["exec", "resume"])
        self.assertIn(os.environ["FAKE_THREAD"], llamadas[1])

    def test_main_solo_lectura_y_vedados(self):
        subprocess.run(["git", "-C", self.repo, "checkout", "-q", "-b", "main"], check=True)
        r = relevo.lanzar(self.repo, "Analiza", self.clave, escribir=True)
        self.assertEqual(r["estado"], "lanzado")
        with open(os.environ["FAKE_LOG"]) as f:
            args = json.loads(f.readline())["args"]
        self.assertIn("read-only", args)
        self.assertEqual(relevo.lanzar(self.repo, "Usa SSH", "b" * 64)["estado"], "omitido")
        self.assertEqual(relevo.lanzar(self.repo, "Haz git push a main", "d" * 64)["estado"], "omitido")
        with open(os.path.join(self.repo, ".sin-codex"), "w"):
            pass
        self.assertEqual(relevo.lanzar(self.repo, "Analiza", "c" * 64)["estado"], "omitido")

    def test_fallo_y_cupo(self):
        os.environ["FAKE_CUPO"] = "0"
        self.assertEqual(relevo.lanzar(self.repo, "Analiza", self.clave)["motivo"], "sin_cupo")
        os.environ["FAKE_CUPO"] = "1"
        os.environ["FAKE_FAIL"] = "1"
        r = relevo.lanzar(self.repo, "Analiza", self.clave)
        self.assertEqual(r["estado"], "error")
        self.assertNotIn("thread_id", r)

    def test_checkout_serie_y_mismo_turno(self):
        os.environ["FAKE_DELAY"] = "0.4"
        primero = relevo.lanzar(self.repo, "Analiza", self.clave)
        self.assertEqual(primero["estado"], "lanzado")
        segundo = relevo.lanzar(self.repo, "Analiza otro archivo", "b" * 64)
        self.assertEqual(segundo["estado"], "lanzado")
        with open(os.environ["FAKE_LOG"]) as f:
            eventos = [json.loads(x) for x in f]
        self.assertEqual(len([x for x in eventos if "inicio" in x]), 2)
        self.assertGreaterEqual(eventos[2]["inicio"], eventos[1]["fin"])
        repetido = relevo.lanzar(self.repo, "Analiza", self.clave)
        self.assertIn(repetido["estado"], ("lanzado", "completado"))

    def test_hilo_fallido_no_se_reintenta(self):
        os.environ["FAKE_FAIL_AFTER"] = "1"
        primero = relevo.lanzar(self.repo, "Analiza", self.clave)
        self.assertEqual(primero["estado"], "lanzado")
        repetido = relevo.lanzar(self.repo, "Analiza", self.clave)
        self.assertIn(repetido["estado"], ("lanzado", "error"))
        self.assertEqual(repetido["thread_id"], primero["thread_id"])
        with open(os.environ["FAKE_LOG"]) as f:
            self.assertEqual(sum("args" in json.loads(x) for x in f), 1)


if __name__ == "__main__":
    unittest.main()
