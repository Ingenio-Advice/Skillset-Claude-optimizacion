"""Integración aislada del hook con un lanzador falso."""
import json
import os
import shutil

try:
    from tests.test_cupos_hooks import Base, Relevo
except ModuleNotFoundError:
    from test_cupos_hooks import Base, Relevo


class Automatico(Base):
    repo = Relevo.repo
    def setUp(self):
        super().setUp()
        self.env.pop("CUPOS_SIN_RELEVO_CODEX")
        self.llamadas = os.path.join(self.tmp.name, "llamadas.jsonl")
        kit = os.path.join(self.tmp.name, "kit")
        os.makedirs(os.path.join(kit, "hooks"))
        os.makedirs(os.path.join(kit, "herramientas"))
        raiz = os.path.dirname(os.path.dirname(__file__))
        for nombre in ("cupos-turno.py", "_comun.py", "_cupos.py", "_relevo.py"):
            shutil.copyfile(os.path.join(raiz, "hooks", nombre), os.path.join(kit, "hooks", nombre))
        shutil.copyfile(os.path.join(raiz, "herramientas", "cupos.py"),
                        os.path.join(kit, "herramientas", "cupos.py"))
        self.script = os.path.join(kit, "hooks", "cupos-turno.py")
        falso = os.path.join(kit, "herramientas", "relevo_codex.py")
        with open(falso, "w") as fh:
            fh.write("import json, os\n"
                     "def _log(x):\n"
                     "    with open(os.environ['LLAMADAS'], 'a') as f:\n"
                     "        f.write(json.dumps(x) + '\\n')\n"
                     "def lanzar(carpeta, tarea, clave, escribir=False, sesion=None):\n"
                     "    _log([carpeta, tarea, clave, escribir])\n"
                     "    return {'estado':'lanzado','motivo':'ok','ruta':'/x/' + clave + '.json'}\n"
                     "def esperar(ruta, segundos):\n"
                     "    return json.loads(os.environ.get('FALSO_FINAL', '{\"estado\":\"en_curso\"}'))\n"
                     "def pendientes(sesion):\n"
                     "    return json.loads(os.environ.get('FALSO_PENDIENTES', '[]'))\n"
                     "def entregado(sesion, clave):\n"
                     "    with open(os.environ['LLAMADAS'] + '.entregados', 'a') as f:\n"
                     "        f.write(clave + '\\n')\n")
        self.env["LLAMADAS"] = self.llamadas

    def turno(self, cwd=None, prompt="sigue", transcript=None, sesion="sesion-1234"):
        return self.correr(self.script, {"hook_event_name": "UserPromptSubmit", "prompt": prompt,
                                         "session_id": sesion, "cwd": cwd or self.cwd,
                                         "transcript_path": transcript})

    def llamadas_leidas(self):
        with open(self.llamadas) as fh:
            return [json.loads(x) for x in fh]

    def test_user_prompt_bloquea_y_pasa_pedido_completo(self):
        repo = self.repo()
        self.claude(99)
        salida = json.loads(self.turno(cwd=repo, prompt="Corrige la fórmula completa"))
        self.assertEqual(salida["decision"], "block")
        llamada = self.llamadas_leidas()[0]
        self.assertIn("Corrige la fórmula completa", llamada[1])
        self.assertTrue(llamada[3])
        self.assertEqual(len(llamada[2]), 64)

    def test_pretool_use_detiene_turno_vigente(self):
        repo = self.repo()
        self.claude(99)
        sesion = "sesion-1234"
        transcript = os.path.join(self.tmp.name, sesion + ".jsonl")
        with open(transcript, "w") as fh:
            fh.write(json.dumps({"type": "user", "message": {"content": "Revisa el cálculo"}}) + "\n")
        salida = self.correr(self.script,
                             {"hook_event_name": "PreToolUse", "session_id": sesion, "cwd": repo,
                              "transcript_path": transcript, "tool_input": {"secret": "no pasar"}})
        self.assertFalse(json.loads(salida)["continue"])
        self.assertEqual(json.loads(salida)["hookSpecificOutput"]["permissionDecision"], "deny")
        llamada = self.llamadas_leidas()[0]
        self.assertNotIn("no pasar", llamada[1])

    def test_cruce_despues_de_una_herramienta_no_envia_sus_resultados(self):
        self.claude(98)
        ruta = os.path.join(self.tmp.name, "turno.jsonl")
        with open(ruta, "w") as f:
            for contenido in ("Corrige la fórmula", [{"type": "tool_result", "content": "dato ajeno"}]):
                print(json.dumps({"type": "user", "message": {"content": contenido}}), file=f)
        evento = {"hook_event_name": "PreToolUse", "session_id": "turno", "cwd": self.repo(),
                  "transcript_path": ruta}
        accion = json.loads(self.correr(self.script, evento))
        self.assertEqual(accion["hookSpecificOutput"]["permissionDecision"], "deny")
        self.assertIn("Corrige la fórmula", self.llamadas_leidas()[0][1])
        self.assertNotIn("dato ajeno", self.llamadas_leidas()[0][1])
        self.correr(self.script, {**evento, "attachments": ["imagen"]})
        self.assertEqual(len(self.llamadas_leidas()), 1)

    def test_quitar_no_activa_automatico_por_el_hook_heredado(self):
        self.claude(98)
        with open(os.path.join(self.estado, "relevo-hooks.json"), "w") as f:
            json.dump({"activo": False, "owned": []}, f)
        self.turno(cwd=self.repo(), prompt="Revisa la fórmula")
        self.assertFalse(os.path.exists(self.llamadas))

    def test_no_inicia_con_cupo_inferior_desconocido_o_forzado(self):
        repo = self.repo()
        self.turno(cwd=repo, prompt="Revisa")
        self.claude(97.9)
        self.turno(cwd=repo, prompt="Revisa")
        self.claude(98)
        self.interruptor({"proveedores": {"claude": {"estado": "encendido", "forzado": True}}})
        self.turno(cwd=repo, prompt="Revisa")
        self.assertFalse(os.path.exists(self.llamadas))

    def test_sin_codex_no_lanza(self):
        self.claude(99)
        self.interruptor({"proveedores": {"codex": {"estado": "apagado", "motivo": "sin cupo"}}})
        self.turno(cwd=self.repo(), prompt="Revisa")
        self.assertFalse(os.path.exists(self.llamadas))

    def test_pedidos_distintos_misma_ventana_tienen_claves_distintas(self):
        repo = self.repo()
        self.claude(99)
        self.turno(cwd=repo, prompt="Revisa A")
        self.turno(cwd=repo, prompt="Revisa B")
        llamadas = self.llamadas_leidas()
        self.assertEqual(len(llamadas), 2)
        self.assertNotEqual(llamadas[0][2], llamadas[1][2])

    def test_negacion_de_editar_impone_lectura(self):
        repo = self.repo()
        self.claude(99)
        self.turno(cwd=repo, prompt="No edites ni modifiques. Revisa el archivo.")
        self.assertFalse(self.llamadas_leidas()[0][3])

    def test_secreto_y_adjunto_no_se_envian(self):
        repo = self.repo()
        self.claude(99)
        self.turno(cwd=repo, prompt="Lee la contraseña del cliente")
        self.correr(self.script, {"hook_event_name": "UserPromptSubmit", "session_id": "sesion-1234",
                                  "cwd": repo, "prompt": "Revisa el informe", "attachments": ["archivo"]})
        self.assertFalse(os.path.exists(self.llamadas))
        self.assertFalse(os.path.exists(os.path.join(repo, "TRASPASO.md")))

    def test_clave_igual_entre_eventos(self):
        repo = self.repo()
        self.claude(99)
        sesion = "sesion-1234"
        transcript = os.path.join(self.tmp.name, sesion + ".jsonl")
        with open(transcript, "w") as fh:
            fh.write(json.dumps({"type": "user", "message": {"content": "Revisa el cálculo"}}) + "\n")
        self.correr(self.script, {"hook_event_name": "UserPromptSubmit", "session_id": sesion,
                                  "cwd": repo, "prompt": "Revisa el cálculo", "prompt_id": "uno"})
        self.correr(self.script, {"hook_event_name": "PreToolUse", "session_id": sesion,
                                  "cwd": repo, "transcript_path": transcript, "prompt_id": "dos"})
        llamadas = self.llamadas_leidas()
        self.assertEqual(llamadas[0][2], llamadas[1][2])

    def test_marcador_privado_no_lee_repo(self):
        repo = self.repo()
        open(os.path.join(repo, ".sin-codex"), "w").close()
        self.claude(99)
        self.turno(cwd=repo, prompt="Revisa")
        self.assertFalse(os.path.exists(self.llamadas))
        self.assertFalse(os.path.exists(os.path.join(repo, "TRASPASO.md")))

    def test_stopfailure_no_lanza(self):
        repo = self.repo()
        self.claude(99)
        self.correr(self.script,
                    {"hook_event_name": "StopFailure", "error": "rate_limit", "cwd": repo})
        self.assertFalse(os.path.exists(self.llamadas))

    def test_stopfailure_con_pedido_de_sesion_lanza_sin_bloquear(self):
        repo = self.repo()
        self.claude(99)
        sesion = "sesion-1234"
        transcript = os.path.join(self.tmp.name, sesion + ".jsonl")
        with open(transcript, "w") as fh:
            fh.write(json.dumps({"type": "user", "message": {"content": "Revisa el cálculo"}}) + "\n")
        salida = self.correr(self.script, {"hook_event_name": "StopFailure", "error": "rate_limit",
                                          "session_id": sesion, "cwd": repo,
                                          "transcript_path": transcript})
        self.assertEqual(salida, "")
        self.assertEqual(len(self.llamadas_leidas()), 1)

    def test_98_simulado_muestra_respuesta_de_codex_en_claude(self):
        repo = self.repo()
        self.claude(98)
        self.env["FALSO_FINAL"] = json.dumps({"estado": "completado", "respuesta": "La fórmula ya quedó bien.",
                                              "thread_id": "t-1"})
        salida = json.loads(self.turno(cwd=repo, prompt="Corrige la fórmula"))
        self.assertEqual(salida["decision"], "block")
        self.assertIn("La fórmula ya quedó bien.", salida["reason"])
        self.assertNotIn("codex://", salida["reason"])
        clave = self.llamadas_leidas()[0][2]
        with open(self.llamadas + ".entregados") as fh:
            self.assertEqual(fh.read().strip(), clave)

    def test_98_simulado_sin_terminar_avisa_que_sigue(self):
        repo = self.repo()
        self.claude(98)
        salida = json.loads(self.turno(cwd=repo, prompt="Corrige la fórmula"))
        self.assertIn("Codex sigue trabajando", salida["reason"])
        self.assertFalse(os.path.exists(self.llamadas + ".entregados"))

    def test_resultado_pendiente_llega_en_el_turno_siguiente(self):
        repo = self.repo()
        self.claude(10)
        self.env["FALSO_PENDIENTES"] = json.dumps([{"estado": "completado", "respuesta": "Listo el informe."}])
        salida = self.turno(cwd=repo, prompt="¿y?")
        self.assertIn("Listo el informe.", salida)
        self.assertFalse(os.path.exists(self.llamadas))

    def test_palabras_comunes_y_worktrees_si_pasan_a_codex(self):
        repo = self.repo()
        self.claude(99)
        self.turno(cwd=repo, prompt="Borra la función vieja y revisa producción")
        self.assertEqual(len(self.llamadas_leidas()), 1)
        arbol = os.path.join(repo, ".claude", "worktrees", "tema")
        os.makedirs(arbol)
        self.turno(cwd=arbol, prompt="Revisa el cálculo del canon", sesion="sesion-5678")
        self.assertEqual(len(self.llamadas_leidas()), 2)

    def test_datos_personales_si_pasan_a_codex(self):
        # Juan autorizó enviar todo el material (25-dic-2026).
        repo = self.repo()
        self.claude(99)
        self.turno(cwd=repo, prompt="Revisa la nómina confidencial de marzo y las cédulas")
        self.assertEqual(len(self.llamadas_leidas()), 1)

    def test_secretos_no_pasan_a_codex(self):
        repo = self.repo()
        self.claude(99)
        for i, texto in enumerate(("Muéstrame el .env", "Lee la credencial")):
            self.turno(cwd=repo, prompt=texto, sesion="sesion-%d" % i)
        self.assertFalse(os.path.exists(self.llamadas))
