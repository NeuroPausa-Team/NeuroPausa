import datetime
import json
import os
import sys
import unittest
from unittest.mock import patch
from werkzeug.security import generate_password_hash

os.environ["RATE_LIMIT_ENABLED"] = "false"

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import app as backend_app


class FakePerfilCursor:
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
            or q.startswith("create table ")
            or q.startswith("savepoint ")
            or q.startswith("release savepoint ")
            or q.startswith("rollback to savepoint ")
        ):
            self._result = []
            return

        if "from usuario where idusuario = %s" in q and "fechanacimiento" in q:
            u = self.db["usuarios"].get(params[0])
            if not u:
                self._result = []
            else:
                self._result = [(
                    u["nombre"],
                    u["apellidos"],
                    u["correo"],
                    u["etapa"],
                    u["fecha_registro"],
                    u["trato"],
                    u["fecha_nacimiento"],
                    u["preferencias_ia"],
                )]
            return

        if "select nombre, apellidos, correo from usuario where idusuario = %s" in q:
            u = self.db["usuarios"].get(params[0])
            self._result = [(u["nombre"], u["apellidos"], u["correo"])] if u else []
            return

        if "select passwordhash, correo from usuario where idusuario = %s" in q:
            u = self.db["usuarios"].get(params[0])
            self._result = [(u["password_hash"], u["correo"])] if u else []
            return

        if "select passwordhash from usuario where idusuario = %s" in q:
            u = self.db["usuarios"].get(params[0])
            self._result = [(u["password_hash"],)] if u else []
            return

        if "select dnipaciente, telefono, direccion, edad from paciente where idusuario = %s" in q:
            p = self.db["pacientes"].get(params[0])
            self._result = [(p["dni"], p["telefono"], p["direccion"], p["edad"])] if p else []
            return

        if "select dnipaciente, telefono, direccion from paciente where idusuario = %s" in q:
            p = self.db["pacientes"].get(params[0])
            self._result = [(p["dni"], p["telefono"], p["direccion"])] if p else []
            return

        if "select dnipaciente from paciente where idusuario = %s" in q:
            p = self.db["pacientes"].get(params[0])
            self._result = [(p["dni"],)] if p else []
            return

        if "select distinct fecharegistro::date as fecha from diariosintoma" in q:
            self._result = [(d,) for d in self.db["fechas_diario"]]
            return

        if q.startswith("update usuario set passwordhash = %s where idusuario = %s"):
            nuevo_hash, uid = params
            self.db["usuarios"][uid]["password_hash"] = nuevo_hash
            self._result = []
            return

        if q.startswith("update usuario set preferenciasia = %s where idusuario = %s"):
            prefs_json, uid = params
            self.db["usuarios"][uid]["preferencias_ia"] = prefs_json
            self._result = []
            return

        if q.startswith("update usuario set"):
            uid = params[-1]
            u = self.db["usuarios"][uid]
            # Parse SET clauses in order
            set_part = sql.split("SET", 1)[1].split("WHERE", 1)[0]
            cols = [c.split("=")[0].strip().lower() for c in set_part.split(",")]
            for col, val in zip(cols, params[:-1]):
                if col == "nombre":
                    u["nombre"] = val
                elif col == "apellidos":
                    u["apellidos"] = val
                elif col == "tratopreferido":
                    u["trato"] = val
                elif col == "etapa":
                    u["etapa"] = val
                elif col == "fechanacimiento":
                    u["fecha_nacimiento"] = val
            self._result = []
            return

        if q.startswith("update paciente set"):
            uid = params[-1]
            p = self.db["pacientes"][uid]
            p["nombre"] = params[0]
            p["apellidos"] = params[1]
            p["telefono"] = params[2]
            p["direccion"] = params[3]
            if len(params) == 6:
                p["edad"] = params[4]
            self._result = []
            return

        if q.startswith("insert into soporteticket"):
            tid = len(self.db["tickets"]) + 1
            self.db["tickets"].append({
                "id": tid,
                "user_id": params[0],
                "correo": params[1],
                "categoria": params[2],
                "asunto": params[3],
                "mensaje": params[4],
            })
            self._result = [(tid,)]
            return

        if q.startswith("delete from "):
            if "from usuario where idusuario = %s" in q:
                self.db["usuarios"].pop(params[0], None)
            elif "from paciente where idusuario = %s" in q:
                self.db["pacientes"].pop(params[0], None)
            self._result = []
            return

        if "from diariosintoma d" in q:
            self._result = []
            return

        raise AssertionError(f"SQL no simulado en test_modulo8_perfil: {sql}")

    def fetchone(self):
        return self._result[0] if self._result else None

    def fetchall(self):
        return list(self._result)


