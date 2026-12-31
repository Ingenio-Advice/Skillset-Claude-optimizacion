"""Pruebas de nube/remoto (cliente de la nube): qué se rechaza antes de enviar y qué se envía.

Un repo git temporal hace de GitHub (origin). HOME es temporal, así que nunca toma la ruta del Mac
(remoto.sh por SSH), y REMOTO_ESPERA_MAX_SEG=0 corta la espera del resultado.
"""
import json
import os
import subprocess
import tempfile
import unittest

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REMOTO = os.path.join(RAIZ, "nube", "remoto")
CON_CASO = '[[ "$CASO" =~ $RE_CASO ]] || fallar "caso no válido"\n'


class RemotoNube(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.entorno = {
            "PATH": os.environ["PATH"], "HOME": tmp.name, "LC_ALL": os.environ.get("LC_ALL", "C.UTF-8"),
            "GIT_CONFIG_NOSYSTEM": "1", "REMOTO_ESPERA_SEG": "0", "REMOTO_ESPERA_MAX_SEG": "0",
        }
        self.origen = os.path.join(tmp.name, "origen.git")
        self.repo = os.path.join(tmp.name, "repo")
        self.git("init", "-q", "--bare", self.origen, cwd=tmp.name)
        self.git("init", "-q", self.repo, cwd=tmp.name)
        self.git("checkout", "-q", "-b", "claude/prueba")
        self.git("config", "user.name", "Prueba")
        self.git("config", "user.email", "prueba@ejemplo.com")
        self.git("remote", "add", "origin", self.origen)
        self.workflow("name: remoto\n")

    def git(self, *args, cwd=None):
        return subprocess.run(["git", *args], cwd=cwd or self.repo, env=self.entorno, check=True,
                              capture_output=True, text=True).stdout

    def workflow(self, texto):
        carpeta = os.path.join(self.repo, ".github", "workflows")
        os.makedirs(carpeta, exist_ok=True)
        with open(os.path.join(carpeta, "remoto.yml"), "w", encoding="utf-8") as fh:
            fh.write(texto)
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "workflow")

    def remoto(self, *args):
        return subprocess.run(["bash", REMOTO, *args], cwd=self.repo, env=self.entorno,
                              capture_output=True, text=True, timeout=60)

    def nada_enviado(self):
        self.assertFalse(os.path.exists(os.path.join(self.repo, ".remoto")))
        self.assertEqual(self.git("ls-remote", "--heads", "origin"), "")

    def enviada(self):
        return json.loads(self.git("--git-dir", self.origen, "show", "claude/prueba:.remoto/solicitud.json"))

    def test_ayuda_no_envia(self):
        for args in (["--help"], ["-h"], ["--ayuda"], ["--produccion", "--help"]):
            with self.subTest(args=args):
                r = self.remoto(*args)
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertIn("Uso (dentro del repo", r.stdout)
                self.nada_enviado()

    def test_opcion_desconocida_se_rechaza(self):
        for args in (["--version"], ["--tiempo", "5", "pruebas"], ["-x"]):
            with self.subTest(args=args):
                r = self.remoto(*args)
                self.assertEqual(r.returncode, 1)
                self.assertIn("opción desconocida", r.stderr)
                self.nada_enviado()

    def test_opciones_del_comando_pasan(self):
        r = self.remoto("pruebas", "-k", "muros", "--help")
        self.assertIn("corrida enviada", r.stdout, r.stderr)
        self.assertEqual(self.enviada()["comando"], ["pruebas", "-k", "muros", "--help"])

    def test_repo_con_caso_lo_exige(self):
        self.workflow(CON_CASO)
        for args in (["pruebas"], ["--caso", "otra/cosa", "pruebas"], ["--caso", "ejemplos/../x", "pruebas"]):
            with self.subTest(args=args):
                r = self.remoto(*args)
                self.assertEqual(r.returncode, 1)
                self.assertIn("--caso", r.stderr)
                self.assertIn("No se envió nada", r.stderr)
                self.nada_enviado()

    def test_repo_con_caso_valido_envia(self):
        self.workflow(CON_CASO)
        r = self.remoto("--caso", "ejemplos/casa_l5", "python", "-m", "algo")
        self.assertIn("corrida enviada", r.stdout, r.stderr)
        self.assertEqual(self.enviada()["caso"], "ejemplos/casa_l5")
        self.assertEqual(self.enviada()["comando"], ["python", "-m", "algo"])


if __name__ == "__main__":
    unittest.main()
