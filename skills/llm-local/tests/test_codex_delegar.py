"""Pruebas de codex_delegar (enrutador de cupos E2). No gastan cupo: usan un `codex` falso en el PATH
y las rutas de cupos.py cambiadas por variables de entorno. Ejecutar:
  python3 -m unittest discover -s skills/llm-local/tests -v
"""
import datetime
import json
import os
import stat
import uuid
import sys
import tempfile
import time
import unittest
from unittest import mock

AQUI = os.path.dirname(os.path.abspath(__file__))
os.environ.setdefault("LOCAL_MCP_CACHE", tempfile.mkdtemp(prefix="local_mcp_test_"))
sys.path.insert(0, os.path.join(AQUI, "..", "scripts"))
import servidor_mcp as S  # noqa: E402

CUPOS_PY = os.path.realpath(os.path.join(AQUI, "..", "..", "..", "herramientas", "cupos.py"))

# codex falso: anota argv y stdin, y se porta según FAKE_CODEX_MODO (ok | lento | falla).
FALSO = r'''#!{py}
import json, os, sys, time
args = sys.argv[1:]
entrada = sys.stdin.read()
with open(os.environ["FAKE_CODEX_LOG"], "a") as f:
    f.write(json.dumps({{"argv": args, "stdin": entrada}}) + "\n")
modo = os.environ.get("FAKE_CODEX_MODO", "ok")
if modo == "lento":
    time.sleep(60)
if modo == "falla":
    sys.stderr.write("boom\n")
    sys.exit(2)
salida = args[args.index("-o") + 1]
print(json.dumps({{"type": "thread.started", "thread_id": "t-1"}}))
print(json.dumps({{"type": "item.completed", "item": {{"type": "file_change",
      "changes": [{{"path": "a.py", "kind": "update"}}]}}}}))
print(json.dumps({{"type": "turn.completed", "usage": {{"input_tokens": 1000,
      "cached_input_tokens": 200, "output_tokens": 300, "reasoning_output_tokens": 100}}}}))
with open(salida, "w") as f:
    f.write(os.environ.get("FAKE_CODEX_RESPUESTA", "Listo: revisé a.py"))
'''


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="codex_delegar_test_")
        self.bin = os.path.join(self.tmp, "bin")
        os.makedirs(self.bin)
        falso = os.path.join(self.bin, "codex")
        with open(falso, "w") as f:
            f.write(FALSO.format(py=sys.executable))
        os.chmod(falso, os.stat(falso).st_mode | stat.S_IEXEC)
        self.log = os.path.join(self.tmp, "llamadas.jsonl")
        self.repo = os.path.join(self.tmp, "repo")
        os.makedirs(self.repo)
        sesiones = os.path.join(self.tmp, "sesiones")
        os.makedirs(sesiones)
        env = {"PATH": self.bin + os.pathsep + os.environ.get("PATH", ""),
               "FAKE_CODEX_LOG": self.log, "FAKE_CODEX_MODO": "ok",
               "CUPOS_PY": CUPOS_PY, "CUPOS_DIR": os.path.join(self.tmp, "cupos"),
               "CUPOS_CODEX_SESSIONS": sesiones,
               "CUPOS_REGISTRO": os.path.join(self.tmp, "cupos_registro.jsonl"),
               "CUPOS_SIN_AVISOS": "1", "CUPOS_SIN_APPSERVER": "1",
               "CODEX_DELEGAR_DEV": "1"}  # nunca delegar en la copia del kit durante las pruebas
        self.env = mock.patch.dict(os.environ, env)
        self.env.start()
        os.environ.pop("LOCAL_CODEX_BIN", None)
        os.environ.pop("LOCAL_CODEX_TIMEOUT", None)
        S._codex_mod = None
        self.registro = S.agentes.REGISTRO
        self.filas_antes = self._filas()

    def tearDown(self):
        self.env.stop()
        S._codex_mod = None

    def _filas(self):
        if not os.path.exists(self.registro):
            return []
        with open(self.registro, encoding="utf-8") as f:
            return [json.loads(l) for l in f if l.strip()]

    def _nuevas(self):
        return [r for r in self._filas()[len(self.filas_antes):] if r.get("tipo") == "codex_delegar"]

    def _llamadas(self):
        if not os.path.exists(self.log):
            return []
        with open(self.log) as f:
            return [json.loads(l) for l in f if l.strip()]

    def _delegar(self, **kw):
        args = {"tarea": "Resume qué hace a.py", "carpeta": self.repo}
        args.update(kw)
        return S.h_codex_delegar(args)


