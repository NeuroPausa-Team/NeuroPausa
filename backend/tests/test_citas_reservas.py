import datetime
import os
import sys
import unittest
from unittest.mock import patch

os.environ["RATE_LIMIT_ENABLED"] = "false"

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import app as backend_app
from services.citas_rules_service import (
    ahora_peru,
    cita_ya_finalizo,
    generar_bloques_dia,
    generar_contenido_ics,
    puede_reprogramar_cita,
    puede_unirse_videollamada,
    validar_horario_cita,
)


class FakeCitasCursor:
    def __init__(self, db):
        self.db = db
        self._result = []

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        pass

    def execute(self, sql, params=None):
        q = " ".join(sql.split()).lower()
        params = params or ()

        if (
            q.startswith("alter table ")
            or q.startswith("create unique index ")
            or q.startswith("create index ")
            or q.startswith("create table ")
            or q.startswith("delete from notif")
            or q.startswith("set local time zone")
            or q.startswith("select pg_advisory_xact_lock")
            or "from doctorbloqueo" in q
            or "recordatorio" in q
        ):
            self._result = []
            return

        if "select count(*) from doctordisponibilidad" in q:
            self._result = [(0,)]
            return

        if "select dnipaciente from paciente where idusuario = %s" in q:
            dni = self.db["dni_by_user"].get(params[0])
            self._result = [(dni,)] if dni else []
            return

        if "select fechahoracita from cita where dnidoctor = %s" in q:
            dni_doc, fecha_obj = params
            rows = [
                (c["fecha_hora"],)
                for c in self.db["citas"].values()
                if c["dni_doctor"] == dni_doc
                and c["fecha_hora"].date() == fecha_obj
                and c["estado"] != "Cancelada"
            ]
            self._result = rows
            return

        if "select fechahoracita from cita where dnipaciente = %s" in q:
            dni_pac, fecha_obj = params
            rows = [
                (c["fecha_hora"],)
                for c in self.db["citas"].values()
                if c["dni_paciente"] == dni_pac
                and c["fecha_hora"].date() == fecha_obj
                and c["estado"] != "Cancelada"
            ]
            self._result = rows
            return

        if "select 1 from cita where dnidoctor = %s and fechahoracita = %s" in q:
            if "idcita <> %s" in q:
                dni_doc, fh, exc_id = params
                match = any(
                    c["dni_doctor"] == dni_doc
                    and c["fecha_hora"] == fh
                    and c["id"] != exc_id
                    and c["estado"] != "Cancelada"
                    for c in self.db["citas"].values()
                )
            else:
                dni_doc, fh = params
                match = any(
                    c["dni_doctor"] == dni_doc
                    and c["fecha_hora"] == fh
                    and c["estado"] != "Cancelada"
                    for c in self.db["citas"].values()
                )
            self._result = [(1,)] if match else []
            return

        if "select 1 from cita where dnipaciente = %s and fechahoracita = %s" in q:
            if "idcita <> %s" in q:
                dni_pac, fh, exc_id = params
                match = any(
                    c["dni_paciente"] == dni_pac
                    and c["fecha_hora"] == fh
                    and c["id"] != exc_id
                    and c["estado"] != "Cancelada"
                    for c in self.db["citas"].values()
                )
            else:
                dni_pac, fh = params
                match = any(
                    c["dni_paciente"] == dni_pac
                    and c["fecha_hora"] == fh
                    and c["estado"] != "Cancelada"
                    for c in self.db["citas"].values()
                )
            self._result = [(1,)] if match else []
            return

        if q.startswith("insert into cita"):
            dni_pac, dni_doc, id_sede, fh, mod = params
            cid = self.db["next_id"]
            self.db["next_id"] += 1
            self.db["citas"][cid] = {
                "id": cid,
                "dni_paciente": dni_pac,
                "dni_doctor": dni_doc,
                "id_sede": id_sede,
                "fecha_hora": fh,
                "modalidad": mod,
                "estado": "Confirmada",
                "codigo_reserva": None,
                "enlace_virtual": None,
                "calificacion": None,
                "resena": None,
            }
            self._result = [(cid,)]
            return

        if q.startswith("update cita set codigoreserva = %s, enlacevirtual = %s where idcita = %s"):
            cod, url, cid = params
            self.db["citas"][cid]["codigo_reserva"] = cod
            self.db["citas"][cid]["enlace_virtual"] = url
            self._result = []
            return

        if "select nombresede, direccion from sede where idsede = %s" in q:
            s = self.db["sedes"].get(params[0])
            self._result = [(s["nombre"], s["direccion"])] if s else []
            return

        if "select idcita, dnidoctor, fechahoracita, tipocita, estado, codigoreserva" in q and "from cita" in q:
            cid, dni_pac = params
            c = self.db["citas"].get(cid)
            if c and c["dni_paciente"] == dni_pac:
                self._result = [(c["id"], c["dni_doctor"], c["fecha_hora"], c["modalidad"], c["estado"], c["codigo_reserva"], c.get("id_sede"))]
            else:
                self._result = []
            return

        if q.startswith("update cita set fechahoracita = %s, estado = 'confirmada' where idcita = %s"):
            fh, cid, dni_pac = params
            c = self.db["citas"][cid]
            if c["dni_paciente"] == dni_pac:
                c["fecha_hora"] = fh
                c["estado"] = "Confirmada"
            self._result = []
            return

        if "select idcita, estado from cita where idcita = %s and dnipaciente = %s" in q:
            cid, dni_pac = params
            c = self.db["citas"].get(cid)
            self._result = [(c["id"], c["estado"])] if (c and c["dni_paciente"] == dni_pac) else []
            return

        if q.startswith("update cita set estado = 'cancelada' where idcita = %s"):
            cid, dni_pac = params
            if self.db["citas"][cid]["dni_paciente"] == dni_pac:
                self.db["citas"][cid]["estado"] = "Cancelada"
            self._result = []
            return

        if "select idcita, estado, fechahoracita from cita where idcita = %s and dnipaciente = %s" in q:
            cid, dni_pac = params
            c = self.db["citas"].get(cid)
            self._result = [(c["id"], c["estado"], c["fecha_hora"])] if (c and c["dni_paciente"] == dni_pac) else []
            return

        if q.startswith("update cita set estado = 'realizada', calificacion = %s, resenaprivada = %s"):
            cal, resena, cid, dni_pac = params
            c = self.db["citas"][cid]
            if c["dni_paciente"] == dni_pac:
                c["estado"] = "Realizada"
                c["calificacion"] = cal
                c["resena"] = resena
            self._result = []
            return

        if q.startswith("update cita set estado = 'realizada' where dnipaciente ="):
            user_id, limite = params
            dni_pac = self.db["dni_by_user"].get(user_id)
            for c in self.db["citas"].values():
                if c["dni_paciente"] == dni_pac and c["estado"] in ("Programada", "Confirmada") and c["fecha_hora"] <= limite:
                    c["estado"] = "Realizada"
            self._result = []
            return

        if "from cita c join paciente p" in q:
            user_id = params[0]
            dni_pac = self.db["dni_by_user"].get(user_id)
            items = [c for c in self.db["citas"].values() if c["dni_paciente"] == dni_pac]
            items.sort(key=lambda x: x["fecha_hora"], reverse=True)
            rows = []
            for c in items:
                doc = self.db["doctores"][c["dni_doctor"]]
                sede = self.db["sedes"].get(c["id_sede"], {"nombre": None, "direccion": None})
                rows.append((
                    c["id"],
                    c["fecha_hora"],
                    c["modalidad"],
                    c["estado"],
                    c["dni_doctor"],
                    doc["nombre"],
                    doc["apellidos"],
                    doc["especialidad"],
                    c["id_sede"],
                    sede["nombre"],
                    sede["direccion"],
                    c["codigo_reserva"],
                    c["enlace_virtual"],
                    c["calificacion"],
                    c["resena"],
                ))
            self._result = rows
            return

        raise AssertionError(f"SQL no simulado en test_modulo6_citas: {sql}")

    def fetchone(self):
        return self._result[0] if self._result else None

    def fetchall(self):
        return list(self._result)


