"""Pruebas de herramientas/kit.py (E5): actualizar, instalar y doctor, todo en directorios temporales.

Un repo git temporal hace de GitHub (origin) y un clon suyo de checkout (KIT_REPO). `codex` y Ollama
son falsos; launchctl no se llama (KIT_SIN_LAUNCHCTL=1). Nada toca el ~/.claude ni el ~/.codex reales.
"""
import http.server
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest


def leer(ruta, modo="r"):
    with open(ruta, modo) as fh:
        return fh.read()


def leer_json(ruta):
    return json.loads(leer(ruta))


def guardar_json(obj, ruta):
    with open(ruta, "w") as fh:
        json.dump(obj, fh)

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
KIT_PY = os.path.join(RAIZ, "herramientas", "kit.py")
INSTALAR = os.path.join(RAIZ, "herramientas", "instalar-cupos.sh")

CODEX_FALSO = """#!/bin/sh
echo "$*" >> "%(log)s"
case "$1" in
  --version) echo "codex-cli 0.0.0-prueba" ;;
  login) echo "Logged in using ChatGPT (yo@ejemplo.com)" ;;
  *) echo "no debería llamarse: $*" >&2; exit 9 ;;
esac
"""

SINCRONIZADOR_FALSO = """import os, sys
ruta = os.path.join(os.environ["CODEX_HOME"], "AGENTS.md")
bloque = "<!-- skills-optimizacion:inicio -->\\nreglas\\n<!-- skills-optimizacion:fin -->\\n"
if sys.argv[1] == "--aplicar":
    os.makedirs(os.environ["CODEX_HOME"], exist_ok=True)
    open(ruta, "w").write(bloque)
    print("AGENTS.md sincronizado")
else:
    if os.path.exists(ruta) and "<!-- skills-optimizacion:inicio -->" in open(ruta).read() and open(ruta).read() != bloque:
        print("marcadores ambiguos"); sys.exit(2)
    ok = os.path.exists(ruta) and open(ruta).read() == bloque
    print("AGENTS.md al día" if ok else "AGENTS.md desactualizado")
    sys.exit(0 if ok else 1)
"""