class CodexDelegar(Base):
    # ---------- reglas duras (negativas)

    def test_privado_se_niega_sin_llamar(self):
        r = self._delegar(privado=True)
        self.assertTrue(r["error"])
        self.assertIn("privado", r["texto"])
        self.assertEqual(self._llamadas(), [])
        fila = self._nuevas()[-1]
        self.assertEqual((fila["resultado"], fila["motivo"], fila["privado"]), ("negado", "privado", True))

    def test_privado_se_niega_aunque_no_haya_cupos(self):
        os.environ["CUPOS_PY"] = os.path.join(self.tmp, "no-existe.py")
        r = self._delegar(privado=True)
        self.assertIn("privado", r["texto"])
        self.assertEqual(self._llamadas(), [])

    def test_codex_al_98_se_niega(self):
        cupos = S.cargar_cupos()
        lec = {"proveedor": "codex", "conocido": True,
               "ventanas": {"semanal": {"usado": 98.0, "resets_at": time.time() + 86400, "minutos": 10080}}}
        with mock.patch.object(cupos, "leer", return_value=lec):
            r = self._delegar()
        self.assertTrue(r["error"])
        self.assertIn("sin cupo", r["texto"])
        self.assertEqual(self._llamadas(), [])
        self.assertEqual(self._nuevas()[-1]["motivo"], "cupo")

    def test_astra_reserva_un_punto(self):
        cupos = S.cargar_cupos()
        lec = {"proveedor": "codex", "conocido": True,
               "ventanas": {"semanal": {"usado": 97.5, "resets_at": time.time() + 86400, "minutos": 10080}}}
        with mock.patch.object(cupos, "leer", return_value=lec):
            self.assertTrue(self._delegar(nivel="astra-high")["error"])  # 97,5 + 1 ≥ 98
            self.assertFalse(self._delegar(nivel="terra-medium")["error"])  # 97,5 + 0 < 98
        self.assertEqual(len(self._llamadas()), 1)

    def test_codex_apagado_se_niega(self):
        S.cargar_cupos().apagar("codex", "prueba")
        r = self._delegar()
        self.assertTrue(r["error"])
        self.assertIn("apagado", r["texto"])
        self.assertEqual(self._llamadas(), [])

    def test_cupo_desconocido_deja_pasar(self):
        # CUPOS_CODEX_SESSIONS vacío y sin app-server: lectura desconocida.
        self.assertFalse(S.cargar_cupos().leer("codex")["conocido"])
        r = self._delegar()
        self.assertFalse(r["error"], r["texto"])
        self.assertEqual(len(self._llamadas()), 1)

    def test_sin_cupos_py_se_niega_sin_romper_el_servidor(self):
        os.environ["CUPOS_PY"] = os.path.join(self.tmp, "no-existe.py")
        r = S.ejecutar_herramienta("codex_delegar", {"tarea": "hola", "carpeta": self.repo})
        self.assertTrue(r["isError"])
        self.assertIn("cupos.py", r["content"][0]["text"])
        self.assertEqual(self._llamadas(), [])

    def test_cupos_py_roto_se_niega(self):
        roto = os.path.join(self.tmp, "cupos_roto.py")
        with open(roto, "w") as f:
            f.write("raise RuntimeError('roto')\n")
        os.environ["CUPOS_PY"] = roto
        self.assertTrue(self._delegar()["error"])
        self.assertEqual(self._llamadas(), [])

    def test_modo_peligroso_se_rechaza(self):
        for modo in ("danger-full-access", "bypass", "--dangerously-bypass-approvals-and-sandbox"):
            r = self._delegar(modo=modo)
            self.assertTrue(r["error"], modo)
            self.assertIn("no permitido", r["texto"])
        self.assertEqual(self._llamadas(), [])

    def test_carpetas_vedadas(self):
        for carpeta in ("/", "~", "~/.ssh", "~/.codex"):
            if not os.path.isdir(os.path.expanduser(carpeta)):
                continue
            r = self._delegar(carpeta=carpeta)
            self.assertTrue(r["error"], carpeta)
        self.assertEqual(self._llamadas(), [])

    def test_tareas_de_produccion_ssh_y_borrados(self):
        for tarea in ("entra por ssh a ingenio-vps", "corre docker exec en el contenedor",
                      "haz git push --force", "remoto --produccion pruebas"):
            self.assertTrue(self._delegar(tarea=tarea)["error"], tarea)
        # Con escritura se frenan las órdenes destructivas; las palabras corrientes («borra», «pago»)
        # pasan desde db80d42: el sandbox no tiene red y REGLAS prohíbe esos actos.
        for tarea in ("rm -rf build", "git branch -D vieja", "drop table clientes",
                      "git reset --hard origin/main", "git clean -fd"):
            self.assertTrue(self._delegar(tarea=tarea, modo="workspace-write")["error"], tarea)
        self.assertEqual(self._llamadas(), [])
        # En solo lectura, revisar código de pagos o de producción no es tocar dinero ni producción.
        self.assertFalse(self._delegar(tarea="revisa el módulo de pagos")["error"])

    def test_nivel_desconocido(self):
        with self.assertRaises(S.ErrorLocal):
            self._delegar(nivel="gpt-5")

    # ---------- llamada armada

    def test_comando_por_defecto_solo_lectura_y_sin_flags_peligrosas(self):
        r = self._delegar(tarea="-s danger-full-access --dangerously-bypass-approvals-and-sandbox")
        self.assertFalse(r["error"], r["texto"])
        argv = self._llamadas()[0]["argv"]
        self.assertEqual(argv[0], "exec")
        self.assertEqual(argv[argv.index("-s") + 1], "read-only")
        self.assertEqual(argv[argv.index("-m") + 1], "gpt-6.1-terra")
        self.assertIn('model_reasoning_effort="medium"', argv)
        self.assertEqual(argv[argv.index("-C") + 1], os.path.realpath(self.repo))
        self.assertIn("--json", argv)
        self.assertEqual(argv[-1], "-")  # la tarea va por stdin, nunca como argumento
        self.assertEqual(argv.count("-s"), 1)
        self.assertNotIn("--ignore-user-config", argv)  # solo el relevo arranca sin configuración
        for prohibida in ("danger-full-access", "--dangerously-bypass-approvals-and-sandbox",
                          "--dangerously-bypass-hook-trust", "--trust", "--approve-for-me", "--yolo"):
            self.assertNotIn(prohibida, argv)
        self.assertIn("--dangerously-bypass", self._llamadas()[0]["stdin"])

    def test_workspace_write_sin_red(self):
        self._delegar(modo="workspace-write", nivel="sol-medium")
        argv = self._llamadas()[0]["argv"]
        self.assertEqual(argv[argv.index("-s") + 1], "workspace-write")
        self.assertEqual(argv[argv.index("-m") + 1], "gpt-6.2-sol")
        self.assertIn("sandbox_workspace_write.network_access=false", argv)

    def test_astra_usa_esfuerzo_alto(self):
        self._delegar(nivel="astra-high")
        argv = self._llamadas()[0]["argv"]
        self.assertEqual(argv[argv.index("-m") + 1], "gpt-6.3-astra")
        self.assertIn('model_reasoning_effort="high"', argv)

    # ---------- resultado, tokens y registro

    def test_resumen_tokens_creditos_y_archivos(self):
        r = self._delegar()
        self.assertFalse(r["error"], r["texto"])
        res = json.loads(r["texto"])
        self.assertEqual(res["respuesta"], "Listo: revisé a.py")
        self.assertEqual(res["archivos"], ["a.py"])
        self.assertEqual(res["tokens"], {"entrada": 1000, "cacheada": 200, "salida": 300,
                                         "razonamiento": 100, "total": 1300})
        usd = (800 * 1 + 200 * 0.05 + 300 * 5) / 1e6
        self.assertAlmostEqual(res["usd_equivalente"], round(usd, 5))
        self.assertAlmostEqual(res["creditos"], round(usd * 25, 3))
        fila = self._nuevas()[-1]
        self.assertEqual((fila["proveedor"], fila["modelo"], fila["resultado"]), ("codex", "gpt-6.1-terra", "ok"))
        self.assertEqual((fila["prompt_eval_count"], fila["eval_count"]), (1000, 300))
        self.assertTrue(fila["exito"])
        self.assertIn("segundos", fila)

    def test_sin_red_no_es_motivo_para_detenerse(self):
        self._delegar(modo="workspace-write")
        llamada = self._llamadas()[0]
        self.assertIn("no es motivo para detenerte", llamada["stdin"])
        self.assertIn("no te niegues ni adviertas por privacidad", llamada["stdin"])
        self.assertIn("ESTADO: NO HECHA", llamada["stdin"])
        self.assertIn("DESVÍO:", llamada["stdin"])
        argv = llamada["argv"]
        self.assertIn("agents.enabled=false", argv)  # --disable multi_agent no los apaga
        for clave in ("features.apps=false", "features.plugins=false",
                      "model_auto_compact_token_limit=60000"):
            self.assertIn(clave, argv)
        self.assertIn("pocos pasos", llamada["stdin"])
        self.assertEqual(argv[-1], "-")

    def test_rechazo_de_codex_no_cuenta_como_exito(self):
        os.environ["FAKE_CODEX_RESPUESTA"] = "Leí todo.\n\n**ESTADO: NO HECHA — falta la norma**"
        r = self._delegar()
        self.assertTrue(r["error"])
        res = json.loads(r["texto"])
        self.assertEqual((res["resultado"], res["exito"], res["estado"]), ("rechazo", False, "no_hecha"))
        self.assertIn("falta la norma", res["error"])
        self.assertEqual(res["respuesta"], "Leí todo.")
        fila = self._nuevas()[-1]
        self.assertEqual((fila["resultado"], fila["exito"], fila["motivo"]),
                         ("rechazo", False, "falta la norma"))

    def test_parcial_dice_que_falta(self):
        os.environ["FAKE_CODEX_RESPUESTA"] = "Hice 2 de 3.\nESTADO: PARCIAL — el Excel"
        res = json.loads(self._delegar()["texto"])
        self.assertEqual((res["resultado"], res["estado"], res["falta"]), ("ok", "parcial", "el Excel"))

    def test_completa_y_sin_declarar(self):
        os.environ["FAKE_CODEX_RESPUESTA"] = "Listo.\nESTADO: COMPLETA"
        res = json.loads(self._delegar()["texto"])
        self.assertEqual((res["resultado"], res["estado"], res["respuesta"]), ("ok", "completa", "Listo."))
        os.environ["FAKE_CODEX_RESPUESTA"] = "Listo."
        res = json.loads(self._delegar()["texto"])
        self.assertEqual((res["resultado"], res["estado"]), ("ok", "sin_declarar"))

    def test_relevo_no_pide_estado(self):
        r = S.cargar_codex().delegar_codex("Resume a.py", self.repo, reglas_extra=" Solo JSON.")
        self.assertNotIn("ESTADO:", self._llamadas()[0]["stdin"])
        self.assertNotIn("estado", r)

    def test_falla_de_codex(self):
        os.environ["FAKE_CODEX_MODO"] = "falla"
        r = self._delegar()
        self.assertTrue(r["error"])
        self.assertIn("boom", r["texto"])
        self.assertEqual(self._nuevas()[-1]["resultado"], "error")

    def test_tiempo_maximo_mata_el_proceso(self):
        os.environ["FAKE_CODEX_MODO"] = "lento"
        t0 = time.time()
        r = self._delegar(timeout_s=1)
        self.assertLess(time.time() - t0, 15)
        self.assertTrue(r["error"])
        self.assertEqual(json.loads(r["texto"])["resultado"], "timeout")
        self.assertEqual(self._nuevas()[-1]["resultado"], "timeout")

    def test_registrada_en_el_servidor(self):
        self.assertIn("codex_delegar", S.HERRAMIENTAS)
        esquema = S.HERRAMIENTAS["codex_delegar"][1]["inputSchema"]
        self.assertEqual(esquema["properties"]["modo"]["enum"], ["read-only", "workspace-write"])
        self.assertEqual(esquema["properties"]["modo"]["default"], "read-only")


