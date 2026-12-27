import os
import sys
import unittest

os.environ["DISABLE_REMINDER_SCHEDULER"] = "true"
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import app as app_module  # noqa: E402
from services.admin_service import AdminService  # noqa: E402


class TestAdminYAuditoria(unittest.TestCase):
    def setUp(self):
        self.client = app_module.app.test_client()

    def test_rutas_modulo_10_registradas(self):
        rules = {r.rule for r in app_module.app.url_map.iter_rules()}
        esperadas = {
            "/api/admin/especialistas",
            "/api/admin/especialistas/<dni>",
            "/api/admin/especialistas/<dni>/estado",
            "/api/admin/sedes",
            "/api/admin/sedes/<int:id_sede>",
            "/api/admin/sedes/<int:id_sede>/estado",
            "/api/admin/metricas",
            "/api/admin/auditoria-correos",
            "/api/admin/auditoria-eventos",
            "/api/admin/usuarios/<int:id_usuario>/rol",
            "/api/privacidad/consentimiento",
        }
        for ruta in esperadas:
            self.assertIn(ruta, rules)

    def test_admin_endpoints_bloquean_sin_sesion_401(self):
        for path in (
            "/api/admin/metricas",
            "/api/admin/especialistas",
            "/api/admin/sedes",
            "/api/admin/auditoria-correos",
            "/api/admin/auditoria-eventos",
        ):
            res = self.client.get(path)
            self.assertEqual(res.status_code, 401, f"Esperado 401 en {path}")

    def test_admin_endpoints_bloquean_paciente_403(self):
        with self.client.session_transaction() as sess:
            sess["user_id"] = 999
            sess["rol"] = "Paciente"

        for path in (
            "/api/admin/metricas",
            "/api/admin/especialistas",
            "/api/admin/sedes",
            "/api/admin/auditoria-correos",
            "/api/admin/auditoria-eventos",
        ):
            res = self.client.get(path)
            self.assertEqual(res.status_code, 403, f"Esperado 403 en {path}")

    def test_validaciones_admin_service_especialista_y_sede(self):
        svc = AdminService(connection_factory=lambda: None)
        _, err_dni, code_dni = svc.crear_especialista({"dni": "123", "nombre": "A", "apellidos": "B", "correo": "a@b.com", "password": "Password1", "especialidades": [1]})
        self.assertEqual(code_dni, 400)
        self.assertIn("DNI", err_dni)

        _, err_pwd, code_pwd = svc.crear_especialista({"dni": "12345678", "nombre": "A", "apellidos": "B", "correo": "a@b.com", "password": "123", "especialidades": [1]})
        self.assertEqual(code_pwd, 400)
        self.assertIn("contraseña", err_pwd)

        _, err_sede, code_sede = svc.crear_sede({"nombre": "", "direccion": ""})
        self.assertEqual(code_sede, 400)
        self.assertIn("obligatorios", err_sede)

        _, err_rol, code_rol = svc.cambiar_rol_usuario(1, "SuperHacker")
        self.assertEqual(code_rol, 400)
        self.assertIn("Rol inválido", err_rol)


if __name__ == "__main__":
    unittest.main()