class OllamaFalso(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        cuerpo = json.dumps({"models": [{"name": "nemotron-3.5-bolt:e4b"}, {"name": "qwen3:14b"}]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(cuerpo)))
        self.end_headers()
        self.wfile.write(cuerpo)

    def log_message(self, *a):
        pass


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = self.d = self.tmp.name
        self.bin = os.path.join(d, "bin")
        os.makedirs(self.bin)
        os.symlink(sys.executable, os.path.join(self.bin, "python3"))
        self.codex_log = os.path.join(d, "codex.log")
        self.env = {
            "HOME": os.path.join(d, "home"),
            "PATH": self.bin + ":/usr/bin:/bin",
            "LANG": "es_CO.UTF-8",
            "GIT_CONFIG_GLOBAL": "/dev/null",
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_AUTHOR_NAME": "prueba", "GIT_AUTHOR_EMAIL": "p@p",
            "GIT_COMMITTER_NAME": "prueba", "GIT_COMMITTER_EMAIL": "p@p",
            "KIT_DIR": os.path.join(d, "kit"),
            "KIT_REPO": os.path.join(d, "checkout"),
            "CLAUDE_CONFIG_DIR": os.path.join(d, "claude"),
            "KIT_LAUNCHAGENTS_DIR": os.path.join(d, "LaunchAgents"),
            "KIT_SIN_LAUNCHCTL": "1",
            "KIT_CODEX_HOME": os.path.join(d, "codex"),
            "KIT_OLLAMA_URL": "http://127.0.0.1:9",
            "CUPOS_DIR": os.path.join(d, "estado"),
            "CUPOS_CODEX_SESSIONS": os.path.join(d, "sessions"),
            "CUPOS_REGISTRO": os.path.join(d, "registro.jsonl"),
            "CUPOS_SIN_AVISOS": "1",
            "CUPOS_SIN_APPSERVER": "1",
        }
        os.makedirs(self.env["HOME"])
        self.origen = os.path.join(d, "origen")

    def tearDown(self):
        self.tmp.cleanup()

    # ── ayudas ──
    def correr(self, *cmd, ok=None, cwd=None):
        r = subprocess.run(list(cmd), capture_output=True, text=True, env=self.env, timeout=120, cwd=cwd)
        if ok is not None:
            self.assertEqual(r.returncode, ok, r.stdout + r.stderr)
        return r

    def kit(self, *args, ok=0, cwd=None):
        return self.correr(sys.executable, KIT_PY, *args, ok=ok, cwd=cwd)

    def git(self, cwd, *args):
        return self.correr("git", "-C", cwd, *args, ok=0).stdout.strip()

    def escribir(self, base, rel, texto):
        ruta = os.path.join(base, rel)
        os.makedirs(os.path.dirname(ruta), exist_ok=True)
        with open(ruta, "w") as fh:
            fh.write(texto)

    def crear_origen(self, e2=True, e3=True, e4=True):
        """Repo «GitHub» con E1 real (copiado de este worktree) y E2–E4 falsos."""
        o = self.origen
        os.makedirs(o)
        self.git(o, "init", "-q", "-b", "main")
        for rel in ("herramientas/cupos.py", "herramientas/instalar-cupos.sh", "herramientas/kit.py",
                    "herramientas/kit-manifiesto.json", "hooks/barra-cupos.sh",
                    "launchd/co.ingenio.vigilante-cupos.plist"):
            os.makedirs(os.path.dirname(os.path.join(o, rel)), exist_ok=True)
            shutil.copy2(os.path.join(RAIZ, rel), os.path.join(o, rel))
        self.escribir(o, "skills/llm-local/scripts/servidor_mcp.py",
                      "# servidor\n" + ("TOOLS = ['codex_delegar']\n" if e2 else ""))
        if e2:
            self.escribir(o, "herramientas/codex_delegar.py", "# E2\n")
        self.escribir(o, "skills/agentes/scripts/agentes.py",
                      "# agentes\n" + ("# ---- enrutador de cupos (E3)\n" if e3 else ""))
        if e4:
            self.escribir(o, "herramientas/revision_codex.py", "# E4\n")
            self.escribir(o, "herramientas/sincronizar_agents.py", SINCRONIZADOR_FALSO)
        self.escribir(o, "otro/no-va-en-el-kit.txt", "fuera del manifiesto\n")
        self.git(o, "add", "-A")
        self.git(o, "commit", "-q", "-m", "inicial")
        self.git(self.d, "clone", "-q", o, self.env["KIT_REPO"])

    def commit_nuevo(self, texto):
        self.escribir(self.origen, "hooks/barra-cupos.sh", texto)
        self.git(self.origen, "commit", "-q", "-am", "cambio")

    def codex_falso(self):
        ruta = os.path.join(self.bin, "codex")
        with open(ruta, "w") as fh:
            fh.write(CODEX_FALSO % {"log": self.codex_log})
        os.chmod(ruta, 0o755)

    def ollama_falso(self):
        srv = http.server.HTTPServer(("127.0.0.1", 0), OllamaFalso)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        self.env["KIT_OLLAMA_URL"] = "http://127.0.0.1:%d" % srv.server_address[1]

    def instantanea(self, raiz):
        """Árbol con mtime, inodo y contenido, para ver si algo cambió."""
        foto = {}
        for base, dirs, archivos in os.walk(raiz):
            for n in dirs + archivos:
                p = os.path.join(base, n)
                st = os.lstat(p)
                foto[os.path.relpath(p, raiz)] = (st.st_mtime_ns, st.st_ino,
                                                  leer(p, "rb") if os.path.isfile(p) else None)
        return foto

    def preparar_mac_con_cosas(self):
        """settings.json, .claude.json y el enlace del skill como los tiene hoy el Mac."""
        c = self.env["CLAUDE_CONFIG_DIR"]
        os.makedirs(c)
        self.settings = os.path.join(c, "settings.json")
        self.settings_orig = json.dumps({"model": "opus", "hooks": {"SessionStart": []}, "nota": "sesión"},
                                        ensure_ascii=False, indent=2) + "\n"
        with open(self.settings, "w") as fh:
            fh.write(self.settings_orig)
        self.claude_json = os.path.join(c, ".claude.json")
        self.mcp_orig = {"type": "stdio", "command": "python3",
                         "args": ["/viejo/skills/llm-local/scripts/servidor_mcp.py"],
                         "env": {"LOCAL_CLASIFICAR_MODELO": "nemotron-intenciones:int8"}}
        with open(self.claude_json, "w") as fh:
            json.dump({"numStartups": 3, "mcpServers": {"local": self.mcp_orig, "otro": {"command": "x"}}}, fh)
        self.agentes_viejo = os.path.join(self.d, "checkout-principal", "skills", "agentes")
        os.makedirs(self.agentes_viejo)
        os.makedirs(os.path.join(c, "skills"))
        self.enlace = os.path.join(c, "skills", "agentes")
        os.symlink(self.agentes_viejo, self.enlace)


class TestDoctor(Base):
    def test_mac_vacio(self):
        r = self.kit("doctor", ok=1)
        sal = r.stdout
        self.assertIn("✗ Copia del kit", sal)
        self.assertIn("✗ Codex CLI: no está en el PATH", sal)
        self.assertIn("✗ Ollama", sal)
        self.assertIn("«desconocido»", sal)  # la barra nunca escribió claude.json
        self.assertIn("nada se apaga, pero no se mide", sal)
        self.assertIn("✓ Interruptor: sin archivo", sal)
        for linea in sal.strip().splitlines()[:-1]:
            self.assertIn(linea[0], "✓⚠✗", linea)
        # solo lectura: no creó nada
        for clave in ("KIT_DIR", "CUPOS_DIR", "CLAUDE_CONFIG_DIR", "KIT_LAUNCHAGENTS_DIR", "KIT_CODEX_HOME"):
            self.assertFalse(os.path.exists(self.env[clave]), clave)

    def test_modo_de_la_escalera(self):
        self.crear_origen()
        self.kit("actualizar")
        self.assertIn("⚠ Escalera obligatoria: observar", self.kit("doctor", ok=1).stdout)
        os.makedirs(self.env["CUPOS_DIR"], exist_ok=True)
        with open(os.path.join(self.env["CUPOS_DIR"], "escalera.json"), "w") as fh:
            json.dump({"modo": "exigir"}, fh)
        apagar = os.path.join(self.env["CLAUDE_CONFIG_DIR"], "apagar-hooks")
        os.makedirs(apagar)
        open(os.path.join(apagar, "cupos-agente"), "w").close()
        sal = self.kit("doctor", ok=1).stdout
        self.assertIn("✓ Escalera obligatoria: exigir", sal)
        self.assertIn("✗ Escalera apagada", sal)

    def test_todo_instalado(self):
        self.crear_origen()
        self.codex_falso()
        self.ollama_falso()
        self.preparar_mac_con_cosas()
        self.kit("actualizar")
        self.correr("bash", INSTALAR, "--aplicar", "--codex", ok=0)
        os.makedirs(self.env["CUPOS_DIR"], exist_ok=True)
        with open(os.path.join(self.env["CUPOS_DIR"], "claude.json"), "w") as fh:
            json.dump({"escrito": time.time() - 60, "rate_limits": {}}, fh)
        antes = self.instantanea(self.d + "/claude") , self.instantanea(self.env["CUPOS_DIR"])
        r = self.kit("doctor", ok=0)
        sal = r.stdout
        self.assertNotIn("✗", sal)
        for punto in ("Copia del kit", "Kit al día", "E1 Barra", "E1 Vigilante", "E2 MCP local",
                      "E3 Enrutador", "E4 Revisión", "E4 Sincronizador", "Barra ejecutándose",
                      "Codex CLI", "Codex sesión", "Ollama y Nemotron", "Interruptor"):
            self.assertRegex(sal, r"✓ %s" % punto)
        self.assertIn("<correo>", sal)
        self.assertNotIn("yo@ejemplo.com", sal)
        self.assertEqual(antes, (self.instantanea(self.d + "/claude"), self.instantanea(self.env["CUPOS_DIR"])))
        llamadas = leer(self.codex_log).split("\n")
        self.assertTrue(all(not x.startswith("exec") for x in llamadas), llamadas)
        self.assertIn("login status", llamadas)
        # --json da lo mismo en forma de datos
        filas = json.loads(self.kit("doctor", "--json").stdout)
        self.assertTrue(all(f["estado"] in "✓⚠" for f in filas))

    def test_agents_md_y_revision(self):
        self.crear_origen()
        self.kit("actualizar")
        sal = self.kit("doctor", ok=1).stdout
        self.assertIn("⚠ E4 Sincronizador de ~/.codex/AGENTS.md: AGENTS.md desactualizado", sal)
        self.assertIn("✓ E4 Revisión con Codex: presente y compila", sal)
        self.assertFalse(os.path.exists(self.env["KIT_CODEX_HOME"]))
        os.makedirs(self.env["KIT_CODEX_HOME"])
        with open(os.path.join(self.env["KIT_CODEX_HOME"], "AGENTS.md"), "w") as fh:
            fh.write("<!-- skills-optimizacion:inicio -->\nroto\n")
        self.assertIn("✗ E4 Sincronizador de ~/.codex/AGENTS.md: marcadores ambiguos", self.kit("doctor", ok=1).stdout)
        with open(os.path.join(self.env["KIT_DIR"], "herramientas", "revision_codex.py"), "w") as fh:
            fh.write("def (:\n")
        self.assertIn("✗ E4 Revisión con Codex: no compila", self.kit("doctor", ok=1).stdout)
        self.assertFalse(os.path.exists(os.path.join(self.env["KIT_DIR"], "herramientas", "__pycache__")))

    def test_hooks_que_apuntan_a_un_respaldo(self):
        self.crear_origen()
        self.kit("actualizar")
        ajustes = os.path.join(self.d, "claude", "settings.json")
        os.makedirs(os.path.dirname(ajustes), exist_ok=True)

        def poner(ruta):
            guardar_json({"hooks": {"Stop": [{"hooks": [
                {"type": "command", "command": "python3 %s/hooks/cupos-turno.py" % ruta}]}]}}, ajustes)

        def filas():
            return [f for f in json.loads(self.correr(sys.executable, KIT_PY, "doctor", "--json").stdout)
                    if "Hooks duplicados" in f.values()]

        poner(self.env["KIT_DIR"])
        self.assertEqual(filas(), [])
        poner(self.env["KIT_DIR"] + ".respaldos/20261223-100000-abc1234")
        self.assertEqual([f["estado"] for f in filas()], ["✗"])

    def test_interruptor_roto_no_llama_a_cupos(self):
        os.makedirs(self.env["CUPOS_DIR"])
        ruta = os.path.join(self.env["CUPOS_DIR"], "interruptor.json")
        with open(ruta, "w") as fh:
            fh.write("{roto")
        self.crear_origen()
        self.kit("actualizar")
        sal = self.kit("doctor", ok=1).stdout
        self.assertIn("✗ Interruptor", sal)
        self.assertTrue(os.path.exists(ruta))  # el doctor no lo apartó a .roto
        self.assertFalse([f for f in os.listdir(self.env["CUPOS_DIR"]) if f.endswith(".roto")])

    def test_kit_atrasado(self):
        self.crear_origen()
        self.kit("actualizar")
        self.commit_nuevo("#!/bin/sh\necho v2\n")
        self.assertIn("⚠ Kit al día", self.kit("doctor", ok=1).stdout)


class TestActualizar(Base):
    def test_copia_solo_lo_del_manifiesto(self):
        self.crear_origen()
        sal = self.kit("actualizar").stdout
        k = self.env["KIT_DIR"]
        self.assertTrue(os.path.isfile(os.path.join(k, "herramientas", "cupos.py")))
        self.assertTrue(os.path.isfile(os.path.join(k, "skills", "agentes", "scripts", "agentes.py")))
        self.assertFalse(os.path.exists(os.path.join(k, "otro")))
        self.assertEqual(leer(os.path.join(k, "VERSION")).strip(),
                         self.git(self.origen, "rev-parse", "HEAD"))
        self.assertIn("E2 MCP local con codex_delegar", sal)
        # el checkout no se movió: solo cambió la referencia remota
        self.assertEqual(self.git(self.env["KIT_REPO"], "status", "--porcelain"), "")

    def test_sin_cambios_no_toca_nada(self):
        self.crear_origen()
        self.kit("actualizar")
        antes = self.instantanea(self.env["KIT_DIR"])
        sal = self.kit("actualizar").stdout
        self.assertIn("al día", sal)
        self.assertEqual(antes, self.instantanea(self.env["KIT_DIR"]))
        self.assertFalse(os.path.exists(self.env["KIT_DIR"] + ".respaldos"))

    def test_cambio_respalda_y_poda(self):
        self.crear_origen()
        self.kit("actualizar")
        versiones = [leer(os.path.join(self.env["KIT_DIR"], "VERSION")).strip()]
        for i in range(4):
            self.commit_nuevo("#!/bin/sh\necho v%d\n" % i)
            time.sleep(1.1)  # los respaldos se nombran por segundo
            self.kit("actualizar")
            versiones.append(leer(os.path.join(self.env["KIT_DIR"], "VERSION")).strip())
        self.assertEqual(len(set(versiones)), 5)
        self.assertEqual(leer(os.path.join(self.env["KIT_DIR"], "hooks", "barra-cupos.sh")), "#!/bin/sh\necho v3\n")
        respaldos = sorted(os.listdir(self.env["KIT_DIR"] + ".respaldos"))
        self.assertEqual(len(respaldos), 3)
        self.assertTrue(respaldos[-1].endswith(versiones[-2][:7]))

    def test_desde_la_carpeta_del_kit_avisa_y_da_la_ruta_completa(self):
        self.crear_origen()
        kit = self.env["KIT_DIR"]
        instalador = os.path.join(kit, "herramientas", "instalar-cupos.sh")
        sal = self.kit("actualizar").stdout
        self.assertIn("Siguiente: %s" % instalador, sal)
        self.commit_nuevo("#!/bin/sh\necho uno\n")
        sal = self.kit("actualizar", cwd=self.d).stdout
        self.assertNotIn("quedó en la copia anterior", sal)
        self.commit_nuevo("#!/bin/sh\necho dos\n")
        time.sleep(1.1)  # los respaldos se nombran por segundo
        sal = self.kit("actualizar", cwd=os.path.join(kit, "hooks")).stdout
        self.assertIn("quedó en la copia anterior; vuelve al kit: cd %s" % kit, sal)

    def test_instalar_desde_un_respaldo_se_niega(self):
        self.crear_origen()
        self.kit("actualizar")
        self.commit_nuevo("#!/bin/sh\necho uno\n")
        self.kit("actualizar")
        kit = self.env.pop("KIT_DIR")
        viejo = os.path.join(kit + ".respaldos", os.listdir(kit + ".respaldos")[0])
        antes = self.instantanea(self.d + "/claude")
        for modo in ([], ["--aplicar"]):
            r = self.correr("bash", "herramientas/instalar-cupos.sh", *modo, ok=2, cwd=viejo)
            self.assertRegex(r.stderr, r"Usa la vigente: \S*%s/herramientas/instalar-cupos\.sh" % re.escape(kit))
        self.assertEqual(antes, self.instantanea(self.d + "/claude"))

    def test_componente_pendiente(self):
        self.crear_origen(e2=False, e4=False)
        sal = self.kit("actualizar").stdout
        self.assertIn("E2 MCP local con codex_delegar: pendiente", sal)
        self.assertIn("aún no están en origin/main", sal)
        self.assertIn("herramientas/codex_delegar.py", sal)
        sal = self.kit("instalar", "aplicar").stdout
        self.assertIn("pendiente", sal)
        self.assertIn("⚠ E2 MCP local con codex_delegar: pendiente", self.kit("doctor", ok=1).stdout)


class TestInstalar(Base):
    def setUp(self):
        super().setUp()
        self.crear_origen()
        self.preparar_mac_con_cosas()
        self.kit("actualizar")

    def test_vista_previa_no_cambia_nada(self):
        antes = self.instantanea(self.env["CLAUDE_CONFIG_DIR"])
        sal = self.correr("bash", INSTALAR, ok=0).stdout
        self.assertIn("quedaría", sal)
        self.assertIn("E3 Enrutador", sal)
        self.assertEqual(antes, self.instantanea(self.env["CLAUDE_CONFIG_DIR"]))
        self.assertFalse(os.path.exists(self.env["KIT_CODEX_HOME"]))

    def test_opcion_desconocida(self):
        self.correr("bash", INSTALAR, "--loquesea", ok=2)

    def test_aplicar_y_quitar_deja_todo_como_estaba(self):
        enlace_antes = os.readlink(self.enlace)
        self.correr("bash", INSTALAR, "--aplicar", ok=0)
        k = self.env["KIT_DIR"]
        cj = leer_json(self.claude_json)
        local = cj["mcpServers"]["local"]
        self.assertEqual(local["args"], [os.path.join(k, "skills/llm-local/scripts/servidor_mcp.py")])
        self.assertEqual(local["env"], self.mcp_orig["env"])
        self.assertEqual(cj["mcpServers"]["otro"], {"command": "x"})
        self.assertEqual(os.path.realpath(self.enlace), os.path.realpath(os.path.join(k, "skills/agentes")))
        self.assertEqual(leer_json(self.settings)["statusLine"]["command"], os.path.join(k, "hooks/barra-cupos.sh"))
        self.assertTrue([f for f in os.listdir(self.env["CLAUDE_CONFIG_DIR"]) if ".claude.json.bak-cupos-" in f])
        self.assertFalse(os.path.exists(self.env["KIT_CODEX_HOME"]))  # sin --codex no toca Codex
        # aplicar dos veces no duplica ni cambia nada
        self.assertIn("ya registrado", self.correr("bash", INSTALAR, "--aplicar", ok=0).stdout)
        self.assertEqual(leer_json(self.claude_json), cj)

        self.correr("bash", INSTALAR, "--quitar", ok=0)
        self.assertEqual(leer(self.settings), self.settings_orig)
        cj2 = leer_json(self.claude_json)
        self.assertEqual(cj2["mcpServers"]["local"], self.mcp_orig)
        self.assertEqual(cj2["numStartups"], 3)
        self.assertEqual(os.readlink(self.enlace), enlace_antes)
        self.assertFalse(os.path.exists(os.path.join(self.env["CUPOS_DIR"], "kit-instalacion.json")))

    def test_codex_solo_con_opcion(self):
        sal = self.kit("instalar", "aplicar").stdout
        self.assertIn("omitido", sal)
        self.assertFalse(os.path.exists(os.path.join(self.env["KIT_CODEX_HOME"], "AGENTS.md")))
        self.kit("instalar", "aplicar", "--codex")
        self.assertTrue(os.path.exists(os.path.join(self.env["KIT_CODEX_HOME"], "AGENTS.md")))

    def test_carpeta_real_no_se_reemplaza(self):
        os.unlink(self.enlace)
        os.makedirs(self.enlace)
        r = self.kit("instalar", "aplicar", ok=1)
        self.assertIn("carpeta real", r.stdout)
        self.assertTrue(os.path.isdir(self.enlace) and not os.path.islink(self.enlace))

    def test_quitar_no_pisa_un_cambio_ajeno(self):
        self.kit("instalar", "aplicar")
        cj = leer_json(self.claude_json)
        cj["mcpServers"]["local"]["args"] = ["/otra/ruta/servidor_mcp.py"]
        guardar_json(cj, self.claude_json)
        self.assertIn("ya no apunta al kit", self.kit("instalar", "quitar").stdout)
        self.assertEqual(leer_json(self.claude_json)["mcpServers"]["local"]["args"], ["/otra/ruta/servidor_mcp.py"])

    def test_mcp_nuevo_si_no_existia(self):
        guardar_json({"numStartups": 1}, self.claude_json)
        self.kit("instalar", "aplicar")
        local = leer_json(self.claude_json)["mcpServers"]["local"]
        self.assertEqual(local["command"], "python3")
        self.kit("instalar", "quitar")
        self.assertEqual(leer_json(self.claude_json), {"numStartups": 1, "mcpServers": {}})


if __name__ == "__main__":
    unittest.main()