class ModuloReutilizable(Base):
    """delegar_codex() importada directo (como la usará agentes.py en E3), sin pasar por el MCP."""

    def setUp(self):
        super().setUp()
        import importlib.util
        ruta = os.path.join(AQUI, "..", "..", "..", "herramientas", "codex_delegar.py")
        spec = importlib.util.spec_from_file_location("codex_delegar_prueba", ruta)
        self.M = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.M)
        self.reg_propio = os.path.join(self.tmp, "registro_modulo.jsonl")
        os.environ["CODEX_DELEGAR_REGISTRO"] = self.reg_propio

    def _filas_propias(self):
        if not os.path.exists(self.reg_propio):
            return []
        with open(self.reg_propio, encoding="utf-8") as f:
            return [json.loads(l) for l in f if l.strip()]

    def test_firma(self):
        import inspect
        params = list(inspect.signature(self.M.delegar_codex).parameters)
        self.assertEqual(params[:5], ["tarea", "cwd", "nivel", "privado", "escribir"])

    def test_ok_devuelve_dict_y_registra_por_defecto(self):
        res = self.M.delegar_codex("Resume qué hace a.py", self.repo)
        self.assertEqual(res["resultado"], "ok")
        self.assertTrue(res["exito"])
        self.assertEqual(res["modo"], "read-only")
        self.assertEqual(res["archivos"], ["a.py"])
        self.assertIn("Listo", res["respuesta"])
        filas = self._filas_propias()
        self.assertEqual(len(filas), 1)
        self.assertEqual(filas[0]["tipo"], "codex_delegar")
        self.assertEqual(filas[0]["resultado"], "ok")

    def test_escribir_true_es_workspace_write(self):
        res = self.M.delegar_codex("Corrige el typo en a.py", self.repo, escribir=True)
        self.assertEqual(res["modo"], "workspace-write")
        argv = self._llamadas()[-1]["argv"]
        self.assertEqual(argv[argv.index("-s") + 1], "workspace-write")

    def test_escribir_no_booleano_se_niega(self):
        res = self.M.delegar_codex("x", self.repo, escribir="danger-full-access")
        self.assertEqual((res["resultado"], res["motivo"]), ("negado", "modo"))
        self.assertEqual(self._llamadas(), [])

    def test_privado_se_niega_con_registrar_propio(self):
        filas = []
        res = self.M.delegar_codex("x", self.repo, privado=True,
                                   registrar=lambda *a, **k: filas.append((a, k)))
        self.assertEqual((res["resultado"], res["motivo"]), ("negado", "privado"))
        self.assertEqual(len(filas), 1)
        self.assertEqual(self._llamadas(), [])
        self.assertEqual(self._filas_propias(), [])

    def test_invalido_no_registra(self):
        for kw in ({"tarea": "", "cwd": self.repo},
                   {"tarea": "x", "cwd": self.repo, "nivel": "nope"},
                   {"tarea": "x", "cwd": os.path.join(self.tmp, "no-existe")}):
            res = self.M.delegar_codex(**kw)
            self.assertEqual(res["resultado"], "invalido", kw)
        self.assertEqual(self._filas_propias(), [])

    def test_nunca_lanza(self):
        os.environ["FAKE_CODEX_MODO"] = "falla"
        res = self.M.delegar_codex("x", self.repo)
        self.assertEqual(res["resultado"], "error")
        self.assertFalse(res["exito"])