class FakePerfilConn:
    def __init__(self, db):
        self.db = db

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        pass

    def cursor(self):
        return FakePerfilCursor(self.db)

    def commit(self):
        pass

    def rollback(self):
        pass


class Modulo8PerfilTests(unittest.TestCase):
    def setUp(self):
        hoy = datetime.date.today()
        self.db = {
            "usuarios": {
                1: {
                    "nombre": "Valeria",
                    "apellidos": "Campos",
                    "correo": "valeria@neuropausa.pe",
                    "etapa": "Perimenopausia",
                    "fecha_registro": datetime.datetime(2026, 3, 15, 10, 0, 0),
                    "trato": "femenino",
                    "fecha_nacimiento": datetime.date(1978, 6, 12),
                    "preferencias_ia": None,
                    "password_hash": generate_password_hash("ActualPass1"),
                }
            },
            "pacientes": {
                1: {
                    "dni": "40998877",
                    "nombre": "Valeria",
                    "apellidos": "Campos",
                    "telefono": "987654321",
                    "direccion": "Av. Larco 123",
                    "edad": 47,
                }
            },
            "fechas_diario": [hoy, hoy - datetime.timedelta(days=1)],
            "tickets": [],
        }

        backend_app.app.config["TESTING"] = True
        backend_app._TRATO_COLUMNA_LISTA = False
        backend_app._PERFIL_SCHEMA_LISTO = False
        backend_app._diario_schema_checked = False
        self.client = backend_app.app.test_client()
        with self.client.session_transaction() as sess:
            sess["user_id"] = 1

        self.patch_conn = patch.object(backend_app, "get_connection", side_effect=lambda: FakePerfilConn(self.db))
        self.patch_sub = patch.object(
            backend_app,
            "obtener_suscripcion_usuario",
            return_value={"plan": "mensual", "estado": "activa", "diasRestantes": 22},
        )
        self.patch_citas = patch.object(backend_app.especialistas_service, "obtener_citas_usuario", return_value=[])
        self.patch_email = patch.object(backend_app._email_executor, "submit")

        self.patch_conn.start()
        self.patch_sub.start()
        self.patch_citas.start()
        self.mock_email = self.patch_email.start()

    def tearDown(self):
        self.patch_conn.stop()
        self.patch_sub.stop()
        self.patch_citas.stop()
        self.patch_email.stop()

    def test_rf65_y_rf67_perfil_datos_y_edicion_completa(self):
        res = self.client.get("/api/perfil-datos")
        self.assertEqual(res.status_code, 200)
        data = res.get_json()
        self.assertEqual(data["planNombre"], "Plan NeuroPausa+ Mensual")
        self.assertEqual(data["miembroDesde"], "Marzo 2026")
        self.assertEqual(data["racha"], 2)
        self.assertEqual(data["fechaNacimiento"], "1978-06-12")
        self.assertEqual(data["etapa"], "Perimenopausia")

        # Editar datos incluyendo fecha de nacimiento y etapa
        res_upd = self.client.post(
            "/api/actualizar-perfil",
            json={
                "nombre": "Valeria Elena",
                "apellidos": "Campos Ruiz",
                "telefono": "+51 999 888 777",
                "direccion": "Miraflores, Lima",
                "fechaNacimiento": "1976-11-20",
                "etapa": "Menopausia",
                "tratoPreferido": "neutro",
            },
        )
        self.assertEqual(res_upd.status_code, 200)
        self.assertEqual(self.db["usuarios"][1]["etapa"], "Menopausia")
        self.assertEqual(self.db["usuarios"][1]["fecha_nacimiento"], datetime.date(1976, 11, 20))
        self.assertEqual(self.db["pacientes"][1]["telefono"], "+51 999 888 777")

        # Fecha inválida -> 400
        res_bad = self.client.post(
            "/api/actualizar-perfil",
            json={"nombre": "Valeria", "fechaNacimiento": "2025-01-01"},
        )
        self.assertEqual(res_bad.status_code, 400)

    def test_rf66_cambiar_contrasena_con_verificacion_vigente(self):
        # Contraseña actual incorrecta -> 400
        res_wrong = self.client.post(
            "/api/cambiar-contrasena",
            json={
                "passwordActual": "Incorrecta1",
                "nuevaPassword": "NuevaPassword2",
                "confirmPassword": "NuevaPassword2",
            },
        )
        self.assertEqual(res_wrong.status_code, 400)

        # Nueva igual a actual -> 400
        res_same = self.client.post(
            "/api/cambiar-contrasena",
            json={
                "passwordActual": "ActualPass1",
                "nuevaPassword": "ActualPass1",
                "confirmPassword": "ActualPass1",
            },
        )
        self.assertEqual(res_same.status_code, 400)

        # Cambio válido -> 200
        res_ok = self.client.post(
            "/api/cambiar-contrasena",
            json={
                "passwordActual": "ActualPass1",
                "nuevaPassword": "NuevaPassword2",
                "confirmPassword": "NuevaPassword2",
            },
        )
        self.assertEqual(res_ok.status_code, 200)

    def test_rf68_preferencias_ia_persistentes(self):
        res = self.client.post(
            "/api/preferencias-ia",
            json={
                "sugerenciasDiarias": True,
                "incluirDiarioAnalisis": False,
                "alertasPatronInusual": True,
            },
        )
        self.assertEqual(res.status_code, 200)
        body = res.get_json()
        self.assertFalse(body["preferenciasIA"]["incluirDiarioAnalisis"])

        res_get = self.client.get("/api/perfil-datos")
        self.assertFalse(res_get.get_json()["preferenciasIA"]["incluirDiarioAnalisis"])

    def test_rf69_portabilidad_json_y_pdf(self):
        res_json = self.client.get("/api/exportar-datos?formato=json")
        self.assertEqual(res_json.status_code, 200)
        self.assertIn("application/json", res_json.content_type)
        self.assertIn("attachment", res_json.headers.get("Content-Disposition", ""))
        payload = json.loads(res_json.data.decode("utf-8"))
        self.assertEqual(payload["cuenta"]["correo"], "valeria@neuropausa.pe")
        self.assertEqual(payload["suscripcion"]["planNombre"], "Plan NeuroPausa+ Mensual")

        res_pdf = self.client.get("/api/exportar-datos?formato=pdf")
        self.assertEqual(res_pdf.status_code, 200)
        self.assertIn("application/pdf", res_pdf.content_type)
        self.assertTrue(res_pdf.data.startswith(b"%PDF-1.4"))
        self.assertIn(b"%%EOF", res_pdf.data)

    def test_rf70_eliminacion_cuenta_doble_confirmacion(self):
        # Falta frase ELIMINAR -> 400
        res_no_phrase = self.client.post(
            "/api/eliminar-cuenta",
            json={"password": "ActualPass1", "confirmado": True, "confirmacionTexto": "BORRAR"},
        )
        self.assertEqual(res_no_phrase.status_code, 400)

        # Contraseña incorrecta -> 401
        res_bad_pwd = self.client.post(
            "/api/eliminar-cuenta",
            json={"password": "WrongPassword1", "confirmado": True, "confirmacionTexto": "ELIMINAR"},
        )
        self.assertEqual(res_bad_pwd.status_code, 401)

        # Doble confirmación correcta -> 200 y elimina cuenta + limpia sesión
        res_ok = self.client.post(
            "/api/eliminar-cuenta",
            json={"password": "ActualPass1", "confirmado": True, "confirmacionTexto": "ELIMINAR"},
        )
        self.assertEqual(res_ok.status_code, 200)
        self.assertNotIn(1, self.db["usuarios"])
        self.assertEqual(self.client.get("/api/perfil-datos").status_code, 401)

    def test_rf71_soporte_faq_y_formulario_contacto(self):
        res_faq = self.client.get("/api/soporte-faq")
        self.assertEqual(res_faq.status_code, 200)
        self.assertGreaterEqual(len(res_faq.get_json()), 4)

        # Mensaje muy corto -> 400
        res_short = self.client.post(
            "/api/soporte-contacto",
            json={"categoria": "Cuenta y acceso", "asunto": "Ayuda", "mensaje": "Hola"},
        )
        self.assertEqual(res_short.status_code, 400)

        # Envío válido -> 201 y crea ticket + envía notificación asíncrona
        res_ok = self.client.post(
            "/api/soporte-contacto",
            json={
                "categoria": "Privacidad y datos",
                "asunto": "Consulta sobre exportación de datos",
                "mensaje": "Hola equipo, quisiera saber cada cuánto tiempo puedo descargar mi reporte.",
            },
        )
        self.assertEqual(res_ok.status_code, 201)
        self.assertEqual(res_ok.get_json()["ticketId"], 1)
        self.assertEqual(len(self.db["tickets"]), 1)
        self.mock_email.assert_called_once()


if __name__ == "__main__":
    unittest.main(verbosity=2)
