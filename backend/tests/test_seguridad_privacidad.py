import datetime
import os
import re
import subprocess
import sys
import unittest
from unittest.mock import patch
from werkzeug.security import check_password_hash

os.environ["RATE_LIMIT_ENABLED"] = "false"

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BACKEND_DIR)

import app as backend_app
from services.security_privacy_service import (
    ALLOWED_ORIGINS,
    InMemoryRateLimiter,
    asegurar_ssl_database_url,
    construir_dashboard_url,
    es_hash_seguro,
    es_origen_permitido,
    hash_password_seguro,
    obtener_origen_permitido,
    validar_reset_base_url,
)


class FakeIDORCursor:
    """Simula BD con 2 pacientes (Paciente A = user 1, Paciente B = user 2) para pruebas RNF-09 y RNF-12."""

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

        if q.startswith("alter table ") or q.startswith("create table "):
            self._result = []
            return

        if "select dnipaciente from paciente where idusuario = %s" in q:
            dni = self.db["dni_by_user"].get(params[0])
            self._result = [(dni,)] if dni else []
            return

        if "select iddiario from diariosintoma where iddiario = %s and dnipaciente = %s" in q:
            id_d, dni = params
            rec = self.db["diarios"].get(id_d)
            self._result = [(id_d,)] if (rec and rec["dni"] == dni) else []
            return

        if "from cita c" in q and "where c.idcita = %s and c.dnipaciente = %s" in q:
            id_c, dni = params
            rec = self.db["citas"].get(id_c)
            self._result = [(id_c,)] if (rec and rec["dni"] == dni) else []
            return

        if "select idcita" in q and "from cita" in q and "dnipaciente = %s" in q:
            id_c, dni = params[0], params[1]
            rec = self.db["citas"].get(id_c)
            self._result = [(id_c,)] if (rec and rec["dni"] == dni) else []
            return

        if "select coalesce(consentimientosalud, true), fechaconsentimientosalud from usuario where idusuario = %s" in q:
            u = self.db["consentimiento"].get(params[0])
            self._result = [(u["aceptado"], u["fecha"])] if u else []
            return

        if q.startswith("update usuario set consentimientosalud = %s, fechaconsentimientosalud = %s where idusuario = %s"):
            aceptado, fecha, uid = params
            self.db["consentimiento"][uid] = {"aceptado": aceptado, "fecha": fecha}
            self._result = []
            return

        self._result = []

    def fetchone(self):
        return self._result[0] if self._result else None

    def fetchall(self):
        return list(self._result)


class FakeIDORConn:
    def __init__(self, db):
        self.db = db

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        pass

    def cursor(self):
        return FakeIDORCursor(self.db)

    def commit(self):
        pass

    def rollback(self):
        pass