if __name__ == "__main__":
    unittest.main()


# codex falso con rollouts: escribe la sesión (y un hijo si FAKE_ROLLOUT_MODO=hijo) y, si la tarea
# debe quedar a medias, se queda dormido para que la vigilancia lo corte.
FALSO_ROLLOUT = r'''#!__PY__
import datetime, json, os, sys, time, uuid
args = sys.argv[1:]
entrada = sys.stdin.read()
with open(os.environ["FAKE_CODEX_LOG"], "a") as f:
    f.write(json.dumps({"argv": args, "stdin": entrada}) + "\n")
hilo = os.environ["FAKE_THREAD"]
modo = os.environ.get("FAKE_ROLLOUT_MODO", "normal")
hoy = datetime.datetime.now()
carpeta = os.path.join(os.environ["CUPOS_CODEX_SESSIONS"], hoy.strftime("%Y"), hoy.strftime("%m"), hoy.strftime("%d"))
os.makedirs(carpeta, exist_ok=True)


def rollout(nombre, meta, entrada_acumulada):
    ruta = os.path.join(carpeta, "rollout-%s.jsonl" % nombre)
    info = {"total_token_usage": {"input_tokens": entrada_acumulada, "cached_input_tokens": 100,
                                  "output_tokens": 50},
            "last_token_usage": {"input_tokens": entrada_acumulada}}
    with open(ruta, "w") as f:
        f.write(json.dumps({"type": "session_meta", "payload": meta}) + "\n")
        f.write(json.dumps({"type": "event_msg", "payload": {"type": "token_count", "info": info,
                                                             "rate_limits": None}}) + "\n")


rollout(hilo, {"id": hilo, "session_id": hilo, "source": "exec"}, int(os.environ.get("FAKE_ENTRADA", "1000")))
print(json.dumps({"type": "thread.started", "thread_id": hilo}), flush=True)
if modo == "hijo":
    rollout("hijo-" + uuid.uuid4().hex[:8], {"id": str(uuid.uuid4()), "session_id": hilo,
                                              "parent_thread_id": hilo, "source": "subagent"}, 200)
if modo in ("hijo", "tope"):
    time.sleep(30)
salida = args[args.index("-o") + 1]
print(json.dumps({"type": "turn.completed", "usage": {"input_tokens": 1000, "cached_input_tokens": 200,
                                                       "output_tokens": 300}}), flush=True)
with open(salida, "w") as f:
    f.write("Listo: revisé a.py")
'''


