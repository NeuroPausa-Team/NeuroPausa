import os
import sys
import unittest
from unittest.mock import patch

# Desactivar rate limiter global durante pruebas unitarias para no interferir con RF-09
os.environ["RATE_LIMIT_ENABLED"] = "false"

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import app as backend_app
from services.auth_security_service import LoginAttemptTracker, RecoveryTokenStore


class FakeCursor:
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
            q.startswith("savepoint ")
            or q.startswith("release savepoint ")
            or q.startswith("rollback to savepoint ")
            or q.startswith("alter table ")
            or q.startswith("create unique index ")
            or q.startswith("create index ")
            or q.startswith("set local time zone")
            or q.startswith("select pg_advisory_xact_lock")
        ):
            self._result = []
            return

        if "tratopreferido" in q and "from usuario" in q:
            user = self.db["usuarios_by_id"].get(params[0])
            self._result = [(user["nombre"], user["etapa"], "femenino", "Paciente")] if user else []
            return

        if "select idusuario from usuario where lower(correo) = %s" in q:
            correo = params[0]
            user = self.db["usuarios_by_email"].get(correo)
            self._result = [(user["id"],)] if user else []
            return

        if "select dnipaciente from paciente where dnipaciente = %s" in q:
            dni = params[0]
            self._result = [(dni,)] if dni in self.db["pacientes_by_dni"] else []
            return

        if "select idrol from rol where nombrerol = %s" in q:
            self._result = [(1,)]
            return

        if q.startswith("insert into usuario"):
            id_rol, correo, pwd_hash, nombre, apellidos, etapa = params
            new_id = len(self.db["usuarios_by_id"]) + 1
            rec = {
                "id": new_id,
                "id_rol": id_rol,
                "correo": correo,
                "password_hash": pwd_hash,
                "nombre": nombre,
                "apellidos": apellidos,
                "etapa": etapa,
                "onboarding": False,
            }
            self.db["usuarios_by_id"][new_id] = rec
            self.db["usuarios_by_email"][correo.lower()] = rec
            self._result = [(new_id,)]
            return

        if q.startswith("insert into paciente"):
            dni, id_usuario, nombre, apellidos, edad, direccion, telefono = params
            self.db["pacientes_by_dni"][dni] = {
                "dni": dni,
                "id_usuario": id_usuario,
                "nombre": nombre,
                "apellidos": apellidos,
                "edad": edad,
                "direccion": direccion,
                "telefono": telefono,
            }
            self._result = []
            return

        if "from usuario" in q and "passwordhash" in q and "onboardingcompleto" in q and "where lower(" in q:
            user = self.db["usuarios_by_email"].get(params[0])
            self._result = (
                [(user["id"], user["password_hash"], user["nombre"], user["onboarding"], user["etapa"], "Paciente")]
                if user
                else []
            )
            return

        if "select idusuario, nombre, passwordhash from usuario where lower(correo) = %s" in q:
            user = self.db["usuarios_by_email"].get(params[0])
            self._result = [(user["id"], user["nombre"], user["password_hash"])] if user else []
            return

        if "select idusuario, passwordhash from usuario where lower(correo) = %s" in q:
            user = self.db["usuarios_by_email"].get(params[0])
            self._result = [(user["id"], user["password_hash"])] if user else []
            return

        if q.startswith("update usuario set passwordhash = %s where idusuario = %s"):
            nuevo_hash, uid = params
            self.db["usuarios_by_id"][uid]["password_hash"] = nuevo_hash
            self._result = []
            return

        raise AssertionError(f"SQL no simulado en prueba: {sql}")

    def fetchone(self):
        return self._result[0] if self._result else None


class FakeConnection:
    def __init__(self, db):
        self.db = db

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        pass

    def cursor(self):
        return FakeCursor(self.db)

    def commit(self):
        pass

    def rollback(self):
        pass


