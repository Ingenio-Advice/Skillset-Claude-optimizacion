"""Pruebas de los hooks de cupos (E6): hooks/cupos-agente.py (PreToolUse) y hooks/cupos-turno.py
(UserPromptSubmit + relevo). Corren los hooks como subprocesos con JSON y cupos sintéticos."""
import json
import os
import statistics
import subprocess
import sys
import tempfile
import time
import unittest

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
AGENTE = os.path.join(RAIZ, "hooks", "cupos-agente.py")
TURNO = os.path.join(RAIZ, "hooks", "cupos-turno.py")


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

    def relevos(self):
        if not os.path.exists(self.registro):
            return []
        with open(self.registro) as fh:
            return [l for l in map(json.loads, fh) if l.get("accion") == "relevo"]


class Encendido(Base):
    def test_claude_con_cupo_todo_pasa_y_no_inyecta(self):
        self.claude(40)
        for h in ("Agent", "Task", "Bash", "Read"):
            self.assertEqual(self.herramienta(h), "")
        self.assertEqual(self.turno(), "")

    def test_cupo_desconocido_todo_pasa(self):
        # sin claude.json: la lectura es desconocida y desconocido nunca apaga
        self.assertEqual(self.herramienta("Agent"), "")
        self.assertEqual(self.turno(), "")

    def test_claude_json_roto_todo_pasa(self):
        with open(os.path.join(self.estado, "claude.json"), "w") as fh:
            fh.write("{roto")
        self.assertEqual(self.herramienta("Agent"), "")
        self.assertEqual(self.turno(), "")

    def test_interruptor_roto_todo_pasa(self):
        self.interruptor("{esto no es json")
        self.claude(50)
        self.assertEqual(self.herramienta("Agent"), "")
        self.assertEqual(self.turno(), "")

    def test_sin_cupos_py_falla_abierto(self):
        self.claude(99)
        self.env["CUPOS_PY"] = os.path.join(self.tmp.name, "no-existe.py")
        self.assertEqual(self.herramienta("Agent"), "")
        self.assertEqual(self.turno(), "")

    def test_entrada_ilegible_falla_abierto(self):
        self.claude(99)
        r = subprocess.run([sys.executable, AGENTE], input="no es json", capture_output=True, text=True,
                           env=self.env, timeout=30)
        self.assertEqual((r.returncode, r.stdout), (0, ""))

    def test_forzado_encendido_deja_pasar_agent(self):
        self.claude(99)
        self.interruptor({"proveedores": {"claude": {"estado": "encendido", "forzado": True, "motivo": "forzado: a mano"}}})
        self.assertEqual(self.herramienta("Agent"), "")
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
        for h in ("Bash", "Read", "Edit", "mcp__local__codex_delegar"):
            self.assertEqual(self.herramienta(h), "")

    def test_interruptor_apagado_niega_aunque_la_lectura_sea_baja(self):
        self.claude(20)
        self.interruptor({"proveedores": {"claude": {"estado": "apagado", "motivo": "forzado: a mano",
                                                     "resets_at": int(self.ahora + 7200)}}})
        motivo = self.negado(self.herramienta("Agent"))
        self.assertIn("forzado: a mano", motivo)
        ctx = self.contexto(self.turno())
        self.assertIn("codex_delegar", ctx)
        self.assertIn("nunca va a Codex", ctx)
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
        self.assertEqual(self.herramienta("Agent"), "")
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
                         "sesion-1234", "privados"):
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
    """Con cupo, un agente de Claude lanzado sin pasar por /agentes recibe un recordatorio y queda anotado."""

    def setUp(self):
        super().setUp()
        self.claude(10)
        self.interruptor({"proveedores": {"claude": {"estado": "encendido"}}})

    def transcripcion(self, *lineas):
        ruta = os.path.join(self.tmp.name, "t.jsonl")
        # La lista de herramientas y el CLAUDE.md nombran local_* y agentes.py: eso no cuenta como uso.
        base = [json.dumps({"type": "system", "content": "mcp__local__local_resumir agentes.py estado"})]
        with open(ruta, "w") as fh:
            fh.write("\n".join(base + list(lineas)) + "\n")
        return ruta

    def uso(self, nombre, entrada):
        return json.dumps({"message": {"content": [{"type": "tool_use", "id": "t1", "name": nombre,
                                                     "input": entrada}]}}, separators=(",", ":"))

    def agente(self, transcript, tipo="explorador", nombre="Agent"):
        return self.correr(AGENTE, {"hook_event_name": "PreToolUse", "tool_name": nombre,
                                    "tool_input": {"subagent_type": tipo, "description": "buscar X"},
                                    "session_id": "s1", "cwd": self.cwd, "transcript_path": transcript})

    def saltos(self):
        if not os.path.exists(self.registro):
            return []
        with open(self.registro) as fh:
            return [l for l in map(json.loads, fh) if l.get("evento") == "escalera"]

    def test_sin_escalera_recuerda_sin_tocar_permisos_y_anota(self):
        for nombre in ("Agent", "Task"):
            hso = json.loads(self.agente(self.transcripcion(), nombre=nombre))["hookSpecificOutput"]
            self.assertEqual(hso["hookEventName"], "PreToolUse")
            self.assertNotIn("permissionDecision", hso)
            self.assertIn("agentes.py tarea", hso["additionalContext"])
        filas = self.saltos()
        self.assertEqual(len(filas), 2)
        self.assertEqual((filas[0]["accion"], filas[0]["subagente"], filas[0]["sesion"]),
                         ("sin_agentes", "explorador", "s1"))
        self.assertEqual(filas[0]["cwd"], self.cwd)

    def test_uso_real_de_la_escalera_silencia(self):
        usos = (self.uso("mcp__local__local_resumir", {"texto": "x"}),
                self.uso("mcp__local__codex_delegar", {"tarea": "x"}),
                self.uso("Skill", {"skill": "agentes"}),
                self.uso("Bash", {"command": "python3 ~/.claude/skills/agentes/scripts/agentes.py tarea \"x\""}),
                json.dumps({"message": {"content": "<command-name>/agentes</command-name>"}}))
        for u in usos:
            self.assertEqual(self.agente(self.transcripcion(u)), "", u)
        self.assertEqual(self.saltos(), [])

    def test_bash_que_no_corre_agentes_no_cuenta(self):
        t = self.transcripcion(self.uso("Bash", {"command": "ls", "description": "ver agentes.py"}))
        self.assertTrue(self.agente(t))

    def test_exentos_apagado_y_sin_transcripcion_callan(self):
        t = self.transcripcion()
        self.assertEqual(self.agente(t, tipo="claude-code-guide"), "")
        self.assertEqual(self.agente(os.path.join(self.tmp.name, "no-existe.jsonl")), "")
        self.assertEqual(self.agente(None), "")
        apagar = os.path.join(self.env["CLAUDE_CONFIG_DIR"], "apagar-hooks")
        os.makedirs(apagar, exist_ok=True)
        open(os.path.join(apagar, "escalera-agentes"), "w").close()
        self.assertEqual(self.agente(t), "")
        self.assertEqual(self.saltos(), [])

    def test_otras_herramientas_no_recuerdan(self):
        t = self.transcripcion()
        for nombre in ("Bash", "Read"):
            self.assertEqual(self.correr(AGENTE, {"hook_event_name": "PreToolUse", "tool_name": nombre,
                                                  "tool_input": {}, "session_id": "s1", "cwd": self.cwd,
                                                  "transcript_path": t}), "")

    def test_al_98_sigue_negando(self):
        self.claude(99)
        self.negado(self.agente(self.transcripcion()))


class Tiempo(Base):
    def test_pretooluse_bajo_100_ms(self):
        self.claude(99)
        self.interruptor({"proveedores": {"claude": {"estado": "encendido"}}})
        tiempos = []
        for nombre in ("Agent", "Bash") * 4:
            t = time.perf_counter()
            self.herramienta(nombre)
            tiempos.append(time.perf_counter() - t)
        self.assertLess(statistics.median(tiempos), 0.1, tiempos)


if __name__ == "__main__":
    unittest.main()