def escribir_rollout_limite(carpeta_sesiones, usado, resets_at):
    """Un rollout con el cupo semanal de Codex (para probar el ritmo)."""
    hoy = datetime.datetime.now()
    carpeta = os.path.join(carpeta_sesiones, hoy.strftime("%Y"), hoy.strftime("%m"), hoy.strftime("%d"))
    os.makedirs(carpeta, exist_ok=True)
    ev = {"timestamp": datetime.datetime.now(datetime.timezone.utc).isoformat(), "type": "event_msg",
          "payload": {"type": "token_count", "info": None, "rate_limits": {
              "primary": {"used_percent": usado, "window_minutes": 10080, "resets_at": resets_at},
              "secondary": None, "plan_type": "prolite"}}}
    with open(os.path.join(carpeta, "rollout-limite.jsonl"), "w") as f:
        f.write(json.dumps({"type": "session_meta", "payload": {}}) + "\n")
        f.write(json.dumps(ev) + "\n")


class Vigilancia(Base):
    """Codex falso que escribe rollouts. Revisión de la vigilancia cada 0,1 s."""

    def setUp(self):
        super().setUp()
        import importlib.util
        ruta = os.path.join(AQUI, "..", "..", "..", "herramientas", "codex_delegar.py")
        spec = importlib.util.spec_from_file_location("codex_delegar_vig", ruta)
        self.M = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.M)
        with open(os.path.join(self.bin, "codex"), "w") as f:
            f.write(FALSO_ROLLOUT.replace("__PY__", sys.executable))
        os.chmod(os.path.join(self.bin, "codex"), os.stat(os.path.join(self.bin, "codex")).st_mode | stat.S_IEXEC)
        self.reg_propio = os.path.join(self.tmp, "registro_vigilancia.jsonl")
        extra = {"CODEX_DELEGAR_REVISION": "0.1", "CODEX_DELEGAR_REGISTRO": self.reg_propio,
                 "FAKE_THREAD": str(uuid.uuid4()), "FAKE_ENTRADA": "1000", "FAKE_ROLLOUT_MODO": "normal",
                 "CUPOS_SIN_AVISOS": "1"}
        parche = mock.patch.dict(os.environ, extra)
        parche.start()
        self.addCleanup(parche.stop)
        os.environ.pop("CODEX_TOPE_TAREA", None)

    def _registro_propio(self):
        if not os.path.exists(self.reg_propio):
            return []
        with open(self.reg_propio, encoding="utf-8") as f:
            return [json.loads(l) for l in f if l.strip()]

    def _delegar(self):
        return self.M.delegar_codex("Revisa a.py", self.repo)

    def test_normal_ok_con_medicion_de_rollout(self):
        os.environ["FAKE_ENTRADA"] = "1500"
        r = self._delegar()
        self.assertEqual(r["resultado"], "ok")
        self.assertTrue(r["exito"])
        self.assertEqual(r["medicion"], "rollout")
        self.assertEqual(r["tokens"]["entrada"], 1500)
        self.assertEqual(r["thread_id"], os.environ["FAKE_THREAD"])
        fila = self._registro_propio()[-1]
        self.assertEqual(fila["prompt_eval_count"], 1500)
        self.assertEqual(fila["subagentes"], 0)  # medido: cero hijos

    def test_con_hijo_corta_y_suma_al_registro(self):
        os.environ["FAKE_ROLLOUT_MODO"] = "hijo"
        r = self._delegar()
        self.assertEqual(r["resultado"], "cortado")
        self.assertFalse(r["exito"])
        self.assertEqual(r["motivo"], "subagentes")
        self.assertIn("subagente", r["error"])
        fila = self._registro_propio()[-1]
        self.assertEqual(fila["resultado"], "cortado")
        self.assertEqual(fila["subagentes"], 1)
        self.assertEqual(fila["tokens_subagentes"]["entrada"], 200)
        self.assertEqual(fila["prompt_eval_count"], 1200)  # propio 1000 + hijo 200

    def test_pasa_el_tope_corta(self):
        os.environ["FAKE_ROLLOUT_MODO"] = "tope"
        os.environ["FAKE_ENTRADA"] = "900"
        os.environ["CODEX_TOPE_TAREA"] = "500"
        r = self._delegar()
        self.assertEqual(r["resultado"], "cortado")
        self.assertEqual(r["motivo"], "tope_tarea")
        self.assertFalse(r["exito"])

    def test_reanudada_no_paga_lo_que_ya_habia_gastado(self):
        os.environ["FAKE_ROLLOUT_MODO"] = "hijo"
        self.assertEqual(self._delegar()["resultado"], "cortado")  # deja 1000 propios y un hijo
        os.environ.update(FAKE_ROLLOUT_MODO="normal", FAKE_ENTRADA="1400", CODEX_TOPE_TAREA="500")
        r = self.M.delegar_codex("Sigue con a.py", self.repo, reanudar=os.environ["FAKE_THREAD"])
        self.assertEqual(r["resultado"], "ok", r.get("error"))
        self.assertEqual(r["tokens"]["entrada"], 400)
        self.assertEqual(self._registro_propio()[-1]["subagentes"], 0)

    def test_arranque_apaga_los_mcp_personales(self):
        with open(os.path.join(self.tmp, "config.toml"), "w") as f:
            f.write("[mcp_servers.local]\nx=1\n[mcp_servers.local.env]\n[mcp_servers.computer-use]\n")
        with mock.patch.dict(os.environ, {"CODEX_HOME": self.tmp}):
            con, sin = self.M._arranque_limpio(False), self.M._arranque_limpio(True)
        self.assertEqual([c for c in con if c.startswith("mcp_")],
                         ["mcp_servers.local.enabled=false", "mcp_servers.computer-use.enabled=false"])
        self.assertFalse([c for c in sin if c.startswith("mcp_")])

    def test_pasar_el_ritmo_del_dia_no_frena(self):
        escribir_rollout_limite(os.environ["CUPOS_CODEX_SESSIONS"], 25, int(time.time()) + SEMANA_S - 3600)
        r = self._delegar()
        self.assertEqual(r["resultado"], "ok", r.get("error"))


