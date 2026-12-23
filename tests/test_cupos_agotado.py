"""Rechazos de Claude por cupo: la app de escritorio no refresca la barra, pero sí escribe el error."""
import json
import os
import sys
from datetime import datetime
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_cupos import Base, T0, cupos  # noqa: E402
from test_relevo_turno import Automatico as _Automatico  # noqa: E402

BOG = ZoneInfo("America/Bogota")
SESION = "You've hit your session limit · resets 9:30pm (America/Bogota)"
SEMANAL = "You've hit your weekly limit · resets Sep 26 at 1am (America/Bogota)"
GASTO = ("You've hit your monthly spend limit · raise it at claude.ai/settings/usage?from=cc_cli_limit_message"
         " · your weekly limit resets Sep 26 at 1am (America/Bogota)")
MODELO = "You've reached your Fable limit. Switch to another model, or manage usage credits at claude.ai"


def bog(*partes):
    return int(datetime(*partes, tzinfo=BOG).timestamp())


def texto_sesion(resets_at):
    """El texto real de la app para un reinicio dado (la app escribe horas en punto o con minutos)."""
    d = datetime.fromtimestamp(resets_at, BOG)
    return "You've hit your session limit · resets %d:%02d%s (America/Bogota)" % (
        d.hour % 12 or 12, d.minute, "pm" if d.hour >= 12 else "am")


class LeerLimite(Base):
    def test_sesion_semana_y_gasto(self):
        self.assertEqual(cupos.leer_limite(SESION, visto=bog(2026, 9, 21, 18, 0)), ("5h", bog(2026, 9, 21, 21, 30)))
        self.assertEqual(cupos.leer_limite(SEMANAL, visto=bog(2026, 9, 24, 9, 0)), ("sem", bog(2026, 9, 26, 1, 0)))
        self.assertEqual(cupos.leer_limite(GASTO, visto=bog(2026, 9, 24, 9, 0)), ("sem", bog(2026, 9, 26, 1, 0)))

    def test_cruza_medianoche_y_fin_de_ano(self):
        t = "You've hit your session limit · resets 2:30am (America/Bogota)"
        self.assertEqual(cupos.leer_limite(t, visto=bog(2026, 9, 21, 23, 0)), ("5h", bog(2026, 9, 22, 2, 30)))
        t = "You've hit your weekly limit · resets Jan 2 at 1am (America/Bogota)"
        self.assertEqual(cupos.leer_limite(t, visto=bog(2026, 12, 30, 9, 0)), ("sem", bog(2027, 1, 2, 1, 0)))

    def test_limite_de_un_solo_modelo_no_cuenta(self):
        visto = 1795240800 - 3600
        self.assertIsNone(cupos.leer_limite(MODELO, visto=visto))
        self.assertIsNone(cupos.leer_limite(SESION, api_error="model_requires_usage_credits", visto=visto))
        self.assertIsNone(cupos.leer_limite(MODELO, visto=visto, info={
            "status": "rejected", "resetsAt": 1795240800, "rateLimitType": "seven_day_overage_included"}))

    def test_lo_dudoso_no_cuenta(self):
        visto = bog(2026, 9, 21, 10, 0)
        for t in (None, "", 7, "Overloaded", "You've hit your session limit",
                  SESION,  # 11 horas y media: no cabe en una ventana de 5
                  "You've hit your weekly limit · resets Oct 26 at 1am (America/Bogota)",
                  "You've hit your weekly limit · resets Sep 31 at 1am (America/Bogota)",
                  "You've hit your session limit · resets 1pm (Marte/Olimpo)"):
            self.assertIsNone(cupos.leer_limite(t, visto=visto), t)


class Agotado(Base):
    def registrar(self, resets_at=T0 + 3600, ahora=T0):
        # T0 cae en minuto entero; el texto no lleva segundos
        ra = resets_at - resets_at % 60
        self.assertTrue(cupos.registrar_agotado(texto_sesion(ra), visto=ahora, ahora=ahora))
        return ra

    def test_apaga_con_barra_vieja_sin_barra_y_con_barra_rota(self):
        self.claude(7, 7, escrito=T0 - 3 * 86400)
        ra = self.registrar()
        for preparar in (lambda: None,
                         lambda: os.remove(os.path.join(os.environ["CUPOS_DIR"], "claude.json")),
                         lambda: open(os.path.join(os.environ["CUPOS_DIR"], "claude.json"), "w").close()):
            preparar()
            lec = cupos.leer_claude()
            self.assertTrue(lec["conocido"])
            self.assertEqual(lec["ventanas"]["5h"]["usado"], 100)
            cupos.vigilar(T0 + 1)
            c = self.interruptor()["claude"]
            self.assertEqual((c["estado"], c["resets_at"]), ("apagado", ra))

    def test_barra_quieta_no_tapa_el_rechazo_y_una_ventana_nueva_si(self):
        self.registrar()
        self.claude(7, 7, escrito=T0 + 10)
        self.assertEqual(cupos.leer_claude()["ventanas"]["5h"]["usado"], 100)
        self.claude(2, 7, r5=T0 + 6 * 3600, escrito=T0 + 20)
        self.assertEqual(cupos.leer_claude()["ventanas"]["5h"]["usado"], 2)

    def test_vuelve_solo_tras_el_reinicio(self):
        ra = self.registrar()
        cupos.vigilar(T0 + 1)
        cupos.vigilar(ra + 60)
        self.assertEqual(self.interruptor()["claude"]["estado"], "apagado")
        cupos.vigilar(ra + cupos.MARGEN_REINICIO + 1)
        self.assertEqual(self.interruptor()["claude"]["estado"], "encendido")
        self.assertEqual(cupos._leer_agotado(), {})

    def test_sigue_apagado_si_la_semana_tambien_se_agoto(self):
        ra = self.registrar()
        semana = T0 + 3 * 86400
        self.assertTrue(cupos.registrar_agotado("x", info={
            "status": "rejected", "rateLimitType": "seven_day", "resetsAt": semana}, visto=T0, ahora=T0))
        cupos.vigilar(T0 + 1)
        cupos.vigilar(ra + cupos.MARGEN_REINICIO + 1)
        c = self.interruptor()["claude"]
        self.assertEqual((c["estado"], c["resets_at"]), ("apagado", semana))

    def test_forzar_encendido_gana(self):
        self.registrar()
        cupos.vigilar(T0 + 1)
        cupos.forzar("claude", True)
        cupos.vigilar(T0 + 2)
        self.assertEqual(self.interruptor()["claude"]["estado"], "encendido")

    def test_repetir_no_duplica_y_lo_vencido_no_se_registra(self):
        self.registrar()
        self.registrar()
        self.assertEqual(sum(1 for r in self.registro() if r.get("accion") == "agotado"), 1)
        t = texto_sesion(T0 + 3600 - (T0 + 3600) % 60)
        self.assertFalse(cupos.registrar_agotado(t, visto=T0, ahora=T0 + 7200))