class FakeCitasConnection:
    def __init__(self, db):
        self.db = db

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        pass

    def cursor(self):
        return FakeCitasCursor(self.db)

    def commit(self):
        pass

    def rollback(self):
        pass

    def close(self):
        pass


class Modulo6CitasTests(unittest.TestCase):
    def setUp(self):
        self.db = {
            "dni_by_user": {1: "11111111", 2: "22222222"},
            "doctores": {
                "DOC1": {"nombre": "Elena", "apellidos": "Vargas", "especialidad": "Ginecología"},
                "DOC2": {"nombre": "Sofía", "apellidos": "Rojas", "especialidad": "Psicología"},
            },
            "sedes": {
                1: {"nombre": "Sede Miraflores", "direccion": "Av. Pardo 123"},
            },
            "citas": {},
            "next_id": 1,
        }
        backend_app.app.config["TESTING"] = True
        backend_app.especialistas_service._repo._citas_schema_checked = False
        backend_app.especialistas_service._cache_citas.invalidate(1)
        backend_app.especialistas_service._cache_citas.invalidate(2)

        self.client = backend_app.app.test_client()
        self._login_as(1)

        self.patch_conn = patch.object(backend_app, "get_connection", side_effect=lambda: FakeCitasConnection(self.db))
        self.patch_repo_conn = patch.object(
            backend_app.especialistas_service._repo,
            "_get_connection",
            side_effect=lambda: FakeCitasConnection(self.db),
        )
        self.patch_doc_lookup = patch.object(
            backend_app.especialistas_service,
            "obtener_doctor_por_dni",
            side_effect=lambda dni: {
                "dni": dni,
                "nombre": f"Dra. {self.db['doctores'][dni]['nombre']} {self.db['doctores'][dni]['apellidos']}",
                "especialidad": self.db["doctores"][dni]["especialidad"],
                "ofreceVirtual": True,
                "ofrecePresencial": True,
            } if dni in self.db["doctores"] else None,
        )
        self.patch_conn.start()
        self.patch_repo_conn.start()
        self.patch_doc_lookup.start()

        self.extra_patches = []
        if hasattr(backend_app, "notificaciones_service"):
            for nombre_attr in dir(backend_app.notificaciones_service):
                if nombre_attr == "asegurar_esquema" or nombre_attr.endswith("_async"):
                    p = patch.object(backend_app.notificaciones_service, nombre_attr)
                    p.start()
                    self.extra_patches.append(p)

    def tearDown(self):
        for p in self.extra_patches:
            p.stop()
        self.patch_conn.stop()
        self.patch_repo_conn.stop()
        self.patch_doc_lookup.stop()

    def _login_as(self, user_id):
        with self.client.session_transaction() as sess:
            sess["user_id"] = user_id
            sess["nombre"] = f"Usuaria {user_id}"

    def _manana(self, hora=10, minuto=0):
        d = ahora_peru().date() + datetime.timedelta(days=2)
        return datetime.datetime(d.year, d.month, d.day, hora, minuto, 0)

    def test_rf44_rf45_rf46_validaciones_horarios_y_bloques_30_min(self):
        ahora = datetime.datetime(2026, 12, 26, 10, 0, 0)
        # RF-44: pasado -> rechazado
        ok_pasado, _ = validar_horario_cita(datetime.datetime(2026, 12, 26, 9, 30, 0), "Presencial", ahora=ahora)
        self.assertFalse(ok_pasado)
        # RF-45: horarios absurdos (03:30 a. m. y 23:00 p. m.) -> rechazados
        ok_madrugada, _ = validar_horario_cita(datetime.datetime(2026, 12, 27, 3, 30, 0), "Presencial", ahora=ahora)
        self.assertFalse(ok_madrugada)
        ok_noche, _ = validar_horario_cita(datetime.datetime(2026, 12, 27, 23, 0, 0), "Virtual", ahora=ahora)
        self.assertFalse(ok_noche)
        # RF-45: virtual extendido 21:00 -> permitido; presencial 21:00 -> rechazado
        self.assertTrue(validar_horario_cita(datetime.datetime(2026, 12, 27, 21, 0, 0), "Virtual", ahora=ahora)[0])
        self.assertFalse(validar_horario_cita(datetime.datetime(2026, 12, 27, 21, 0, 0), "Presencial", ahora=ahora)[0])
        # RF-46: minutos arbitrarios 08:53 -> rechazado; 09:30 -> permitido
        self.assertFalse(validar_horario_cita(datetime.datetime(2026, 12, 27, 8, 53, 0), "Presencial", ahora=ahora)[0])
        self.assertTrue(validar_horario_cita(datetime.datetime(2026, 12, 27, 9, 30, 0), "Presencial", ahora=ahora)[0])

        # Generador de bloques
        bloques = generar_bloques_dia(datetime.date(2026, 12, 27), "Presencial", ocupados_doctor={"09:00"}, ahora=ahora)
        self.assertEqual(bloques[0]["hora"], "08:00")
        b0900 = next(b for b in bloques if b["hora"] == "09:00")
        self.assertFalse(b0900["disponible"])
        self.assertEqual(b0900["motivo"], "ocupado_doctor")

    def test_rf43_rf47_rf48_rf54_rf57_agendar_comprobante_y_anti_colisiones(self):
        fh = self._manana(10, 30).isoformat()

        # RF-43 + RF-54: Agendar cita virtual -> 201 con comprobante y código de reserva
        res1 = self.client.post(
            "/api/agendar-cita",
            json={"dniDoctor": "DOC1", "modalidad": "Virtual", "fechaHora": fh},
        )
        self.assertEqual(res1.status_code, 201)
        comp = res1.get_json()["comprobante"]
        self.assertTrue(comp["codigoReserva"].startswith("NP-"))
        self.assertIn("meet.jit.si", comp["enlaceVirtual"])

        # RF-48: Misma paciente intenta agendar con OTRO doctor a la misma hora -> 409 Conflict
        res_pac_col = self.client.post(
            "/api/agendar-cita",
            json={"dniDoctor": "DOC2", "modalidad": "Presencial", "idSede": 1, "fechaHora": fh},
        )
        self.assertEqual(res_pac_col.status_code, 409)
        self.assertEqual(res_pac_col.get_json()["conflictType"], "paciente")

        # RF-47 + RF-57: Otra paciente intenta agendar con el MISMO doctor a la misma hora -> 409 Conflict
        self._login_as(2)
        res_doc_col = self.client.post(
            "/api/agendar-cita",
            json={"dniDoctor": "DOC1", "modalidad": "Virtual", "fechaHora": fh},
        )
        self.assertEqual(res_doc_col.status_code, 409)
        self.assertEqual(res_doc_col.get_json()["conflictType"], "doctor")

    def test_rf50_rf51_rf55_reprogramar_cancelar_libera_horario_y_descarga_ics(self):
        fh1 = self._manana(11, 0).isoformat()
        fh2 = self._manana(12, 0).isoformat()

        res = self.client.post(
            "/api/agendar-cita",
            json={"dniDoctor": "DOC1", "modalidad": "Presencial", "idSede": 1, "fechaHora": fh1},
        )
        id_cita = res.get_json()["comprobante"]["idCita"]

        # RF-55: Descargar archivo .ics válido
        res_ics = self.client.get(f"/api/citas/{id_cita}/ics")
        self.assertEqual(res_ics.status_code, 200)
        self.assertIn("text/calendar", res_ics.content_type)
        self.assertIn("BEGIN:VCALENDAR", res_ics.get_data(as_text=True))

        # RF-50: Reprogramar cita (>= 2h anticipación)
        res_reprog = self.client.put(f"/api/citas/{id_cita}/reprogramar", json={"fechaHora": fh2})
        self.assertEqual(res_reprog.status_code, 200)

        # Regla de < 2 horas de anticipación -> rechazada
        ahora_fijo = datetime.datetime(2026, 12, 26, 10, 0, 0)
        puede_1h, _ = puede_reprogramar_cita(datetime.datetime(2026, 12, 26, 11, 0, 0), "Confirmada", ahora=ahora_fijo)
        self.assertFalse(puede_1h)

        # RF-51: Cancelar cita y verificar que otra paciente ahora SÍ puede reservar ese mismo horario
        res_cancel = self.client.post(f"/api/citas/{id_cita}/cancelar")
        self.assertEqual(res_cancel.status_code, 200)
        self.assertEqual(res_cancel.get_json()["estado"], "Cancelada")

        self._login_as(2)
        res_libre = self.client.post(
            "/api/agendar-cita",
            json={"dniDoctor": "DOC1", "modalidad": "Presencial", "idSede": 1, "fechaHora": fh2},
        )
        self.assertEqual(res_libre.status_code, 201)

    def test_rf52_rf53_rf58_auto_realizada_videollamada_15min_y_resena_privada(self):
        # RF-53: Ventana de videollamada <= 15 minutos
        ahora = datetime.datetime(2026, 12, 26, 10, 0, 0)
        self.assertTrue(puede_unirse_videollamada(datetime.datetime(2026, 12, 26, 10, 10, 0), "Virtual", "Confirmada", ahora))
        self.assertFalse(puede_unirse_videollamada(datetime.datetime(2026, 12, 26, 11, 0, 0), "Virtual", "Confirmada", ahora))

        # RF-52 + RF-58: Cita pasada se marca automáticamente como Realizada y permite reseña privada
        fh_pasada = ahora_peru() - datetime.timedelta(hours=3)
        self.db["citas"][99] = {
            "id": 99,
            "dni_paciente": "11111111",
            "dni_doctor": "DOC1",
            "id_sede": None,
            "fecha_hora": fh_pasada,
            "modalidad": "Virtual",
            "estado": "Confirmada",
            "codigo_reserva": "NP-20261226-0099",
            "enlace_virtual": "https://meet.jit.si/NeuroPausa-NP-20261226-0099",
            "calificacion": None,
            "resena": None,
        }

        citas = self.client.get("/api/mis-citas").get_json()
        self.assertEqual(citas[0]["estado"], "Realizada")
        self.assertTrue(cita_ya_finalizo(fh_pasada))

        res_resena = self.client.post(
            "/api/citas/99/resena",
            json={"calificacion": 5, "resena": "Excelente atención y empatía durante la consulta."},
        )
        self.assertEqual(res_resena.status_code, 200)
        self.assertEqual(res_resena.get_json()["calificacion"], 5)

        # Verificar contenido ICS helper directo
        ics = generar_contenido_ics(99, "NP-20261226-0099", "Dra. Elena Vargas", "Ginecología", "Virtual", fh_pasada)
        self.assertIn("END:VCALENDAR", ics)

    def test_solicitar_cita_publica_envia_correo_y_valida_sede_virtual(self):
        enviados = []

        def fake_enviar(correo_dest, nombre_dest, asunto, html_content):
            enviados.append((correo_dest, nombre_dest, asunto, html_content))
            return True, None

        with patch.object(backend_app.notificaciones_service, "_enviar_correo_html", side_effect=fake_enviar):
            # Modalidad Virtual: limpia sede aunque venga enviada y envía correo
            res_virtual = self.client.post(
                "/api/solicitar-cita-publica",
                json={
                    "nombre": "Ana Torres",
                    "edad": 48,
                    "correo": "ana@ejemplo.com",
                    "telefono": "+51 999 888 777",
                    "modalidad": "Virtual",
                    "sede": "Miraflores",
                    "fechaPreferida": "2027-01-15",
                    "horaPreferida": "10:00",
                    "motivo": "Consulta sobre insomnio",
                },
            )
            self.assertEqual(res_virtual.status_code, 201)
            data_v = res_virtual.get_json()
            self.assertTrue(data_v["correoEnviado"])
            self.assertEqual(data_v["solicitud"]["sede"], "")
            self.assertEqual(len(enviados), 1)
            self.assertEqual(enviados[0][0], "ana@ejemplo.com")
            self.assertIn("Virtual", enviados[0][3])
            self.assertNotIn("Miraflores", enviados[0][3])

            # Modalidad Presencial sin sede -> 400
            res_sin_sede = self.client.post(
                "/api/solicitar-cita-publica",
                json={
                    "nombre": "Ana Torres",
                    "edad": 48,
                    "correo": "ana@ejemplo.com",
                    "telefono": "+51 999 888 777",
                    "modalidad": "Presencial",
                    "sede": "",
                },
            )
            self.assertEqual(res_sin_sede.status_code, 400)

            # Modalidad Presencial con sede -> 201 y correo incluye sede
            res_pres = self.client.post(
                "/api/solicitar-cita-publica",
                json={
                    "nombre": "Ana Torres",
                    "edad": 48,
                    "correo": "ana@ejemplo.com",
                    "telefono": "+51 999 888 777",
                    "modalidad": "Presencial",
                    "sede": "San Isidro",
                },
            )
            self.assertEqual(res_pres.status_code, 201)
            self.assertEqual(len(enviados), 2)
            self.assertIn("San Isidro", enviados[1][3])


if __name__ == "__main__":
    unittest.main(verbosity=2)