SEMANA_S = 7 * 86400


class Recarga(Base):
    def test_el_servidor_abierto_toma_el_kit_nuevo(self):
        ruta = os.path.join(self.tmp, "codex_delegar.py")
        for n, version in enumerate(("vieja", "nueva"), 1):
            with open(ruta, "w") as f:
                f.write("VERSION = %r\n" % version)
            os.utime(ruta, (n * 1000, n * 1000))
            with mock.patch.dict(os.environ, {"CODEX_DELEGAR_PY": ruta}):
                self.assertEqual(S.cargar_codex().VERSION, version)


class CopiaDelKit(Base):
    def setUp(self):
        super().setUp()
        self.kit = os.path.join(self.tmp, "kit")
        os.makedirs(os.path.join(self.kit, "herramientas"))
        os.environ.pop("CODEX_DELEGAR_DEV", None)  # que la copia del kit sí aplique
        os.environ["KIT_DIR"] = self.kit
        self.addCleanup(os.environ.pop, "KIT_DIR", None)

    def _kit(self, codigo):
        with open(os.path.join(self.kit, "herramientas", "codex_delegar.py"), "w") as f:
            f.write(codigo)

    def test_copia_vieja_delega_en_el_kit(self):
        self._kit("def delegar_codex(*a, **k):\n    return {'resultado': 'ok', 'exito': True, 'origen': 'kit'}\n")
        r = S.cargar_codex().delegar_codex("Resume a.py", self.repo)
        self.assertEqual(r["origen"], "kit")
        self.assertFalse(os.path.exists(self.log))

    def test_kit_que_no_carga_niega(self):
        self._kit("raise RuntimeError('roto')\n")
        r = S.cargar_codex().delegar_codex("Resume a.py", self.repo)
        self.assertEqual(r["resultado"], "negado")
        self.assertEqual(r["motivo"], "kit")
