"""Pruebas de los hooks de cupos (E6): hooks/cupos-agente.py (PreToolUse) y hooks/cupos-turno.py
(UserPromptSubmit + relevo). Corren los hooks como subprocesos con JSON y cupos sintéticos."""
import datetime
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
AGENTE = os.path.join(RAIZ, "hooks", "cupos-agente.py")
TURNO = os.path.join(RAIZ, "hooks", "cupos-turno.py")


def _cargar_escalera():
    """herramientas/escalera.py (boletas), cargado como lo carga el hook."""
    spec = importlib.util.spec_from_file_location("escalera_pruebas", os.path.join(RAIZ, "herramientas", "escalera.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = self.tmp.name
        self.estado = os.path.join(d, "estado")
        os.makedirs(self.estado)
        self.registro = os.path.join(d, "registro.jsonl")
        self.env = dict(os.environ)
        for k in ("CUPOS_PY",):
            self.env.pop(k, None)
        self.env.update({
            "CUPOS_DIR": self.estado,
            "CUPOS_CODEX_SESSIONS": os.path.join(d, "sessions"),
            "CUPOS_REGISTRO": self.registro,
            "CUPOS_SIN_AVISOS": "1",
            "CUPOS_SIN_APPSERVER": "1",
            "CUPOS_SIN_RELEVO_CODEX": "1",
            "CLAUDE_CONFIG_DIR": os.path.join(d, "claude"),
        })
        self.ahora = time.time()
        self.cwd = os.path.join(d, "fuera")  # carpeta que no es repo
        os.makedirs(self.cwd)

    def tearDown(self):
        self.tmp.cleanup()

    # ── cupos sintéticos ──
    def claude(self, cinco, semana=10):
        datos = {"rate_limits": {
            "five_hour": {"used_percentage": cinco, "resets_at": int(self.ahora + 3600)},
            "seven_day": {"used_percentage": semana, "resets_at": int(self.ahora + 5 * 86400)}},
            "escrito": int(self.ahora)}
        with open(os.path.join(self.estado, "claude.json"), "w") as fh:
            json.dump(datos, fh)

    def interruptor(self, crudo):
        with open(os.path.join(self.estado, "interruptor.json"), "w") as fh:
            fh.write(crudo if isinstance(crudo, str) else json.dumps(crudo))

    # ── correr hooks ──
    def correr(self, script, entrada):
        r = subprocess.run([sys.executable, script], input=json.dumps(entrada), capture_output=True,
                           text=True, env=self.env, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout.strip()

    def herramienta(self, nombre):
        return self.correr(AGENTE, {"hook_event_name": "PreToolUse", "tool_name": nombre, "tool_input": {},
                                    "session_id": "s1", "cwd": self.cwd})

    def turno(self, cwd=None, prompt="sigue", transcript=None, sesion="sesion-1234"):
        return self.correr(TURNO, {"hook_event_name": "UserPromptSubmit", "prompt": prompt, "session_id": sesion,
                                   "cwd": cwd or self.cwd, "transcript_path": transcript})

    def negado(self, salida):
        self.assertTrue(salida, "debía negar")
        hso = json.loads(salida)["hookSpecificOutput"]
        self.assertEqual(hso["hookEventName"], "PreToolUse")
        self.assertEqual(hso["permissionDecision"], "deny")
        self.assertIn("codex_delegar", hso["permissionDecisionReason"])
        return hso["permissionDecisionReason"]

    def contexto(self, salida):
        self.assertTrue(salida, "debía inyectar contexto")
        hso = json.loads(salida)["hookSpecificOutput"]
        self.assertEqual(hso["hookEventName"], "UserPromptSubmit")
        return hso["additionalContext"]

    def aviso_agente(self, salida):
        self.assertTrue(salida, "debía inyectar contexto")
        hso = json.loads(salida)["hookSpecificOutput"]
        self.assertNotIn("permissionDecision", hso)
        return hso["additionalContext"]

    def relevos(self):
        if not os.path.exists(self.registro):
            return []
        with open(self.registro) as fh:
            return [l for l in map(json.loads, fh) if l.get("accion") == "relevo"]


class Encendido(Base):
    def test_claude_con_cupo_bash_y_read_pasan_y_agent_avisa(self):
        self.claude(40)
        for h in ("Bash", "Read"):
            self.assertEqual(self.herramienta(h), "")
        for h in ("Agent", "Task"):  # sin boleta, en observar: recordatorio, nunca negación
            self.assertIn("boleta", self.aviso_agente(self.herramienta(h)))
        self.assertEqual(self.turno(), "")

    def test_cupo_desconocido_todo_pasa(self):
        # sin claude.json: la lectura es desconocida y desconocido nunca apaga
        self.assertNotIn("permissionDecision", self.herramienta("Agent"))
        self.assertEqual(self.turno(), "")

    def test_claude_json_roto_todo_pasa(self):
        with open(os.path.join(self.estado, "claude.json"), "w") as fh:
            fh.write("{roto")
        self.assertNotIn("permissionDecision", self.herramienta("Agent"))
        self.assertEqual(self.turno(), "")

    def test_interruptor_roto_todo_pasa(self):
        self.interruptor("{esto no es json")
        self.claude(50)
        self.assertNotIn("permissionDecision", self.herramienta("Agent"))
        self.assertEqual(self.turno(), "")

    def test_sin_cupos_py_falla_abierto(self):
        self.claude(99)
        self.env["CUPOS_PY"] = os.path.join(self.tmp.name, "no-existe.py")
        self.assertNotIn("permissionDecision", self.herramienta("Agent"))
        self.assertEqual(self.turno(), "")

    def test_entrada_ilegible_falla_abierto(self):
        self.claude(99)
        r = subprocess.run([sys.executable, AGENTE], input="no es json", capture_output=True, text=True,
                           env=self.env, timeout=30)
        self.assertEqual((r.returncode, r.stdout), (0, ""))

    def test_forzado_encendido_deja_pasar_agent(self):
        self.claude(99)
        self.interruptor({"proveedores": {"claude": {"estado": "encendido", "forzado": True, "motivo": "forzado: a mano"}}})
        self.assertNotIn("permissionDecision", self.herramienta("Agent"))
        ctx = self.contexto(self.turno())  # ≥ 90 %: avisa, pero sin relevo
        self.assertNotIn("TRASPASO", ctx)
        self.assertEqual(self.relevos(), [])

    def test_hook_apagado_por_archivo(self):
        self.claude(99)
        os.makedirs(os.path.join(self.env["CLAUDE_CONFIG_DIR"], "apagar-hooks"))
        for nombre in ("cupos-agente", "cupos-turno"):
            open(os.path.join(self.env["CLAUDE_CONFIG_DIR"], "apagar-hooks", nombre), "w").close()
        self.assertEqual(self.herramienta("Agent"), "")
        self.assertEqual(self.turno(), "")


class Apagado(Base):
    def test_lectura_98_niega_agent_y_task_y_deja_lo_demas(self):
        self.claude(98.5)
        motivo = self.negado(self.herramienta("Agent"))
        self.assertIn("5h al 98", motivo)
        self.assertIn("privado", motivo)
        self.negado(self.herramienta("Task"))
        for h in ("Bash", "Read", "Edit"):
            self.assertEqual(self.herramienta(h), "")
        self.assertNotIn("permissionDecision", self.herramienta("mcp__local__codex_delegar"))

    def test_interruptor_apagado_niega_aunque_la_lectura_sea_baja(self):
        self.claude(20)
        self.interruptor({"proveedores": {"claude": {"estado": "apagado", "motivo": "forzado: a mano",
                                                     "resets_at": int(self.ahora + 7200)}}})
        motivo = self.negado(self.herramienta("Agent"))
        self.assertIn("forzado: a mano", motivo)
        ctx = self.contexto(self.turno())
        self.assertIn("codex_delegar", ctx)
        self.assertIn("solo si él lo pide", ctx)
        self.assertEqual(self.relevos(), [])  # apagado manual sin lectura ≥ 98: sin relevo

    def test_apagado_inyecta_contexto(self):
        self.claude(99)
        ctx = self.contexto(self.turno())
        self.assertIn("sin cupo", ctx)
        self.assertIn("codex_delegar", ctx)
        self.assertIn("privado", ctx)
        self.assertIn("quedan 1%", ctx.replace(" %", "%"))
        self.assertIn("se reinicia el", ctx)
        self.assertLess(len(ctx), 1500)

    def test_al_91_avisa_pero_no_niega(self):
        self.claude(91)
        self.assertNotIn("permissionDecision", self.herramienta("Agent"))
        ctx = self.contexto(self.turno())
        self.assertIn("Queda poco", ctx)
        self.assertNotIn("TRASPASO", ctx)

    def test_al_89_no_inyecta(self):
        self.claude(89)
        self.assertEqual(self.turno(), "")

    def test_codex_sin_cupo_lo_dice(self):
        self.claude(99)
        self.interruptor({"proveedores": {"codex": {"estado": "apagado", "motivo": "sin cupo"}}})
        ctx = self.contexto(self.turno())
        self.assertIn("Codex también está sin cupo", ctx)


class Relevo(Base):
    def repo(self):
        raiz = os.path.join(self.tmp.name, "repo")
        os.makedirs(raiz)
        g = lambda *a: subprocess.run(["git", "-C", raiz] + list(a), check=True, capture_output=True)
        g("init", "-q", "-b", "claude/prueba")
        g("-c", "user.email=p@p", "-c", "user.name=p", "commit", "-q", "--allow-empty", "-m", "inicio")
        with open(os.path.join(raiz, "modulo.py"), "w") as fh:
            fh.write("x = 1\n")
        return raiz

    def transcript(self):
        ruta = os.path.join(self.tmp.name, "t.jsonl")
        evs = [
            {"type": "user", "message": {"role": "user", "content": "Arregla el cálculo de la viga"}},
            {"type": "assistant", "message": {"role": "assistant", "content": [
                {"type": "text", "text": "Voy con el cálculo."},
                {"type": "tool_use", "name": "TodoWrite", "input": {"todos": [
                    {"content": "Leer el módulo", "status": "completed"},
                    {"content": "Corregir la fórmula", "status": "in_progress"},
                    {"content": "Correr pruebas", "status": "pending"}]}}]}},
            {"type": "user", "message": {"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": "x", "content": "salida larga"}]}},
            {"type": "user", "message": {"role": "user", "content": "<system-reminder>ruido</system-reminder>"}},
        ]
        with open(ruta, "w") as fh:
            fh.write("\n".join(json.dumps(e) for e in evs) + "\nlinea rota\n")
        return ruta

    def test_cruzar_98_escribe_traspaso_una_sola_vez(self):
        raiz = self.repo()
        self.claude(98.2)
        ctx = self.contexto(self.turno(cwd=raiz, prompt="y ahora la columna", transcript=self.transcript()))
        traspaso = os.path.join(raiz, "TRASPASO.md")
        self.assertIn(traspaso, ctx)
        with open(traspaso) as fh:
            texto = fh.read()
        for esperado in ("relevo-cupos:inicio", "relevo-cupos:fin", "claude/prueba", "modulo.py",
                         "y ahora la columna",
                         "sesion-1234"):
            self.assertIn(esperado, texto)
        for anterior in ("Arregla el cálculo de la viga", "Voy con el cálculo", "Corregir la fórmula"):
            self.assertNotIn(anterior, texto)
        self.assertNotIn("ruido", texto)
        self.assertNotIn("salida larga", texto)
        self.assertEqual(len(self.relevos()), 1)
        with open(os.path.join(self.estado, "relevo.json")) as fh:
            marcas = json.load(fh)
        self.assertEqual(len(marcas["hechos"]), 1)

        # turnos siguientes: no reescribe ni vuelve a avisar, pero sigue diciendo dónde está
        mtime = os.path.getmtime(traspaso)
        ctx2 = self.contexto(self.turno(cwd=raiz, prompt="otra cosa"))
        self.assertIn(traspaso, ctx2)
        self.assertEqual(os.path.getmtime(traspaso), mtime)
        self.assertEqual(len(self.relevos()), 1)

    def test_conserva_un_traspaso_existente(self):
        raiz = self.repo()
        with open(os.path.join(raiz, "TRASPASO.md"), "w") as fh:
            fh.write("# Traspaso de la etapa 3\n\nContenido previo.\n")
        self.claude(99)
        self.turno(cwd=raiz)
        with open(os.path.join(raiz, "TRASPASO.md")) as fh:
            texto = fh.read()
        self.assertTrue(texto.startswith("<!-- relevo-cupos:inicio -->"))
        self.assertIn("Contenido previo.", texto)
        self.assertEqual(texto.count("relevo-cupos:inicio"), 1)

    def test_nueva_ventana_reemplaza_el_bloque(self):
        raiz = self.repo()
        self.claude(99)
        self.turno(cwd=raiz)
        self.ahora += 10  # otra ventana: otro resets_at
        self.claude(99)
        self.turno(cwd=raiz)
        with open(os.path.join(raiz, "TRASPASO.md")) as fh:
            self.assertEqual(fh.read().count("relevo-cupos:inicio"), 1)
        self.assertEqual(len(self.relevos()), 2)

    def test_fuera_de_un_repo_va_a_la_carpeta_de_estado(self):
        self.claude(99)
        ctx = self.contexto(self.turno(sesion="abcdef123456"))
        ruta = os.path.join(self.estado, "traspasos", "TRASPASO-abcdef12.md")
        self.assertTrue(os.path.exists(ruta))
        self.assertIn(ruta, ctx)

    def test_al_97_no_hay_relevo(self):
        raiz = self.repo()
        self.claude(97)
        self.turno(cwd=raiz)
        self.assertFalse(os.path.exists(os.path.join(raiz, "TRASPASO.md")))


class Escalera(Base):
    """Compuerta de boletas (herramientas/escalera.py): con cupo, cada agente de Claude exige una boleta."""
    ENCARGO = "revisar los archivos de configuración del proyecto para encontrar claves duplicadas"
    PROMPT = "Hay que revisar los archivos de configuración del proyecto para encontrar claves duplicadas."

    def setUp(self):
        super().setUp()
        self.env.pop("CLAUDE_CODE_SUBAGENT_MODEL", None)
        self.claude(10)
        self.interruptor({"proveedores": {"claude": {"estado": "encendido"}}})
        self.previo_dir = os.environ.get("CUPOS_DIR")
        os.environ["CUPOS_DIR"] = self.estado  # el módulo de boletas lee CUPOS_DIR al llamarse
        self.E = _cargar_escalera()

    def tearDown(self):
        if self.previo_dir is None:
            os.environ.pop("CUPOS_DIR", None)
        else:
            os.environ["CUPOS_DIR"] = self.previo_dir
        super().tearDown()

    # ── ayudas ──
    def boleta(self, sesion="s1", peldanos=("nemotron",), creada=None):
        bid = self.E.emitir(self.ENCARGO, sesion, "fallo_local", motivo="prueba", eval_count=5,
                            peldanos=peldanos)
        if creada is not None:
            datos = self.boletas()
            datos[bid]["creada"] = creada
            with open(os.path.join(self.estado, "boletas.json"), "w") as fh:
                json.dump(datos, fh)
        return bid

    def codex_intentado(self, resultado="error", sesion="s1"):
        """Una fila de Codex posterior a la boleta: el peldaño anterior a Sonnet ya se probó."""
        fila = {"fecha": datetime.datetime.fromtimestamp(time.time() + 1).astimezone().isoformat(),
                "evento": "delegar", "proveedor": "codex", "resultado": resultado, "sesion": sesion}
        with open(self.registro, "a") as fh:
            fh.write(json.dumps(fila) + "\n")

    def haiku_hace(self, bid, segundos):
        datos = self.boletas()
        for uso in datos[bid]["usos"]:
            if uso["peldano"] == "haiku":
                uso["momento"] = time.time() - segundos
        with open(os.path.join(self.estado, "boletas.json"), "w") as fh:
            json.dump(datos, fh)

    def boletas(self):
        with open(os.path.join(self.estado, "boletas.json")) as fh:
            return json.load(fh)

    def uso(self, nombre, entrada):
        return json.dumps({"message": {"content": [{"type": "tool_use", "id": "t1", "name": nombre,
                                                     "input": entrada}]}}, separators=(",", ":"))

    def agente(self, prompt, tipo="explorador", modelo="haiku", nombre="Agent", sesion="s1", transcript=None):
        if nombre == "Workflow":
            ti = {"script": prompt}
        else:
            ti = {"subagent_type": tipo, "description": "buscar X", "prompt": prompt}
            if modelo is not None:
                ti["model"] = modelo
        entrada = {"hook_event_name": "PreToolUse", "tool_name": nombre, "tool_input": ti,
                   "session_id": sesion, "cwd": self.cwd}
        if transcript:
            entrada["transcript_path"] = transcript
        return self.correr(AGENTE, entrada)

    def negado(self, salida):
        self.assertTrue(salida, "debía negar")
        hso = json.loads(salida)["hookSpecificOutput"]
        self.assertEqual(hso["hookEventName"], "PreToolUse")
        self.assertEqual(hso["permissionDecision"], "deny")
        return hso["permissionDecisionReason"]

    def aviso(self, salida):
        self.assertTrue(salida, "debía inyectar contexto")
        hso = json.loads(salida)["hookSpecificOutput"]
        self.assertNotIn("permissionDecision", hso)
        return hso["additionalContext"]

    def filas(self, accion=None):
        if not os.path.exists(self.registro):
            return []
        with open(self.registro) as fh:
            todas = [l for l in map(json.loads, fh) if l.get("evento") == "escalera"]
        return [f for f in todas if accion is None or f["accion"] == accion]

    def modo(self, m):
        self.E.poner_modo(m)

    # ── boletas ──
    def test_llamadas_viejas_a_local_y_codex_no_sirven(self):
        self.modo("exigir")
        t = os.path.join(self.tmp.name, "t.jsonl")
        with open(t, "w") as fh:
            fh.write(self.uso("mcp__local__codex_delegar", {"tarea": "x"}) + "\n"
                     + self.uso("mcp__local__local_resumir", {"texto": "x"}) + "\n")
        self.negado(self.agente(self.PROMPT, transcript=t))

    def test_sin_boleta_niega_con_instruccion_y_registra(self):
        self.modo("exigir")
        motivo = self.negado(self.agente(self.PROMPT))
        self.assertIn("agentes.py boleta", motivo)
        self.assertIn("permiso escalera", motivo)
        fila = self.filas("negado")[0]
        for campo in ("evento", "accion", "motivo", "peldano", "boleta", "sesion", "cwd", "subagente", "descripcion"):
            self.assertIn(campo, fila)
        self.assertEqual((fila["peldano"], fila["sesion"], fila["subagente"]), ("haiku", "s1", "explorador"))

    def test_boleta_inventada_niega(self):
        self.modo("exigir")
        self.negado(self.agente("BOL-0123456789 " + self.PROMPT))

    def test_boleta_valida_pasa_y_queda_consumida(self):
        self.modo("exigir")
        bid = self.boleta()
        self.assertEqual(self.agente(f"{bid}\n{self.PROMPT}"), "")
        self.assertEqual([u["peldano"] for u in self.boletas()[bid]["usos"]], ["haiku"])

    def test_boleta_reutilizada_niega(self):
        self.modo("exigir")
        bid = self.boleta()
        self.assertEqual(self.agente(f"{bid}\n{self.PROMPT}"), "")
        self.assertIn("ya la usó", self.negado(self.agente(f"{bid}\n{self.PROMPT}")))

    def test_boleta_vencida_niega(self):
        self.modo("exigir")
        bid = self.boleta(creada=self.ahora - 13 * 3600)
        self.assertIn("vencida", self.negado(self.agente(f"{bid}\n{self.PROMPT}")))

    def test_boleta_de_otra_sesion_niega(self):
        self.modo("exigir")
        bid = self.boleta(sesion="s2")
        self.assertIn("otra sesión", self.negado(self.agente(f"{bid}\n{self.PROMPT}", sesion="s1")))

    def test_encargo_distinto_niega(self):
        self.modo("exigir")
        bid = self.boleta()
        otro = "Escribir una migración para bases de datos relacionales con tablas nuevas"
        self.assertIn("no corresponde", self.negado(self.agente(f"{bid}\n{otro}")))

    def test_encargo_en_archivo_de_la_sesion_pasa(self):
        self.modo("exigir")
        bid = self.boleta()
        os.makedirs(self.cwd, exist_ok=True)
        with open(os.path.join(self.cwd, "encargo.md"), "w") as fh:
            fh.write(self.ENCARGO)
        self.assertEqual(self.agente(f"{bid}\nLee encargo.md y ejecútalo completo."), "")
        self.assertEqual([u["peldano"] for u in self.boletas()[bid]["usos"]], ["haiku"])

    def test_sonnet_sin_haiku_previo_niega(self):
        self.modo("exigir")
        bid = self.boleta()
        self.codex_intentado()
        self.assertIn("sonnet exige", self.negado(self.agente(f"{bid}\n{self.PROMPT}", modelo="sonnet")))

    def test_sonnet_despues_de_haiku_pasa(self):
        self.modo("exigir")
        bid = self.boleta()
        self.assertEqual(self.agente(f"{bid}\n{self.PROMPT}", modelo="haiku"), "")
        self.codex_intentado()
        # Lanzar Haiku y Sonnet a la vez no es haber probado Haiku.
        self.assertIn("Boleta rechazada", self.negado(self.agente(f"{bid}\n{self.PROMPT}", modelo="sonnet")))
        self.haiku_hace(bid, 600)
        self.assertEqual(self.agente(f"{bid}\n{self.PROMPT}", modelo="sonnet"), "")

    def test_codex_va_antes_que_sonnet(self):
        self.modo("exigir")
        bid = self.boleta(peldanos=("nemotron", "haiku"))
        prompt = f"{bid}\n{self.PROMPT}"
        self.assertIn("Codex va antes", self.negado(self.agente(prompt, modelo="sonnet")))
        self.codex_intentado("negado")  # una negativa no es un intento
        self.assertIn("Codex va antes", self.negado(self.agente(prompt, modelo="sonnet")))
        self.codex_intentado("ok", sesion="otra")  # ni el intento de otra sesión
        self.assertIn("Codex va antes", self.negado(self.agente(prompt, modelo="sonnet")))
        self.codex_intentado("rechazo")
        self.assertEqual(self.agente(prompt, modelo="sonnet"), "")

    def test_codex_sin_cupo_no_frena_a_sonnet(self):
        self.modo("exigir")
        self.interruptor({"proveedores": {"codex": {"estado": "apagado", "motivo": "sin cupo"}}})
        bid = self.boleta(peldanos=("nemotron", "haiku"))
        self.assertEqual(self.agente(f"{bid}\n{self.PROMPT}", modelo="sonnet"), "")

    def a_codex(self, tarea, nivel="terra-medium"):
        return self.correr(AGENTE, {"hook_event_name": "PreToolUse", "tool_name": "mcp__local__codex_delegar",
                                    "tool_input": {"tarea": tarea, "nivel": nivel}, "session_id": "s1",
                                    "cwd": self.cwd})

    def test_codex_tambien_exige_la_escalera(self):
        self.modo("exigir")
        self.assertIn("no trae una boleta", self.negado(self.a_codex(self.PROMPT)))
        bid = self.boleta()
        prompt = f"{bid}\n{self.PROMPT}"
        self.assertIn("previo de haiku", self.negado(self.a_codex(prompt)))
        self.assertEqual(self.agente(prompt), "")
        self.haiku_hace(bid, 600)
        self.assertIn("previo de codex-terra", self.negado(self.a_codex(prompt, "sol-medium")))
        self.assertEqual(self.a_codex(prompt), "")
        self.assertIn("ya la usó", self.negado(self.a_codex(prompt)))
        self.assertEqual(self.a_codex(prompt, "sol-medium"), "")
        self.assertIn("previo de sonnet", self.negado(self.a_codex(prompt, "astra-high")))

    def test_con_claude_sin_cupo_codex_solo_pide_el_intento_local(self):
        self.modo("exigir")
        self.claude(99)
        self.assertIn("no trae una boleta", self.negado(self.a_codex(self.PROMPT)))
        self.assertEqual(self.a_codex(f"{self.boleta()}\n{self.PROMPT}"), "")

    def test_permiso_codex_de_juan(self):
        self.modo("exigir")
        with open(os.path.join(self.estado, "permisos.json"), "w") as fh:
            json.dump({"s1": {"codex": self.ahora + 3600}}, fh)
        self.assertEqual(self.a_codex(self.PROMPT), "")
        self.negado(self.agente(self.PROMPT))  # solo abre Codex

    def test_agente_del_proyecto_con_opus_niega(self):
        self.modo("exigir")
        carpeta = os.path.join(self.cwd, ".claude", "agents")
        os.makedirs(carpeta)
        with open(os.path.join(carpeta, "explorador.md"), "w") as fh:
            fh.write("---\nname: explorador\nmodel: opus\n---\nBusca.\n")
        bid = self.boleta()
        self.assertIn("Solo Juan", self.negado(self.agente(f"{bid}\n{self.PROMPT}", modelo="")))

    def test_opus_y_fork_niegan_aunque_haya_boleta(self):
        self.modo("exigir")
        bid = self.boleta()
        self.assertIn("Solo Juan", self.negado(self.agente(f"{bid}\n{self.PROMPT}", modelo="opus")))
        self.assertIn("Solo Juan", self.negado(self.agente(f"{bid}\n{self.PROMPT}", tipo="fork", modelo="haiku")))

    def test_sin_modelo_cuenta_como_opus(self):
        self.modo("exigir")
        bid = self.boleta()
        self.assertIn("Solo Juan", self.negado(self.agente(f"{bid}\n{self.PROMPT}", modelo="")))

    def test_modelo_del_frontmatter_del_agente(self):
        self.modo("exigir")
        carpeta = os.path.join(self.env["CLAUDE_CONFIG_DIR"], "agents")
        os.makedirs(carpeta)
        with open(os.path.join(carpeta, "explorador.md"), "w") as fh:
            fh.write("---\nname: explorador\nmodel: haiku\n---\nBusca cosas.\n")
        bid = self.boleta()
        self.assertEqual(self.agente(f"{bid}\n{self.PROMPT}", modelo=""), "")

    def test_permiso_de_juan_deja_opus_y_vence(self):
        self.modo("exigir")
        permisos = os.path.join(self.estado, "permisos.json")
        with open(permisos, "w") as fh:
            json.dump({"s1": {"escalera": self.ahora + 3600}}, fh)
        self.assertEqual(self.agente(self.PROMPT, modelo="opus"), "")
        with open(permisos, "w") as fh:
            json.dump({"s1": {"escalera": self.ahora - 10}}, fh)
        self.assertIn("Solo Juan", self.negado(self.agente(self.PROMPT, modelo="opus")))

    def test_workflow_solo_con_permiso_de_juan(self):
        self.modo("exigir")
        bid = self.boleta()
        self.assertIn("Solo Juan", self.negado(self.agente(f"{bid}\n{self.PROMPT}", nombre="Workflow")))
        with open(os.path.join(self.estado, "permisos.json"), "w") as fh:
            json.dump({"s1": {"escalera": self.ahora + 3600}}, fh)
        self.assertEqual(self.agente(self.PROMPT, nombre="Workflow"), "")

    def test_dos_hooks_con_la_misma_boleta_pasa_uno(self):
        self.modo("exigir")
        bid = self.boleta()
        entrada = json.dumps({"hook_event_name": "PreToolUse", "tool_name": "Agent",
                              "tool_input": {"subagent_type": "explorador", "model": "haiku",
                                             "prompt": f"{bid}\n{self.PROMPT}"},
                              "session_id": "s1", "cwd": self.cwd})
        procesos = [subprocess.Popen([sys.executable, AGENTE], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.PIPE, text=True, env=self.env) for _ in range(2)]
        salidas = [p.communicate(entrada, timeout=30)[0].strip() for p in procesos]
        self.assertEqual(sorted(bool(s) for s in salidas), [False, True], salidas)

    # ── modos y fallos ──
    def test_observar_no_niega_ni_consume(self):
        bid = self.boleta()
        self.assertEqual(self.agente(f"{bid}\n{self.PROMPT}"), "")
        self.assertEqual(self.boletas()[bid]["usos"], [])
        ctx = self.aviso(self.agente(self.PROMPT))
        self.assertIn("agentes.py", ctx)
        filas = self.filas("habria_negado")
        self.assertEqual(len(filas), 1)
        self.assertEqual(self.filas("negado"), [])

    def test_escalera_roto_en_exigir_niega(self):
        self.modo("exigir")
        roto = os.path.join(self.tmp.name, "roto.py")
        with open(roto, "w") as fh:
            fh.write("def (:\n")
        self.env["ESCALERA_PY"] = roto
        self.assertIn("dañado", self.negado(self.agente(self.PROMPT)))

    def test_escalera_roto_en_observar_deja_pasar(self):
        roto = os.path.join(self.tmp.name, "roto.py")
        with open(roto, "w") as fh:
            fh.write("def (:\n")
        self.env["ESCALERA_PY"] = roto
        self.assertEqual(self.agente(self.PROMPT), "")

    def test_tope_de_sonnet(self):
        self.modo("exigir")
        self.env["ESCALERA_TOPE_SONNET"] = "2"
        bids = [self.boleta(peldanos=("nemotron", "haiku")) for _ in range(3)]
        self.codex_intentado()
        for bid in bids[:2]:
            self.assertEqual(self.agente(f"{bid}\n{self.PROMPT}", modelo="sonnet"), "")
        self.assertIn("Tope de 2", self.negado(self.agente(f"{bids[2]}\n{self.PROMPT}", modelo="sonnet")))

    def test_apagar_la_compuerta_deja_pasar(self):
        self.modo("exigir")
        apagar = os.path.join(self.env["CLAUDE_CONFIG_DIR"], "apagar-hooks")
        os.makedirs(apagar, exist_ok=True)
        open(os.path.join(apagar, "escalera-agentes"), "w").close()
        self.assertEqual(self.agente(self.PROMPT), "")

    def test_exentos_no_pasan_por_la_compuerta(self):
        self.modo("exigir")
        self.assertEqual(self.agente(self.PROMPT, tipo="claude-code-guide"), "")
        self.assertEqual(self.agente(self.PROMPT, tipo="web-fetch"), "")
        self.assertEqual(self.filas(), [])

    def test_otras_herramientas_no_pasan_por_la_compuerta(self):
        self.modo("exigir")
        for nombre in ("Bash", "Read"):
            self.assertEqual(self.correr(AGENTE, {"hook_event_name": "PreToolUse", "tool_name": nombre,
                                                  "tool_input": {}, "session_id": "s1", "cwd": self.cwd}), "")

    def test_al_98_sigue_negando(self):
        self.claude(99)
        self.negado(self.herramienta("Agent"))


class Tiempo(Base):
    def test_pretooluse_bajo_100_ms(self):
        self.claude(99)
        self.interruptor({"proveedores": {"claude": {"estado": "encendido"}}})
        tiempos = []
        for nombre in ("Agent", "Bash") * 4:
            t = time.perf_counter()
            self.herramienta(nombre)
            tiempos.append(time.perf_counter() - t)
        self.assertLess(min(tiempos), 0.1, tiempos)  # el mejor: la mediana mide la carga del VPS


if __name__ == "__main__":
    unittest.main()