class HookDeLaApp(_Automatico):
    """Con la barra en 7 %, el rechazo real debe bastar para pasar a Codex."""

    def setUp(self):
        super().setUp()
        import time
        self.ahora = int(time.time())
        self.texto = texto_sesion(self.ahora - self.ahora % 60 + 3600)
        self.sesion = "sesion-1234"
        self.transcript = os.path.join(self.tmp.name, self.sesion + ".jsonl")

    def escribir(self, *entradas):
        with open(self.transcript, "w") as fh:
            for e in entradas:
                fh.write(json.dumps(e) + "\n")

    def rechazo(self, texto=None, **extra):
        marca = datetime.fromtimestamp(self.ahora - 5, ZoneInfo("UTC")).strftime("%Y-%m-%dT%H:%M:%S.000Z")
        return {"type": "assistant", "isApiErrorMessage": True, "error": "rate_limit", "timestamp": marca,
                "entrypoint": "claude-desktop", "apiErrorStatus": 429,
                "message": {"content": [{"type": "text", "text": texto or self.texto}]}, **extra}

    pedido = {"type": "user", "message": {"content": "Revisa el cálculo"}}

    def fallo(self, repo, **extra):
        return self.correr(self.script, {"hook_event_name": "StopFailure", "error": "rate_limit",
                                         "session_id": self.sesion, "cwd": repo,
                                         "transcript_path": self.transcript, **extra})

    def cuantas(self):
        return len(self.llamadas_leidas()) if os.path.exists(self.llamadas) else 0

    def agotado(self):
        return os.path.exists(os.path.join(self.env["CUPOS_DIR"], "claude-agotado.json"))

    def test_stopfailure_con_barra_en_7_lanza_codex(self):
        repo = self.repo()
        self.claude(7)
        self.escribir(self.pedido)
        self.fallo(repo, last_assistant_message=self.texto)
        self.assertEqual(self.cuantas(), 1)

    def test_mensaje_siguiente_lo_descubre_en_la_conversacion(self):
        repo = self.repo()
        self.claude(7)
        self.escribir(self.pedido, self.rechazo())
        salida = json.loads(self.turno(cwd=repo, prompt="Corrige la fórmula", transcript=self.transcript))
        self.assertEqual(salida["decision"], "block")
        self.assertEqual(self.cuantas(), 1)

    def test_si_claude_ya_respondio_no_pasa_a_codex(self):
        repo = self.repo()
        self.claude(7)
        self.escribir(self.pedido, self.rechazo(), self.pedido,
                      {"type": "assistant", "message": {"content": [{"type": "text", "text": "Listo"}]}})
        self.turno(cwd=repo, prompt="Corrige la fórmula", transcript=self.transcript)
        self.assertFalse(self.agotado())
        self.assertEqual(self.cuantas(), 0)

    def test_limite_de_un_modelo_en_un_agente_no_pasa_a_codex(self):
        repo = self.repo()
        self.claude(7)
        self.escribir(self.pedido, self.rechazo(MODELO, isSidechain=True), self.rechazo(MODELO))
        self.turno(cwd=repo, prompt="Corrige la fórmula", transcript=self.transcript)
        self.fallo(repo, last_assistant_message=MODELO)
        self.assertFalse(self.agotado())
        self.assertEqual(self.cuantas(), 0)

    def test_agente_registra_pero_no_lanza(self):
        repo = self.repo()
        self.claude(7)
        self.escribir(self.pedido)
        self.fallo(repo, last_assistant_message=self.texto, agent_id="a1")
        self.assertTrue(self.agotado())
        self.assertEqual(self.cuantas(), 0)

    def test_transcripcion_de_otra_sesion_no_cuenta(self):
        repo = self.repo()
        self.claude(7)
        self.escribir(self.pedido, self.rechazo())
        self.turno(cwd=repo, prompt="Corrige la fórmula", transcript=self.transcript, sesion="otra-sesion")
        self.assertFalse(self.agotado())


# Los casos heredados ya corren en test_relevo_turno
for _n in [n for n in dir(_Automatico) if n.startswith("test_")]:
    setattr(HookDeLaApp, _n, None)
del Base, _Automatico, _n

if __name__ == "__main__":
    import unittest
    unittest.main()
