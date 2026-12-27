import datetime
import os
import sys
import unittest
from unittest.mock import MagicMock, patch
from werkzeug.security import generate_password_hash

os.environ["RATE_LIMIT_ENABLED"] = "false"
os.environ["DISABLE_REMINDER_SCHEDULER"] = "true"

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import app as backend_app
from services.citas_rules_service import generar_bloques_dia, hora_en_ventanas_doctor
from services.doctor_service import (
    calcular_rango_agenda,
    normalizar_rol,
    validar_bloqueo_doctor,
    validar_enlace_videollamada,
    validar_horarios_disponibilidad,
    validar_seguimiento_cita,
)
from services.notificaciones_service import NotificacionesService


class Modulo9DoctorUnitTests(unittest.TestCase):
    def setUp(self):
        backend_app.app.config["TESTING"] = True
        backend_app.login_attempt_tracker.clear_all()
        self.client = backend_app.app.test_client()

    # -------------------------------------------------------
    # RF-73: Rol Doctor / Especialista y acceso exclusivo
    # -------------------------------------------------------
    def test_rf73_normalizar_rol_y_guard_acceso(self):
        self.assertEqual(normalizar_rol("Doctor"), "Doctor")
        self.assertEqual(normalizar_rol("Especialista"), "Doctor")
        self.assertEqual(normalizar_rol("Paciente"), "Paciente")
        self.assertEqual(normalizar_rol(None), "Paciente")

        # Sin sesión -> 401
        res_unauth = self.client.get("/api/doctor/perfil")
        self.assertEqual(res_unauth.status_code, 401)

        # Sesión de Paciente -> 403 Forbidden
        with self.client.session_transaction() as sess:
            sess["user_id"] = 10
            sess["rol"] = "Paciente"
        res_pac = self.client.get("/api/doctor/perfil")
        self.assertEqual(res_pac.status_code, 403)
        self.assertIn("exclusivo", res_pac.get_json()["error"].lower())

        # Sesión de Doctor -> 200 OK
        perfil_mock = {
            "dniDoctor": "40111222",
            "nombre": "María",
            "apellidos": "Gómez",
            "correo": "dra.maria@neuropausa.pe",
            "centroAfiliado": "Sede Miraflores",
            "especialidad": "Ginecología",
        }
        with self.client.session_transaction() as sess:
            sess["user_id"] = 99
            sess["rol"] = "Doctor"
            sess["dni_doctor"] = "40111222"

        with patch.object(backend_app.doctor_repo, "obtener_perfil_doctor_por_usuario", return_value=perfil_mock):
            res_doc = self.client.get("/api/doctor/perfil")
            self.assertEqual(res_doc.status_code, 200)
            body = res_doc.get_json()
            self.assertEqual(body["rol"], "Doctor")
            self.assertEqual(body["dniDoctor"], "40111222")

    def test_rf73_login_doctor_retorna_rol_y_dni(self):
        pwd_hash = generate_password_hash("DocSegura123!")

        class FakeLoginCursor:
            def __enter__(self): return self
            def __exit__(self, *a): pass
            def execute(self, sql, params=None):
                self._row = (99, pwd_hash, "María", False, None, "Doctor")
            def fetchone(self):
                return self._row

        class FakeLoginConn:
            def __enter__(self): return self
            def __exit__(self, *a): pass
            def cursor(self): return FakeLoginCursor()

        perfil_mock = {"dniDoctor": "40111222", "nombre": "María", "apellidos": "Gómez"}
        with patch.object(backend_app, "get_connection", return_value=FakeLoginConn()), \
             patch.object(backend_app.doctor_repo, "obtener_perfil_doctor_por_usuario", return_value=perfil_mock):
            res = self.client.post("/api/login", json={"correo": "dra.maria@neuropausa.pe", "password": "DocSegura123!"})
            self.assertEqual(res.status_code, 200)
            data = res.get_json()
            self.assertEqual(data["rol"], "Doctor")
            self.assertEqual(data["dniDoctor"], "40111222")
            self.assertTrue(data["onboardingCompleto"])

    # -------------------------------------------------------
    # RF-74: Agenda diaria y semanal cronológica
    # -------------------------------------------------------
    def test_rf74_rango_y_endpoint_agenda(self):
        # Miércoles 2026-12-30 -> semana Lunes 2026-12-28 a Domingo 2027-01-03
        ini_d, fin_d = calcular_rango_agenda("diaria", datetime.date(2026, 12, 30))
        self.assertEqual((ini_d, fin_d), (datetime.date(2026, 12, 30), datetime.date(2026, 12, 30)))

        ini_s, fin_s = calcular_rango_agenda("semanal", datetime.date(2026, 12, 30))
        self.assertEqual((ini_s, fin_s), (datetime.date(2026, 12, 28), datetime.date(2027, 1, 3)))

        with self.client.session_transaction() as sess:
            sess["user_id"] = 99
            sess["rol"] = "Doctor"
            sess["dni_doctor"] = "40111222"

        agenda_fake = {
            "vista": "semanal",
            "fechaBase": "2026-12-30",
            "fechaInicio": "2026-12-28",
            "fechaFin": "2027-01-03",
            "resumen": {"total": 3, "confirmadas": 1, "realizadas": 1, "canceladas": 1, "noAsistio": 0},
            "citas": [
                {"idCita": 1, "hora": "09:00", "estado": "Realizada"},
                {"idCita": 2, "hora": "10:30", "estado": "Confirmada"},
                {"idCita": 3, "hora": "11:00", "estado": "Cancelada"},
            ],
        }
        with patch.object(backend_app.doctor_repo, "obtener_agenda", return_value=agenda_fake):
            res = self.client.get("/api/doctor/agenda?vista=semanal&fecha=2026-12-30")
            self.assertEqual(res.status_code, 200)
            data = res.get_json()
            self.assertEqual(data["vista"], "semanal")
            self.assertEqual([c["hora"] for c in data["citas"]], ["09:00", "10:30", "11:00"])

        # Vista inválida -> 400
        res_bad = self.client.get("/api/doctor/agenda?vista=mensual")
        self.assertEqual(res_bad.status_code, 400)

    # -------------------------------------------------------
    # RF-75: Horarios por sede, bloqueos e integración reserva
    # -------------------------------------------------------
    def test_rf75_validacion_horarios_y_bloqueos(self):
        # Horario presencial sin sede -> error
        val, err = validar_horarios_disponibilidad([
            {"diaSemana": 0, "modalidad": "Presencial", "idSede": None, "horaInicio": "09:00", "horaFin": "12:00"}
        ])
        self.assertIsNone(val)
        self.assertIn("sede", err.lower())

        # Horario superpuesto -> error
        val, err = validar_horarios_disponibilidad([
            {"diaSemana": 1, "modalidad": "Virtual", "horaInicio": "09:00", "horaFin": "12:00"},
            {"diaSemana": 1, "modalidad": "Virtual", "horaInicio": "11:30", "horaFin": "14:00"},
        ])
        self.assertIsNone(val)
        self.assertIn("superpuestos", err.lower())

        # Horarios válidos (Presencial con sede + Virtual)
        val, err = validar_horarios_disponibilidad([
            {"diaSemana": 0, "modalidad": "Presencial", "idSede": 10, "horaInicio": "09:00", "horaFin": "12:00"},
            {"diaSemana": 0, "modalidad": "Virtual", "horaInicio": "15:00", "horaFin": "18:00"},
        ])
        self.assertIsNone(err)
        self.assertEqual(len(val), 2)

        # Bloqueo con fechaFin < fechaInicio -> error
        bloq, err_b = validar_bloqueo_doctor({"fechaInicio": "2027-01-15", "fechaFin": "2027-01-10", "tipo": "Vacaciones"})
        self.assertIsNone(bloq)
        self.assertIsNotNone(err_b)

        # Bloqueo válido
        bloq, err_b = validar_bloqueo_doctor({"fechaInicio": "2027-01-10", "fechaFin": "2027-01-15", "tipo": "Vacaciones", "motivo": "Descanso anual"})
        self.assertIsNone(err_b)
        self.assertEqual(bloq["tipo"], "Vacaciones")

    def test_rf75_bloques_y_agendar_respetan_horarios_y_bloqueos(self):
        fecha_prueba = datetime.date(2027, 2, 1)  # Lunes futuro
        ahora_ref = datetime.datetime(2027, 1, 20, 10, 0, 0)

        # Día bloqueado -> 0 bloques disponibles
        bloques_bloq = generar_bloques_dia(
            fecha=fecha_prueba,
            modalidad="Virtual",
            ahora=ahora_ref,
            bloqueado_doctor=True,
        )
        self.assertEqual(bloques_bloq, [])

        # Horario personalizado 09:00 - 10:30 -> solo 3 bloques (09:00, 09:30, 10:00)
        ventanas = [(datetime.time(9, 0), datetime.time(10, 30))]
        bloques_pers = generar_bloques_dia(
            fecha=fecha_prueba,
            modalidad="Virtual",
            ahora=ahora_ref,
            usa_disponibilidad_doctor=True,
            ventanas_doctor=ventanas,
        )
        self.assertEqual([b["hora"] for b in bloques_pers], ["09:00", "09:30", "10:00"])
        self.assertTrue(hora_en_ventanas_doctor(datetime.time(9, 30), ventanas))
        self.assertFalse(hora_en_ventanas_doctor(datetime.time(10, 30), ventanas))

        # Agendar cita en día bloqueado -> 400
        with self.client.session_transaction() as sess:
            sess["user_id"] = 1
            sess["rol"] = "Paciente"

        with patch.object(backend_app.especialistas_service, "obtener_doctor_por_dni", return_value={"dni": "40111222", "ofreceVirtual": True, "ofrecePresencial": True}), \
             patch.object(backend_app.doctor_repo, "obtener_reglas_fecha_para_reserva", return_value={
                 "bloqueado": True,
                 "motivoBloqueo": "Vacaciones",
                 "usaPersonalizado": True,
                 "ventanas": [],
             }):
            res = self.client.post("/api/agendar-cita", json={
                "dniDoctor": "40111222",
                "modalidad": "Virtual",
                "fechaHora": "2027-02-01T10:00:00",
            })
            self.assertEqual(res.status_code, 400)
            self.assertIn("vacaciones", res.get_json()["error"].lower())

    # -------------------------------------------------------
    # RF-76: Marcar Realizada / No asistió y notas clínicas
    # -------------------------------------------------------
    def test_rf76_seguimiento_y_notas_clinicas(self):
        seg, err = validar_seguimiento_cita("Realizada", "Paciente evoluciona favorablemente.")
        self.assertIsNone(err)
        self.assertEqual(seg["estado"], "Realizada")

        seg2, err2 = validar_seguimiento_cita("no asistio", "No se conectó a la sala.")
        self.assertIsNone(err2)
        self.assertEqual(seg2["estado"], "No asistió")

        _, err_bad = validar_seguimiento_cita("Cancelada", "Inválido")
        self.assertIsNotNone(err_bad)

        _, err_long = validar_seguimiento_cita("Realizada", "x" * 1501)
        self.assertIsNotNone(err_long)

        with self.client.session_transaction() as sess:
            sess["user_id"] = 99
            sess["rol"] = "Doctor"
            sess["dni_doctor"] = "40111222"

        with patch.object(backend_app.doctor_repo, "actualizar_seguimiento_cita", return_value=(
            {"idCita": 55, "estado": "Realizada", "notasClinicas": "Control en 30 días.", "idUsuarioPaciente": 7},
            None,
            200,
        )):
            res = self.client.put("/api/doctor/citas/55/seguimiento", json={
                "estado": "Realizada",
                "notasClinicas": "Control en 30 días.",
            })
            self.assertEqual(res.status_code, 200)
            self.assertEqual(res.get_json()["estado"], "Realizada")

    # -------------------------------------------------------
    # RF-77: Diario resumido solo con cita activa + consentimiento
    # -------------------------------------------------------
    def test_rf77_historial_diario_requiere_cita_activa_y_consentimiento(self):
        with self.client.session_transaction() as sess:
            sess["user_id"] = 99
            sess["rol"] = "Doctor"
            sess["dni_doctor"] = "40111222"

        # Sin consentimiento -> 403
        with patch.object(backend_app.doctor_repo, "obtener_historial_diario_paciente", return_value=(
            None,
            "Acceso restringido: la paciente no ha otorgado consentimiento de privacidad para compartir su Diario.",
            403,
        )):
            res_403 = self.client.get("/api/doctor/pacientes/12345678/historial-diario")
            self.assertEqual(res_403.status_code, 403)
            self.assertIn("consentimiento", res_403.get_json()["error"].lower())

        # Con cita activa + consentimiento -> 200
        resumen_fake = {
            "paciente": {"dniPaciente": "12345678", "nombre": "Ana Torres", "etapa": "Perimenopausia"},
            "periodoDias": 30,
            "resumen": {"totalRegistros": 12, "racha": 4, "promedioSueno": 6.8, "promedioEnergia": 3.5},
            "sintomasFrecuentes": [{"nombre": "Bochornos", "frecuencia": 8, "intensidadPromedio": 3.6}],
            "entradasRecientes": [],
        }
        with patch.object(backend_app.doctor_repo, "obtener_historial_diario_paciente", return_value=(resumen_fake, None, 200)):
            res_ok = self.client.get("/api/doctor/pacientes/12345678/historial-diario?dias=30")
            self.assertEqual(res_ok.status_code, 200)
            self.assertEqual(res_ok.get_json()["resumen"]["totalRegistros"], 12)

        # Paciente actualiza su consentimiento -> 200
        with self.client.session_transaction() as sess:
            sess["user_id"] = 7
            sess["rol"] = "Paciente"
        with patch.object(backend_app.doctor_repo, "actualizar_consentimiento_diario_usuario", return_value=True):
            res_cons = self.client.post("/api/privacidad/consentimiento-medico", json={"compartirDiarioDoctor": True})
            self.assertEqual(res_cons.status_code, 200)
            self.assertTrue(res_cons.get_json()["compartirDiarioDoctor"])

    # -------------------------------------------------------
    # RF-78: Notificaciones por correo al doctor
    # -------------------------------------------------------
    def test_rf78_correos_al_doctor_agendar_reprogramar_cancelar(self):
        enviados = []

        def fake_send(destino, nombre, asunto, html):
            enviados.append((destino, nombre, asunto, html))
            return True, None

        notif = NotificacionesService(
            connection_factory=MagicMock(),
            enviar_correo_fn=fake_send,
            executor=None,  # ejecución síncrona en test
        )

        detalle_fake = {
            "idCita": 88,
            "fechaHoraDt": datetime.datetime(2027, 2, 10, 10, 0),
            "fechaTexto": "10 de febrero de 2027",
            "horaTexto": "10:00 AM",
            "modalidad": "Virtual",
            "estado": "Confirmada",
            "enlaceVirtual": "https://meet.google.com/abc-defg-hij",
            "idUsuario": 7,
            "correo": "ana@example.com",
            "nombrePaciente": "Ana Torres",
            "doctor": "Dra. María Gómez",
            "especialidad": "Ginecología",
            "sede": "",
            "direccionSede": "",
            "notifCitas": True,
            "correoDoctor": "dra.maria@neuropausa.pe",
        }

        with patch.object(notif, "obtener_detalle_cita", return_value=detalle_fake):
            # 1. Agendar
            notif.enviar_confirmacion_cita_async(88)
            # 2. Reprogramar
            notif.enviar_aviso_reprogramacion_async(88, datetime.datetime(2027, 2, 8, 9, 0))
            # 3. Cancelar
            notif.enviar_aviso_cancelacion_async(88, "Imprevisto laboral")

        correos_doc = [e for e in enviados if e[0] == "dra.maria@neuropausa.pe"]
        self.assertEqual(len(correos_doc), 3)
        self.assertIn("nueva cita", correos_doc[0][2].lower())
        self.assertIn("reprogramada", correos_doc[1][2].lower())
        self.assertIn("cancelada", correos_doc[2][2].lower())
        self.assertIn("Imprevisto laboral", correos_doc[2][3])

    # -------------------------------------------------------
    # RF-79: Enlace de videollamada (Google Meet / Zoom)
    # -------------------------------------------------------
    def test_rf79_validacion_y_actualizacion_enlace_videollamada(self):
        ok_meet, _, err_meet = validar_enlace_videollamada("https://meet.google.com/abc-defg-hij")
        self.assertTrue(ok_meet)
        self.assertIsNone(err_meet)

        ok_zoom, _, err_zoom = validar_enlace_videollamada("https://us05web.zoom.us/j/1234567890")
        self.assertTrue(ok_zoom)
        self.assertIsNone(err_zoom)

        ok_http, _, _ = validar_enlace_videollamada("http://meet.google.com/abc-defg-hij")
        self.assertFalse(ok_http)

        ok_bad, _, _ = validar_enlace_videollamada("https://sitio-malicioso.example/sala")
        self.assertFalse(ok_bad)

        with self.client.session_transaction() as sess:
            sess["user_id"] = 99
            sess["rol"] = "Doctor"
            sess["dni_doctor"] = "40111222"

        # Enlace inválido -> 400
        res_inv = self.client.put("/api/doctor/citas/88/enlace-virtual", json={
            "enlaceVirtual": "https://otro-dominio.com/123",
        })
        self.assertEqual(res_inv.status_code, 400)

        # Enlace Google Meet válido -> 200
        with patch.object(backend_app.doctor_repo, "actualizar_enlace_virtual", return_value=(
            {"idCita": 88, "enlaceVirtual": "https://meet.google.com/xyz-abcd-efg", "idUsuarioPaciente": 7},
            None,
            200,
        )):
            res_ok = self.client.put("/api/doctor/citas/88/enlace-virtual", json={
                "enlaceVirtual": "https://meet.google.com/xyz-abcd-efg",
            })
            self.assertEqual(res_ok.status_code, 200)
            self.assertEqual(res_ok.get_json()["enlaceVirtual"], "https://meet.google.com/xyz-abcd-efg")


if __name__ == "__main__":
    unittest.main(verbosity=2)