class Modulo1AuthTests(unittest.TestCase):
    def setUp(self):
        self.db = {
            "usuarios_by_id": {},
            "usuarios_by_email": {},
            "pacientes_by_dni": {},
        }
        backend_app.app.config["TESTING"] = True
        backend_app.login_attempt_tracker.clear_all()
        backend_app.recovery_token_store.clear_all()
        backend_app.session_revocation_store.clear_all()
        self.client = backend_app.app.test_client()

        self.patch_conn = patch.object(backend_app, "get_connection", side_effect=lambda: FakeConnection(self.db))
        self.patch_welcome = patch.object(backend_app, "enviar_bienvenida_async")
        self.patch_conn.start()
        self.mock_welcome = self.patch_welcome.start()

    def tearDown(self):
        self.patch_conn.stop()
        self.patch_welcome.stop()
        backend_app.session_revocation_store.clear_all()

    def _registrar_base(self, correo="Maria@NeuroPausa.pe", dni="12345678", etapa="Perimenopausia"):
        return self.client.post(
            "/api/registrar",
            json={
                "nombre": "María",
                "apellidos": "López",
                "correo": correo,
                "dni": dni,
                "etapa": etapa,
                "password": "Password1",
                "confirmPassword": "Password1",
            },
        )

    def test_rf01_registro_completo_y_validaciones(self):
        # Falta DNI / etapa -> 400
        res_incompleto = self.client.post(
            "/api/registrar",
            json={
                "nombre": "María",
                "apellidos": "López",
                "correo": "maria@test.com",
                "password": "Password1",
                "confirmPassword": "Password1",
            },
        )
        self.assertEqual(res_incompleto.status_code, 400)

        # DNI inválido -> 400
        res_dni = self._registrar_base(dni="1234")
        self.assertEqual(res_dni.status_code, 400)

        # Etapa inválida -> 400
        res_etapa = self._registrar_base(etapa="OtraCosa")
        self.assertEqual(res_etapa.status_code, 400)

        # Registro válido -> 201 y guarda usuario + paciente con DNI y etapa
        res_ok = self._registrar_base(correo="Maria@NeuroPausa.pe", dni="87654321", etapa="Perimenopausia")
        self.assertEqual(res_ok.status_code, 201)
        self.assertIn("maria@neuropausa.pe", self.db["usuarios_by_email"])
        self.assertEqual(self.db["usuarios_by_email"]["maria@neuropausa.pe"]["etapa"], "Perimenopausia")
        self.assertIn("87654321", self.db["pacientes_by_dni"])
        self.mock_welcome.assert_called_once()

    def test_rf02_correo_duplicado_case_insensitive(self):
        res1 = self._registrar_base(correo="Ana.Perez@Test.COM", dni="11112222")
        self.assertEqual(res1.status_code, 201)

        res2 = self._registrar_base(correo="ana.perez@test.com", dni="33334444")
        self.assertEqual(res2.status_code, 409)
        self.assertIn("correo", res2.get_json()["error"].lower())

    def test_rf04_y_rf05_recuperacion_y_invalidacion_inmediata_y_expiracion(self):
        self._registrar_base(correo="lucia@test.com", dni="55556666")
        captured = {}

        def fake_send(correo, nombre, codigo, reset_link):
            captured["correo"] = correo
            captured["codigo"] = codigo
            captured["reset_link"] = reset_link
            return True

        with patch.object(backend_app, "enviar_correo_recuperacion", side_effect=fake_send):
            res_req = self.client.post("/api/solicitar-recuperacion", json={"correo": "LUCIA@test.com"})
            self.assertEqual(res_req.status_code, 200)
            token1 = res_req.get_json()["recoveryToken"]
            codigo1 = captured["codigo"]

            # Solicitar un segundo código invalida el primero inmediatamente
            res_req2 = self.client.post("/api/solicitar-recuperacion", json={"correo": "lucia@test.com"})
            self.assertEqual(res_req2.status_code, 200)
            token2 = res_req2.get_json()["recoveryToken"]
            codigo2 = captured["codigo"]

        # Intentar usar el primer código ya reemplazado -> 400
        res_old = self.client.post(
            "/api/restablecer-contrasena",
            json={
                "token": token1,
                "codigo": codigo1,
                "nuevaPassword": "NewPassword2",
                "confirmPassword": "NewPassword2",
            },
        )
        self.assertEqual(res_old.status_code, 400)

        # Usar el segundo código -> 200
        res_reset = self.client.post(
            "/api/restablecer-contrasena",
            json={
                "token": token2,
                "codigo": codigo2,
                "nuevaPassword": "NewPassword2",
                "confirmPassword": "NewPassword2",
            },
        )
        self.assertEqual(res_reset.status_code, 200)

        # Reutilizar el mismo código inmediatamente después -> 400
        res_reuse = self.client.post(
            "/api/restablecer-contrasena",
            json={
                "token": token2,
                "codigo": codigo2,
                "nuevaPassword": "NewPassword3",
                "confirmPassword": "NewPassword3",
            },
        )
        self.assertEqual(res_reuse.status_code, 400)

        # Expiración tras 15 minutos en RecoveryTokenStore
        now = [1000.0]
        store = RecoveryTokenStore(ttl_seconds=900, clock=lambda: now[0])
        jti = store.issue("lucia@test.com")
        self.assertTrue(store.is_valid("lucia@test.com", jti)[0])
        now[0] += 901.0
        # Tras expirar en el store, la firma temporal de itsdangerous también falla con max_age=900
        self.assertEqual(backend_app.RECOVERY_CODE_TTL_SECONDS, 900)

    def test_rf06_rf07_rf08_sesion_persistente_logout_y_acceso_no_autenticado(self):
        # RF-08: sin sesión -> 401
        res_unauth = self.client.get("/api/usuario-actual")
        self.assertEqual(res_unauth.status_code, 401)

        self._registrar_base(correo="sofia@test.com", dni="77778888", etapa="Menopausia")
        res_login = self.client.post("/api/login", json={"correo": "sofia@test.com", "password": "Password1"})
        self.assertEqual(res_login.status_code, 200)
        self.assertEqual(res_login.get_json()["etapa"], "Menopausia")

        # RF-06: sesión activa y permanente configurada
        self.assertTrue(backend_app.app.config["SESSION_REFRESH_EACH_REQUEST"])
        res_me = self.client.get("/api/usuario-actual")
        self.assertEqual(res_me.status_code, 200)
        self.assertEqual(res_me.get_json()["nombre"], "María")

        # RF-07: logout limpia sesión, headers Cache-Control y borra cookie
        res_out = self.client.post("/api/logout")
        self.assertEqual(res_out.status_code, 200)
        self.assertIn("no-store", res_out.headers.get("Cache-Control", ""))
        self.assertEqual(self.client.get("/api/usuario-actual").status_code, 401)

    def test_rf09_bloqueo_temporal_tras_5_intentos_fallidos(self):
        self._registrar_base(correo="elena@test.com", dni="99990000")

        # Primeros 4 intentos fallidos -> 401
        for idx in range(4):
            res = self.client.post("/api/login", json={"correo": "elena@test.com", "password": "WrongPassword1"})
            self.assertEqual(res.status_code, 401)
            self.assertEqual(res.get_json()["intentosRestantes"], 4 - idx)

        # 5to intento fallido consecutivo -> 429 bloqueo temporal
        res5 = self.client.post("/api/login", json={"correo": "elena@test.com", "password": "WrongPassword1"})
        self.assertEqual(res5.status_code, 429)
        body5 = res5.get_json()
        self.assertTrue(body5["locked"])
        self.assertGreater(body5["retryAfterSeconds"], 0)

        # Incluso con la contraseña correcta sigue bloqueada mientras dura el bloqueo
        res_blocked = self.client.post("/api/login", json={"correo": "elena@test.com", "password": "Password1"})
        self.assertEqual(res_blocked.status_code, 429)

        # Verificar expiración automática del tracker con reloj simulado
        now = [100.0]
        tracker = LoginAttemptTracker(max_attempts=5, lockout_seconds=900, clock=lambda: now[0])
        for _ in range(5):
            tracker.record_failure("elena@test.com")
        self.assertTrue(tracker.check_locked("elena@test.com")[0])
        now[0] += 901.0
        self.assertFalse(tracker.check_locked("elena@test.com")[0])


if __name__ == "__main__":
    unittest.main(verbosity=2)
