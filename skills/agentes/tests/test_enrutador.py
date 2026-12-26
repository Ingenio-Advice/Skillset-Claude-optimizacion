"""Pruebas del enrutador de cupos (E3) en agentes.py.

No gastan cupo ni llaman a ningún modelo: Nemotron, el verificador, Claude y Codex son
sustitutos, y los cupos son sintéticos (rollouts falsos y un interruptor en una carpeta temporal).
Correr: python3 -m pytest skills/agentes/tests/test_enrutador.py
"""
import contextlib
import datetime
import importlib.util
import io
import json
import os
import socket
import sys
import tempfile
import time
import unittest
import urllib.error
from unittest import mock

AQUI = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(AQUI, "..", "scripts", "agentes.py")
CUPOS = os.path.join(AQUI, "..", "..", "..", "herramientas", "cupos.py")


def _cargar(nombre, ruta):
    spec = importlib.util.spec_from_file_location(nombre, ruta)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


agentes = _cargar("agentes_prueba", SCRIPT)


def _iso(t):
    return time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(t))


class Enrutador(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = self.tmp.name
        self.env_previo = dict(os.environ)
        os.environ.update({
            "CUPOS_DIR": os.path.join(d, "estado"),
            "CUPOS_CODEX_SESSIONS": os.path.join(d, "sessions"),
            "CUPOS_REGISTRO": os.path.join(d, "registro_cupos.jsonl"),
            "CUPOS_SIN_AVISOS": "1",
            "CUPOS_SIN_APPSERVER": "1",
            "AGENTES_CUPOS_PY": os.path.realpath(CUPOS),
        })
        self.previos = {k: getattr(agentes, k) for k in (
            "CACHE", "REGISTRO", "subagente", "verificar", "escalar_claude", "delegar_codex",
            "conector_codex")}
        self.previo_cfg = dict(agentes.CFG)
        agentes.CACHE = os.path.join(d, "cache")
        agentes.REGISTRO = os.path.join(d, "cache", "registro.jsonl")
        agentes._cupos_mod = None
        self.cupos = agentes.cargar_cupos()
        self.assertIsNotNone(self.cupos, "no cargó herramientas/cupos.py")
        self.llamadas = []
        self.aceptar = set()  # peldaños cuya respuesta el verificador acepta
        agentes.subagente = lambda tarea, sid, f, e: ("respuesta nemotron", "")
        agentes.verificar = self._verificar
        agentes.escalar_claude = self._claude
        agentes.delegar_codex = self._codex
        agentes.conector_codex = lambda: True
        agentes.CFG.update({"dir": d, "hasta": "astra-high", "privado": False,
                            "escribir": False, "ejecutar": False})

    def tearDown(self):
        for k, v in self.previos.items():
            setattr(agentes, k, v)
        agentes.CFG.clear()
        agentes.CFG.update(self.previo_cfg)
        agentes._cupos_mod = None
        os.environ.clear()
        os.environ.update(self.env_previo)
        self.tmp.cleanup()

    # -- sustitutos
    def _verificar(self, tarea, respuesta, sid, evidencia=""):
        quien = respuesta.split(":", 1)[0]
        return (quien in self.aceptar), f"rechazo de {quien}"

    def _claude(self, nivel, tarea, previa, motivo, tid, extra=None):
        self.llamadas.append(nivel)
        return f"{nivel}: hecho"

    def _codex(self, nivel, tarea, previa, motivo, tid):
        self.llamadas.append(nivel)
        return f"{nivel}: hecho"

    # -- cupos sintéticos
    def rollout_codex(self, usado):
        ahora = time.time()
        carpeta = os.path.join(os.environ["CUPOS_CODEX_SESSIONS"], "2026", "12", "20")
        os.makedirs(carpeta, exist_ok=True)
        ev = {"timestamp": _iso(ahora - 60), "type": "event_msg", "payload": {
            "type": "token_count", "info": None, "rate_limits": {
                "limit_id": "codex",
                "primary": {"used_percent": usado, "window_minutes": 10080,
                            "resets_at": int(ahora + 3 * 86400)},
                "secondary": None, "plan_type": "prolite"}}}
        with open(os.path.join(carpeta, "rollout-2026-12-20T08-00-00-x.jsonl"), "w") as fh:
            fh.write(json.dumps({"type": "session_meta", "payload": {}}) + "\n")
            fh.write(json.dumps(ev) + "\n")

    def claude_json(self, usado):
        # claude.json lo escribe la barra de estado en CUPOS_DIR (aquí, la carpeta temporal).
        os.makedirs(os.environ["CUPOS_DIR"], exist_ok=True)
        fin = int(time.time() + 3600)
        with open(os.path.join(os.environ["CUPOS_DIR"], "claude.json"), "w") as f:
            json.dump({"rate_limits": {"five_hour": {"used_percentage": usado, "resets_at": fin},
                                       "seven_day": {"used_percentage": 10, "resets_at": fin}}}, f)

    def apagar(self, proveedor):
        self.cupos.apagar(proveedor, "prueba sintética")

    def resolver(self):
        return agentes.resolver(1, "corrige el bug", [], {})

    def rutas(self):
        with open(agentes.REGISTRO, encoding="utf-8") as f:
            return [json.loads(x) for x in f if x.strip()]

    # -- casos
    def test_los_dos_encendidos_sigue_la_escalera_medida(self):
        r = self.resolver()
        self.assertEqual(self.llamadas, ["haiku", "terra-medium", "sol-medium", "sonnet", "astra-high"])
        self.assertEqual(r["nivel_que_resolvió"], "PARA_OPUS")
        self.assertNotIn("luna", " ".join(self.llamadas))
        self.assertNotIn("ultra", " ".join(self.llamadas))

    def test_claude_apagado_terra_y_sol_toman_su_lugar(self):
        self.apagar("claude")
        self.aceptar = {"sol-medium"}
        r = self.resolver()
        self.assertEqual(self.llamadas, ["terra-medium", "sol-medium"])
        self.assertEqual((r["nivel_que_resolvió"], r["proveedor"]), ("sol-medium", "codex"))
        saltos = [f for f in self.rutas() if f["accion"] == "salto"]
        self.assertEqual([f["peldano"] for f in saltos], ["haiku"])
        self.assertIn("claude apagado", saltos[0]["motivo"])

    def test_codex_apagado_queda_la_escalera_de_hoy(self):
        self.apagar("codex")
        r = self.resolver()
        self.assertEqual(self.llamadas, ["haiku", "sonnet"])
        self.assertEqual(r["nivel_que_resolvió"], "PARA_OPUS")
        saltos = {f["peldano"] for f in self.rutas() if f["accion"] == "salto"}
        self.assertEqual(saltos, {"terra-medium", "sol-medium", "astra-high"})

    def test_hasta_sonnet_sin_codex_es_igual_a_antes(self):
        self.apagar("codex")
        agentes.CFG["hasta"] = "sonnet"
        self.aceptar = {"sonnet"}
        r = self.resolver()
        self.assertEqual(self.llamadas, ["haiku", "sonnet"])
        self.assertEqual((r["nivel_que_resolvió"], r["proveedor"]), ("sonnet", "claude"))

    def test_cupo_desconocido_no_apaga_nada(self):
        # Sin rollouts ni claude.json, y con un interruptor roto: todo desconocido.
        os.makedirs(os.environ["CUPOS_DIR"], exist_ok=True)
        with open(os.path.join(os.environ["CUPOS_DIR"], "interruptor.json"), "w") as f:
            f.write("{roto")
        self.resolver()
        self.assertEqual(self.llamadas, ["haiku", "terra-medium", "sol-medium", "sonnet", "astra-high"])

    def test_sin_cupos_py_es_desconocido_y_no_apaga(self):
        os.environ["AGENTES_CUPOS_PY"] = os.path.join(self.tmp.name, "no_existe.py")
        agentes._cupos_mod = None
        self.resolver()
        self.assertEqual(len(self.llamadas), 5)

    def test_privado_nunca_va_a_codex(self):
        agentes.CFG["privado"] = True
        self.resolver()
        self.assertEqual(self.llamadas, ["haiku", "sonnet"])
        saltos = [f for f in self.rutas() if f["accion"] == "salto"]
        self.assertTrue(saltos and all(f["proveedor"] == "codex" and "privado" in f["motivo"] for f in saltos))

    def test_privado_con_claude_apagado_falla_con_mensaje_claro(self):
        agentes.CFG["privado"] = True
        self.apagar("claude")
        r = self.resolver()
        self.assertEqual(self.llamadas, [])
        self.assertEqual(r["nivel_que_resolvió"], "PARA_OPUS")
        self.assertIn("privada con Claude apagado", r["motivo"])

    def test_astra_a_punto_del_98_suma_su_costo(self):
        # Codex en 97 %: terra y sol (costo 0) pasan; Astra (costo 1) llega a 98 y se salta.
        self.rollout_codex(97)
        self.assertTrue(self.cupos.disponible("codex", 0))
        self.resolver()
        self.assertEqual(self.llamadas, ["haiku", "terra-medium", "sol-medium", "sonnet"])
        salto = [f for f in self.rutas() if f["accion"] == "salto"]
        self.assertEqual([f["peldano"] for f in salto], ["astra-high"])
        self.assertIn("costo estimado 1", salto[0]["motivo"])

    def test_claude_medido_en_99_se_salta_sin_interruptor(self):
        # Sin apagar a mano: la lectura medida de Claude (99 %) basta para saltar Haiku y Sonnet.
        self.claude_json(99)
        self.resolver()
        self.assertEqual(self.llamadas, ["terra-medium", "sol-medium", "astra-high"])

    def test_codex_al_96_si_deja_astra(self):
        self.rollout_codex(96)
        self.resolver()
        self.assertIn("astra-high", self.llamadas)

    def test_sin_conector_codex_se_salta_y_se_anota(self):
        agentes.conector_codex = lambda: False
        self.resolver()
        self.assertEqual(self.llamadas, ["haiku", "sonnet"])
        motivos = {f["motivo"] for f in self.rutas() if f["accion"] == "salto"}
        self.assertEqual(motivos, {"sin conector Codex (E2)"})

    def test_registro_dice_quien_termino(self):
        self.aceptar = {"terra-medium"}
        self.resolver()
        filas = self.rutas()
        self.assertTrue(all(f["evento"] == "ruta" and "modelo" not in f for f in filas))
        fin = [f for f in filas if f["accion"] == "fin"]
        self.assertEqual(len(fin), 1)
        self.assertEqual((fin[0]["peldano"], fin[0]["proveedor"]), ("terra-medium", "codex"))

    def test_nemotron_resuelve_sin_subir(self):
        self.aceptar = {"respuesta nemotron"}
        r = self.resolver()
        self.assertEqual(self.llamadas, [])
        self.assertEqual((r["nivel_que_resolvió"], r["proveedor"]), ("nemotron", "local"))

    def test_ahorro_separa_codex_y_tolera_filas_sin_modelo(self):
        self.aceptar = {"haiku"}
        self.resolver()
        agentes.registrar("gpt-6.1-terra", "terra-medium", 100, 10, 1.0, "x",
                          extra={"evento": "delegar", "proveedor": "codex"})
        agentes.registrar("nemotron-3.5-bolt:e4b", "nemotron", 50, 5, 1.0, "y")
        with open(agentes.REGISTRO, "a") as f:  # fila de cupos.py, sin «modelo»
            f.write(json.dumps({"fecha": "2026-12-20T10:00:00-05:00", "evento": "cupo"}) + "\n")
        import contextlib
        import io
        salida = io.StringIO()
        with contextlib.redirect_stdout(salida):
            agentes.cmd_ahorro(type("A", (), {"dias": 7})())
        texto = salida.getvalue()
        self.assertIn("Tokens locales (Ollama): 55", texto)
        self.assertIn("Tokens Codex gastados: 110", texto)
        self.assertIn("subtareas terminadas por proveedor: claude 1", texto)

    def test_ahorro_cuenta_agentes_lanzados_sin_escalera(self):
        ahora = datetime.datetime.now().astimezone().isoformat(timespec="seconds")
        os.makedirs(os.path.dirname(agentes.REGISTRO), exist_ok=True)
        with open(agentes.REGISTRO, "a") as f:
            for sesion, cwd in (("a", "/x/fultr"), ("b", "/x/fultr"), ("c", "/y/elector")):
                f.write(json.dumps({"fecha": ahora, "evento": "escalera", "accion": "sin_agentes",
                                    "sesion": sesion, "cwd": cwd}) + "\n")
        import contextlib
        import io
        salida = io.StringIO()
        with contextlib.redirect_stdout(salida):
            agentes.cmd_ahorro(type("A", (), {"dias": 7})())
        self.assertIn("Escalera: 3 agentes de Claude lanzados sin pasar por /agentes: "
                      "fultr 2 (2 sesiones), elector 1 (1 sesiones)", salida.getvalue())


class ConectorCodex(unittest.TestCase):
    """delegar_codex usa codex_delegar.delegar_codex (E2) sin escribir su propio `codex exec`."""

    def setUp(self):
        self.previo_cfg = dict(agentes.CFG)
        self.previo_carga = agentes.cargar_codex_delegar
        self.args = []
        agentes.CFG.update({"dir": "/tmp", "privado": False, "escribir": False})

    def tearDown(self):
        agentes.cargar_codex_delegar = self.previo_carga
        agentes.CFG.clear()
        agentes.CFG.update(self.previo_cfg)
        agentes._codex_ruta = agentes._codex_mod = None

    def falso(self, respuesta):
        prueba = self

        class CD:
            @staticmethod
            def delegar_codex(tarea, cwd, **kw):
                prueba.args.append(dict(kw, tarea=tarea, cwd=cwd))
                return respuesta
        agentes.cargar_codex_delegar = lambda: CD

    def test_ok_devuelve_la_respuesta(self):
        self.falso({"resultado": "ok", "exito": True, "respuesta": " listo "})
        self.assertEqual(agentes.delegar_codex("sol-medium", "t", "", "", 1), "listo")
        a = self.args[0]
        self.assertEqual((a["nivel"], a["escribir"], a["privado"], a["cwd"]), ("sol-medium", False, False, "/tmp"))
        self.assertIs(a["registrar"], agentes.registrar)  # mismo registro que el resto del script
        self.assertIn("SUBTAREA:\nt", a["tarea"])

    def test_escribir_pide_workspace_write(self):
        agentes.CFG["escribir"] = True
        self.falso({"resultado": "ok", "respuesta": "x"})
        agentes.delegar_codex("terra-medium", "t", "", "", 1)
        self.assertTrue(self.args[0]["escribir"])

    def test_negado_timeout_o_invalido_es_none(self):
        for r in ({"resultado": "negado", "motivo": "cupo", "error": "..."},
                  {"resultado": "timeout"}, {"resultado": "invalido"}, None):
            self.falso(r)
            self.assertIsNone(agentes.delegar_codex("terra-medium", "t", "", "", 1))

    def test_privado_no_llama_al_conector(self):
        agentes.CFG["privado"] = True
        self.falso({"resultado": "ok", "respuesta": "x"})
        self.assertIsNone(agentes.delegar_codex("terra-medium", "t", "", "", 1))
        self.assertEqual(self.args, [])

    def test_sin_e2_no_hay_conector(self):
        agentes.cargar_codex_delegar = self.previo_carga
        with mock.patch.dict(os.environ, {"AGENTES_CODEX_DELEGAR_PY": "/no/existe/codex_delegar.py"}):
            agentes._codex_ruta = agentes._codex_mod = None
            self.assertFalse(agentes.conector_codex())


CODEX_DELEGAR = os.environ.get("AGENTES_CODEX_DELEGAR_PY") or os.path.join(
    AQUI, "..", "..", "..", "herramientas", "codex_delegar.py")

FALSO = r"""#!{py}
import json, os, sys
args = sys.argv[1:]
sys.stdin.read()
with open(os.environ["FAKE_CODEX_LOG"], "a") as f:
    f.write(json.dumps(args) + "\n")
print(json.dumps({{"type": "turn.completed", "usage": {{"input_tokens": 10, "cached_input_tokens": 0,
      "output_tokens": 5, "reasoning_output_tokens": 0}}}}))
with open(args[args.index("-o") + 1], "w") as f:
    f.write("Listo desde el codex falso")
"""


@unittest.skipUnless(os.path.isfile(CODEX_DELEGAR), "codex_delegar.py (E2) no está en esta rama")
class IntegracionE2(unittest.TestCase):
    """De punta a punta con el codex_delegar.py real y un `codex` falso en el PATH: no gasta cupo."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = self.tmp.name
        binario = os.path.join(d, "bin", "codex")
        os.makedirs(os.path.dirname(binario))
        with open(binario, "w") as f:
            f.write(FALSO.format(py=sys.executable))
        os.chmod(binario, 0o755)
        self.log = os.path.join(d, "llamadas.jsonl")
        self.repo = os.path.join(d, "repo")
        os.makedirs(self.repo)
        self.env = mock.patch.dict(os.environ, {
            "PATH": os.path.dirname(binario) + os.pathsep + os.environ.get("PATH", ""),
            "CODEX_DELEGAR_BIN": binario, "FAKE_CODEX_LOG": self.log,
            "AGENTES_CODEX_DELEGAR_PY": os.path.realpath(CODEX_DELEGAR),
            "CUPOS_PY": os.path.realpath(CUPOS), "AGENTES_CUPOS_PY": os.path.realpath(CUPOS),
            "CUPOS_DIR": os.path.join(d, "estado"), "CUPOS_CODEX_SESSIONS": os.path.join(d, "s"),
            "CUPOS_REGISTRO": os.path.join(d, "r.jsonl"),
            "CODEX_DELEGAR_DEV": "1",  # nunca la copia del kit instalada en el Mac
            "CUPOS_SIN_AVISOS": "1", "CUPOS_SIN_APPSERVER": "1"})
        self.env.start()
        self.previos = (agentes.CACHE, agentes.REGISTRO, dict(agentes.CFG))
        agentes.CACHE = os.path.join(d, "cache")
        agentes.REGISTRO = os.path.join(d, "cache", "registro.jsonl")
        agentes.CFG.update({"dir": self.repo, "privado": False, "escribir": False})
        agentes._codex_ruta = agentes._codex_mod = agentes._cupos_mod = None

    def tearDown(self):
        agentes.CACHE, agentes.REGISTRO, cfg = self.previos
        agentes.CFG.clear()
        agentes.CFG.update(cfg)
        agentes._codex_ruta = agentes._codex_mod = agentes._cupos_mod = None
        self.env.stop()
        self.tmp.cleanup()

    def test_delegar_llega_al_codex_falso_y_registra(self):
        self.assertTrue(agentes.conector_codex())
        r = agentes.delegar_codex("terra-medium", "resume a.py", "", "", "t-1")
        self.assertEqual(r, "Listo desde el codex falso")
        with open(self.log) as f:
            argv = json.loads(f.readline())
        self.assertIn("read-only", argv)
        self.assertNotIn("--dangerously-bypass-approvals-and-sandbox", argv)
        with open(agentes.REGISTRO) as f:
            filas = [json.loads(x) for x in f]
        self.assertEqual([(x["evento"], x["proveedor"]) for x in filas], [("delegar", "codex")])

    def test_codex_apagado_lo_niega_e2(self):
        cupos = agentes.cargar_cupos()
        cupos.apagar("codex", "prueba sintética")
        self.assertIsNone(agentes.delegar_codex("terra-medium", "resume a.py", "", "", "t-2"))
        self.assertFalse(os.path.exists(self.log))  # no se llamó a codex


class BoletaAlPararaOpus(unittest.TestCase):
    """PARA_OPUS tras un rechazo real de Nemotron emite una boleta con los peldaños que de verdad corrieron."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = self.tmp.name
        self.env = mock.patch.dict(os.environ, {
            "CUPOS_DIR": os.path.join(d, "estado"),
            "CUPOS_REGISTRO": os.path.join(d, "registro_cupos.jsonl"),
            "CUPOS_SIN_AVISOS": "1", "CUPOS_SIN_APPSERVER": "1",
            "AGENTES_CUPOS_PY": os.path.realpath(CUPOS),
            "CLAUDE_CODE_SESSION_ID": "sesion-boleta",
        })
        self.env.start()
        self.previos = {k: getattr(agentes, k) for k in (
            "CACHE", "REGISTRO", "subagente", "verificar", "escalar_claude", "delegar_codex", "conector_codex")}
        self.previo_cfg = dict(agentes.CFG)
        agentes.CACHE = os.path.join(d, "cache")
        agentes.REGISTRO = os.path.join(d, "cache", "registro.jsonl")
        agentes._cupos_mod = None
        agentes.CFG.update({"dir": d, "hasta": "astra-high", "privado": False, "escribir": False, "ejecutar": False})
        agentes.escalar_claude = lambda nivel, tarea, previa, motivo, sid, extra=None: None
        agentes.delegar_codex = lambda nivel, tarea, previa, motivo, sid: None
        agentes.conector_codex = lambda: False
        agentes.verificar = lambda *a, **k: (False, "rechazo de prueba")

        def subagente(tarea, sid, funciones, esquemas):
            agentes._tl.eval = agentes._tokens_hilo() + 9  # tokens de Nemotron de esta subtarea
            return "respuesta nemotron", ""
        agentes.subagente = subagente

    def tearDown(self):
        for k, v in self.previos.items():
            setattr(agentes, k, v)
        agentes.CFG.clear()
        agentes.CFG.update(self.previo_cfg)
        self.env.stop()
        self.tmp.cleanup()

    def test_para_opus_emite_boleta_con_los_peldanos_intentados(self):
        r = agentes.resolver(1, "revisar los archivos de configuración del proyecto para encontrar claves", [], {})
        self.assertEqual(r["nivel_que_resolvió"], "PARA_OPUS")
        self.assertRegex(r["boleta"], r"^BOL-[0-9a-f]{10}$")
        with open(os.path.join(self.tmp.name, "estado", "boletas.json")) as fh:
            b = json.load(fh)[r["boleta"]]
        self.assertEqual((b["causa"], b["sesion"]), ("fallo_local", "sesion-boleta"))
        # Claude corrió (haiku y sonnet rechazados); Codex no tiene conector, así que no cuenta como intento
        self.assertEqual(b["peldanos"], ["nemotron", "haiku", "sonnet"])

    def test_sin_tokens_medidos_no_hay_boleta(self):
        agentes.subagente = lambda tarea, sid, f, e: ("respuesta nemotron", "")  # sin tokens
        r = agentes.resolver(1, "revisar los archivos de configuración del proyecto para encontrar claves", [], {})
        self.assertEqual(r["nivel_que_resolvió"], "PARA_OPUS")
        self.assertIsNone(r["boleta"])


class BoletaComando(unittest.TestCase):
    """`agentes.py boleta` con Nemotron simulado: resuelve, falla, caído, ocupado y sin tokens."""
    ENCARGO = "revisar los archivos de configuración del proyecto para encontrar claves duplicadas"

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = self.tmp.name
        self.env = mock.patch.dict(os.environ, {
            "CUPOS_DIR": os.path.join(d, "estado"),
            "CLAUDE_CODE_SESSION_ID": "sesion-cmd",
        })
        self.env.start()
        self.previos = {k: getattr(agentes, k) for k in ("CACHE", "REGISTRO", "_post_json")}
        self.previo_cfg = dict(agentes.CFG)
        agentes.CACHE = os.path.join(d, "cache")
        agentes.REGISTRO = os.path.join(d, "cache", "registro.jsonl")
        self.verif = True
        self.eval_n = 6
        self.error = None
        self.cuerpos = []
        self.segundo = False  # el segundo modelo local corre y también falla; None: no está instalado

        def post(url, cuerpo, timeout):
            self.cuerpos.append(cuerpo)
            if cuerpo.get("model") in ("qwen3:14b", "gpt-oss:20b"):
                if self.segundo is None:
                    raise urllib.error.HTTPError(url, 404, "sin modelo", {}, None)
                self.verif = self.segundo
                return {"message": {"content": "respuesta del segundo"}, "prompt_eval_count": 5, "eval_count": 7}
            if self.error is not None:
                raise self.error
            if cuerpo.get("format") == "json":  # verificador
                return {"message": {"content": json.dumps({"ok": self.verif, "motivo": "prueba"})},
                        "prompt_eval_count": 3, "eval_count": self.eval_n}
            return {"message": {"content": "respuesta de Nemotron"},
                    "prompt_eval_count": 10, "eval_count": self.eval_n}
        agentes._post_json = post

    def tearDown(self):
        for k, v in self.previos.items():
            setattr(agentes, k, v)
        agentes.CFG.clear()
        agentes.CFG.update(self.previo_cfg)
        self.env.stop()
        self.tmp.cleanup()

    def correr(self, *extra):
        salida, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(salida), contextlib.redirect_stderr(err):
            codigo = agentes.main(["boleta", self.ENCARGO, "--dir", self.tmp.name, *extra])
        return codigo, salida.getvalue(), err.getvalue()

    def boletas(self):
        ruta = os.path.join(self.tmp.name, "estado", "boletas.json")
        if not os.path.exists(ruta):
            return {}
        with open(ruta, encoding="utf-8") as fh:
            return json.load(fh)

    def test_un_intento_sin_terminar_no_se_da_por_resuelto(self):
        """Casa Lolo, 26-dic-2026: el verificador aprobó un «NO_TERMINÓ» y salió con código 0."""
        original = agentes._post_json

        def post(url, cuerpo, timeout):
            r = original(url, cuerpo, timeout)
            if cuerpo.get("format") == "json":
                r["message"]["content"] = json.dumps({"ok": True, "motivo": ""})  # el modelo aprueba todo
            elif "message" in r:
                r["message"]["content"] = self.dice
            return r
        agentes._post_json = post
        for self.dice in ("NO_TERMINÓ\nLa subtarea no se completó porque los archivos no existen.",
                          "**NO_TERMINÓ**: faltó la carpeta", "La tarea no se pudo hacer: no hay carpeta.",
                          "No fue posible completar la revisión.", ""):
            codigo, salida, _ = self.correr()
            self.assertEqual(codigo, 10, self.dice)
            self.assertRegex(salida, r"BOL-[0-9a-f]{10}")
            self.assertNotIn("Resuelto en local", salida)

    def test_no_encontrar_algo_si_puede_ser_la_respuesta(self):
        for r in ("No existe ninguna clave duplicada en config/.", "El archivo b.txt no existe; a.txt sí.",
                  "La función devuelve «NO_TERMINÓ» cuando agota los pasos (agentes.py:440)."):
            self.assertFalse(agentes.sin_terminar(r), r)

    def test_carpeta_inexistente_se_avisa_sin_gastar_modelo(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            codigo = agentes.main(["boleta", self.ENCARGO, "--dir", os.path.join(self.tmp.name, "no-esta")])
        self.assertEqual((codigo, self.cuerpos, self.boletas()), (2, [], {}))
        self.assertIn("No existe la carpeta", err.getvalue())

    def test_resuelve_sin_boleta(self):
        codigo, salida, _ = self.correr()
        self.assertEqual(codigo, 0)
        self.assertIn("Resuelto en local: no hace falta agente", salida)
        self.assertEqual(self.boletas(), {})

    def test_falla_emite_boleta_con_tokens_reales(self):
        self.verif = False
        codigo, salida, _ = self.correr()
        self.assertEqual(codigo, 10)
        (bid, b), = self.boletas().items()
        self.assertEqual((b["causa"], b["sesion"]), ("fallo_local", "sesion-cmd"))
        self.assertEqual(b["peldanos"], ["nemotron", "gpt-oss"])
        self.assertIn(f"Pega {bid} y estos hallazgos", salida)
        self.assertIn("respuesta del segundo", salida)

    def modelos(self):
        return [c["model"] for c in self.cuerpos if "messages" in c]

    def test_gpt_oss_resuelve_lo_que_nemotron_no(self):
        self.verif, self.segundo = False, True
        codigo, salida, _ = self.correr()
        self.assertEqual((codigo, self.boletas()), (0, {}))
        self.assertIn("respuesta del segundo", salida)
        self.assertIn("gpt-oss:20b", self.modelos())
        self.assertEqual(self.cuerpos[-2], {"model": "gpt-oss:20b", "keep_alive": 0})  # libera la memoria
        with open(agentes.REGISTRO, encoding="utf-8") as fh:
            self.assertIn("gpt-oss", [json.loads(l)["nivel"] for l in fh])

    def test_las_cuentas_van_a_qwen(self):
        self.verif, self.ENCARGO = False, "calcular el presupuesto total de concreto sumando columnas, vigas y placas"
        codigo, _, _ = self.correr()
        self.assertEqual(codigo, 10)
        self.assertIn("qwen3:14b", self.modelos())
        self.assertNotIn("gpt-oss:20b", self.modelos())
        (_, b), = self.boletas().items()
        self.assertEqual(b["peldanos"], ["nemotron", "qwen3"])

    CUENTA = "calcular el presupuesto total de concreto: 48,489 metros cúbicos a 612.500 pesos"

    def _responden(self, **colas):
        """Respuestas en orden por modelo; una lista de expresiones son llamadas a `calcular`.
        El modelo verificador dice que sí a todo: lo que se rechace lo rechaza el código."""
        def falso(url, cuerpo, timeout):
            self.cuerpos.append(cuerpo)
            if "messages" not in cuerpo:
                return {}
            if cuerpo.get("format") == "json":
                return {"message": {"content": json.dumps({"ok": True, "motivo": ""})}, "eval_count": 1}
            r = colas["qwen" if cuerpo["model"] == "qwen3:14b" else "nemotron"].pop(0)
            if isinstance(r, list):
                return {"message": {"content": "", "tool_calls": [
                    {"function": {"name": "calcular", "arguments": {"expresion": x}}} for x in r]}, "eval_count": 1}
            return {"message": {"content": r}, "eval_count": 7}
        agentes._post_json, self.ENCARGO = falso, self.CUENTA

    BIEN = [["48.489*612500"], "Total: $29.699.513"]

    def test_la_calculadora_no_gasta_pasos_y_los_dos_coinciden(self):
        self._responden(nemotron=[["1+%d" % i] for i in range(9)] + self.BIEN, qwen=list(self.BIEN))
        codigo, salida, _ = self.correr()
        self.assertEqual(codigo, 0, salida)
        encargo_qwen = [c for c in self.cuerpos if c.get("model") == "qwen3:14b"][0]["messages"][1]["content"]
        self.assertNotIn("29.699", encargo_qwen)  # la hace sin ver la otra respuesta

    def test_si_no_coinciden_sube_con_los_dos_valores(self):
        self._responden(nemotron=[["48.489*612500*23"], "Son 683.088.788"], qwen=list(self.BIEN))
        codigo, salida, _ = self.correr()
        self.assertEqual(codigo, 10)
        self.assertIn("valores distintos", salida)
        self.assertIn("683.088.788", salida)
        self.assertIn("29.699.513", salida)

    def test_llamada_escrita_como_texto_se_calcula(self):
        self._responden(nemotron=['calcular("48.489*612500")', "Total: 29.699.513"], qwen=list(self.BIEN))
        self.assertEqual(self.correr()[0], 0)
        self.assertIn("48.489 metros cúbicos a 612500 pesos", str(self.cuerpos[0]))
        self.assertIn("= 29699512.5", str(self.cuerpos[1]))

    def test_cuenta_de_memoria_recibe_un_aviso(self):
        self._responden(nemotron=["Son 29.699.513"] + self.BIEN, qwen=list(self.BIEN))
        self.assertEqual(self.correr()[0], 0)
        self.assertIn("llamando la herramienta calcular", str(self.cuerpos[1]))

    def test_mala_o_mil_veces_mayor_no_pasa_aunque_el_modelo_la_apruebe(self):
        mala, miles = "48.489 × 612,500 = 29,655,625", "48.489 × 612.500 = 29.699.512.500"
        self._responden(nemotron=[["48.489*612500"], mala], qwen=[["48.489*612500"], miles])
        codigo, salida, _ = self.correr()
        self.assertEqual(codigo, 10)
        self.assertIn("la calculadora dio 29699512.5 y la respuesta no trae ese valor", salida)

    def test_qwen_corrige_con_el_resultado_del_codigo(self):
        self._responden(nemotron=list(self.BIEN), qwen=[
            ["48.489*612500"], "48.489 × 612,500 = 29,655,625", ["48.489*612500"], "48.489 × 612,500 = 29,699,512.5"])
        codigo, salida, _ = self.correr()
        self.assertEqual(codigo, 0, salida)
        self.assertIn("29,699,512.5", salida)

    def test_verificador_colgado_se_corta_y_se_repite(self):
        post, fallas, topes = agentes._post_json, [TimeoutError("colgado")], []

        def falso(url, cuerpo, timeout):
            if cuerpo.get("format") == "json":
                topes.append(timeout)
                if fallas:
                    raise fallas.pop()
            return post(url, cuerpo, timeout)
        agentes._post_json = falso
        self.assertEqual(self.correr()[0], 0)
        self.assertEqual(len(topes), 2)
        self.assertLessEqual(max(topes), agentes.LIMITE_VERIFICAR_S)

    def test_sin_segundo_modelo_la_boleta_lo_dice(self):
        self.verif, self.segundo = False, None
        codigo, salida, _ = self.correr()
        self.assertEqual(codigo, 10)
        self.assertIn("el segundo modelo local no pudo correr", salida)
        (_, b), = self.boletas().items()
        self.assertEqual(b["peldanos"], ["nemotron"])

    def test_nemotron_caido_emite_local_caido(self):
        self.error = urllib.error.URLError(ConnectionRefusedError("sin Ollama"))
        codigo, salida, _ = self.correr()
        self.assertEqual(codigo, 10)
        (_, b), = self.boletas().items()
        self.assertEqual(b["causa"], "local_caido")

    def test_timeout_emite_local_ocupado(self):
        self.error = socket.timeout("tiempo agotado")
        codigo, _, _ = self.correr()
        self.assertEqual(codigo, 10)
        (_, b), = self.boletas().items()
        self.assertEqual(b["causa"], "local_ocupado")

    def test_limite_de_150_segundos_es_local_ocupado(self):
        with mock.patch.object(agentes, "LIMITE_BOLETA_S", -1):  # el plazo ya pasó al empezar
            codigo, _, _ = self.correr()
        self.assertEqual(codigo, 10)
        (_, b), = self.boletas().items()
        self.assertEqual(b["causa"], "local_ocupado")

    def test_sin_tokens_medidos_no_emite_y_sale_con_1(self):
        self.verif = False
        self.eval_n = 0
        codigo, _, err = self.correr()
        self.assertEqual(codigo, 1)
        self.assertIn("eval_count", err)
        self.assertEqual(self.boletas(), {})

    def test_encargo_corto_es_error_2(self):
        salida, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(salida), contextlib.redirect_stderr(err):
            codigo = agentes.main(["boleta", "buscar archivos", "--dir", self.tmp.name])
        self.assertEqual(codigo, 2)
        self.assertEqual(self.cuerpos, [])


if __name__ == "__main__":
    unittest.main()