class ModuloSeguridadPrivacidadTests(unittest.TestCase):
    def setUp(self):
        backend_app.app.config["TESTING"] = True
        self.client = backend_app.app.test_client()
        self.db = {
            "dni_by_user": {1: "11111111", 2: "22222222"},
            "diarios": {
                999: {"dni": "22222222", "nota": "Nota privada de Paciente B"},
            },
            "citas": {
                888: {"dni": "22222222", "estado": "Programada"},
            },
            "consentimiento": {
                1: {"aceptado": True, "fecha": datetime.datetime(2026, 4, 1, 10, 0, 0)},
            },
        }

    def test_rnf05_hashing_seguro_scrypt(self):
        hashed = hash_password_seguro("ClaveSegura123")
        self.assertTrue(hashed.startswith("scrypt:"))
        self.assertNotIn("ClaveSegura123", hashed)
        self.assertTrue(es_hash_seguro(hashed))
        self.assertFalse(es_hash_seguro("ClaveSegura123"))
        self.assertTrue(check_password_hash(hashed, "ClaveSegura123"))

    def test_rnf06_tls_database_url_y_cabeceras_seguridad(self):
        remota = "postgresql://user:pass@db.supabase.co:6543/postgres"
        remota_tls = asegurar_ssl_database_url(remota)
        self.assertIn("sslmode=require", remota_tls)

        local = "postgresql://user:pass@localhost:5432/neuropausa"
        self.assertEqual(asegurar_ssl_database_url(local), local)

        res = self.client.get("/")
        self.assertEqual(res.headers.get("X-Content-Type-Options"), "nosniff")
        self.assertEqual(res.headers.get("X-Frame-Options"), "DENY")
        self.assertEqual(res.headers.get("Referrer-Policy"), "strict-origin-when-cross-origin")

        # En producción, peticiones HTTP sin TLS deben rechazarse con 403
        with patch.object(backend_app, "IS_PRODUCTION", True):
            res_http = self.client.get("/api/especialidades", headers={"X-Forwarded-Proto": "http"})
            self.assertEqual(res_http.status_code, 403)

    def test_rnf07_auditoria_sql_parametrizado(self):
        with open(os.path.join(BACKEND_DIR, "app.py"), encoding="utf-8") as f:
            app_src = f.read()
        # No debe existir interpolación directa de nombres de tabla en DELETE/INSERT
        self.assertNotRegex(app_src, r'cursor\.execute\(f"DELETE FROM \{')
        self.assertNotRegex(app_src, r"cursor\.execute\(f'DELETE FROM \{")

    def test_rnf08_cors_estricto_y_proteccion_origin(self):
        self.assertIn("https://neuropausa-team.github.io", ALLOWED_ORIGINS)
        self.assertTrue(es_origen_permitido("https://neuropausa-team.github.io"))
        self.assertFalse(es_origen_permitido("https://atacante.evil.com"))
        self.assertFalse(es_origen_permitido("*"))

        self.assertEqual(
            obtener_origen_permitido("https://atacante.evil.com", is_production=True),
            "https://neuropausa-team.github.io",
        )
        self.assertEqual(
            validar_reset_base_url("https://phishing.evil.com/recuperar.html"),
            "https://neuropausa-team.github.io/NeuroPausa/frontend/auth/presentation/pages/recuperar.html",
        )
        # Regresión Stripe 404: GitHub Pages debe incluir /NeuroPausa; local no
        self.assertEqual(
            construir_dashboard_url("https://neuropausa-team.github.io", is_production=True),
            "https://neuropausa-team.github.io/NeuroPausa/frontend/dashboard/presentation/pages/dashboard.html",
        )
        self.assertEqual(
            construir_dashboard_url("https://atacante.evil.com", is_production=True),
            "https://neuropausa-team.github.io/NeuroPausa/frontend/dashboard/presentation/pages/dashboard.html",
        )
        self.assertEqual(
            construir_dashboard_url("http://127.0.0.1:5501", is_production=False),
            "http://127.0.0.1:5501/frontend/dashboard/presentation/pages/dashboard.html",
        )

        # Petición POST con Origin no autorizado -> 403
        res_bad_origin = self.client.post(
            "/api/login",
            json={"correo": "test@test.com", "password": "Password1"},
            headers={"Origin": "https://atacante.evil.com"},
        )
        self.assertEqual(res_bad_origin.status_code, 403)

    def test_rnf09_proteccion_idor_diario_y_citas(self):
        # Iniciar sesión como Paciente A (user_id=1)
        with self.client.session_transaction() as sess:
            sess["user_id"] = 1

        with patch.object(backend_app, "get_connection", side_effect=lambda: FakeIDORConn(self.db)), \
             patch.object(backend_app.especialistas_service, "obtener_citas_usuario", return_value=[]):
            # Intentar editar diario #999 perteneciente a Paciente B -> 404
            res_put = self.client.put(
                "/api/diario/999",
                json={"energia": "Bien", "calidadSueno": 4, "sintomas": [], "comentarios": "hacked"},
            )
            self.assertEqual(res_put.status_code, 404)

            # Intentar eliminar diario #999 perteneciente a Paciente B -> 404
            res_del = self.client.delete("/api/diario/999")
            self.assertEqual(res_del.status_code, 404)

            # Intentar cancelar cita #888 perteneciente a Paciente B -> 404
            res_cancel = self.client.post("/api/citas/888/cancelar", json={"motivo": "Intento IDOR"})
            self.assertEqual(res_cancel.status_code, 404)

            # Intentar descargar ICS de cita #888 perteneciente a Paciente B -> 404
            res_ics = self.client.get("/api/citas/888/ics")
            self.assertEqual(res_ics.status_code, 404)

        # Los datos de Paciente B siguen intactos
        self.assertIn(999, self.db["diarios"])
        self.assertEqual(self.db["citas"][888]["estado"], "Programada")

    def test_rnf10_secretos_fuera_del_repositorio(self):
        repo_root = os.path.abspath(os.path.join(BACKEND_DIR, ".."))
        tracked = subprocess.check_output(["git", "ls-files"], cwd=repo_root, text=True).splitlines()
        self.assertNotIn(".env", tracked)
        self.assertNotIn("backend/.env", tracked)

        env_example = os.path.join(BACKEND_DIR, ".env.example")
        self.assertTrue(os.path.exists(env_example))
        with open(env_example, encoding="utf-8") as f:
            contenido = f.read()
        self.assertIn("DATABASE_URL=", contenido)
        self.assertIn("SECRET_KEY=", contenido)
        self.assertIn("BREVO_API_KEY=", contenido)
        self.assertNotRegex(contenido, r"xkeysib-[A-Za-z0-9]{20,}")

    def test_rnf11_rate_limiting_en_memoria(self):
        now = [100.0]
        rl = InMemoryRateLimiter(enabled=True, clock=lambda: now[0])
        for _ in range(3):
            self.assertTrue(rl.is_allowed("login:1.2.3.4", 3, 60))
        self.assertFalse(rl.is_allowed("login:1.2.3.4", 3, 60))

        # Tras vencer la ventana de 60s vuelve a permitir
        now[0] += 61.0
        self.assertTrue(rl.is_allowed("login:1.2.3.4", 3, 60))

    def test_rnf12_no_store_y_consentimiento_explicito_datos_salud(self):
        with self.client.session_transaction() as sess:
            sess["user_id"] = 1

        with patch.object(backend_app, "get_connection", side_effect=lambda: FakeIDORConn(self.db)):
            res_get = self.client.get("/api/privacidad/consentimiento-salud")
            self.assertEqual(res_get.status_code, 200)
            self.assertIn("no-store", res_get.headers.get("Cache-Control", ""))
            self.assertEqual(res_get.headers.get("Pragma"), "no-cache")
            self.assertTrue(res_get.get_json()["consentimientoSalud"])

            res_post = self.client.post(
                "/api/privacidad/consentimiento-salud",
                json={"consentimientoSalud": False},
            )
            self.assertEqual(res_post.status_code, 200)
            self.assertFalse(res_post.get_json()["consentimientoSalud"])
            self.assertFalse(self.db["consentimiento"][1]["aceptado"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
