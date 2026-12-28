import os
import sys
import unittest
from datetime import datetime, timedelta
from unittest.mock import patch

os.environ["RATE_LIMIT_ENABLED"] = "false"

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import app as backend_app
from services.especialistas_service import (
    EspecialistasRepository,
    EspecialistasService,
    _enriquecer_doctor,
)
from services.salud_service import TTLCache


SAMPLE_ESPECIALIDADES = [
    {"id": 1, "nombre": "Endocrinología"},
    {"id": 2, "nombre": "Ginecología"},
    {"id": 3, "nombre": "Neuropsicología"},
    {"id": 4, "nombre": "Nutrición"},
    {"id": 5, "nombre": "Psicología"},
    {"id": 6, "nombre": "Psiquiatría"},
]

SAMPLE_SEDES = [
    {"id": 10, "nombre": "Sede Miraflores", "direccion": "Av. Pardo 450, Miraflores"},
    {"id": 11, "nombre": "Clínica San Isidro", "direccion": "Av. Camino Real 820, San Isidro"},
]

SAMPLE_DOCTORES_RAW = [
    {
        "dni": "40111222",
        "nombre_raw": "María",
        "apellidos_raw": "Gómez Pérez",
        "id_especialidad": 2,
        "especialidad": "Ginecología",
        "centro_afiliado": None,
        "biografia": "Ginecóloga dedicada al climaterio y menopausia.",
        "experiencia_menopausia": "12 años en salud hormonal femenina.",
        "idiomas": "Español, Inglés",
        "ofrece_virtual": True,
        "ofrece_presencial": True,
        "foto_url": "https://cdn.example.com/maria.jpg",
    },
    {
        "dni": "40333444",
        "nombre_raw": "Carlos",
        "apellidos_raw": "Mendoza Ruiz",
        "id_especialidad": 1,
        "especialidad": "Endocrinología",
        "centro_afiliado": "Clínica San Isidro",
        "biografia": None,
        "experiencia_menopausia": None,
        "idiomas": None,
        "ofrece_virtual": None,
        "ofrece_presencial": None,
        "foto_url": None,
    },
    {
        "dni": "40555666",
        "nombre_raw": "Lucía",
        "apellidos_raw": "Salazar Ríos",
        "id_especialidad": 5,
        "especialidad": "Psicología",
        "centro_afiliado": None,
        "biografia": None,
        "experiencia_menopausia": None,
        "idiomas": "Español, Quechua",
        "ofrece_virtual": True,
        "ofrece_presencial": False,
        "foto_url": None,
    },
]


class FakeRepo:
    def obtener_catalogo_completo(self):
        return {
            "especialidades": list(SAMPLE_ESPECIALIDADES),
            "doctores": [_enriquecer_doctor(d, SAMPLE_SEDES) for d in SAMPLE_DOCTORES_RAW],
            "sedes": list(SAMPLE_SEDES),
        }

    def obtener_citas_usuario(self, user_id):
        return []


class FakeCitaCursor:
    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        pass

    def execute(self, sql, params=None):
        q = " ".join(sql.split()).lower()
        if "select dnipaciente from paciente" in q:
            self._result = [("12345678",)]
        elif "select 1 from cita" in q:
            self._result = []
        elif q.startswith("insert into cita"):
            self._result = [(101,)]
        elif "select nombresede, direccion from sede" in q:
            self._result = [("Clínica San Isidro", "Av. Rivera Navarrete 123")]
        else:
            self._result = []

    def fetchone(self):
        return self._result[0] if self._result else None


class FakeCitaConn:
    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        pass

    def cursor(self):
        return FakeCitaCursor()

    def commit(self):
        pass

    def rollback(self):
        pass


class Modulo5EspecialistasTests(unittest.TestCase):
    def setUp(self):
        self.service = EspecialistasService(
            repository=FakeRepo(),
            cache_catalogo=TTLCache(ttl_seconds=300),
            cache_citas=TTLCache(ttl_seconds=60),
        )
        backend_app.app.config["TESTING"] = True
        self.client = backend_app.app.test_client()
        self.patch_service = patch.object(backend_app, "especialistas_service", self.service)
        self.patch_service.start()

    def tearDown(self):
        self.patch_service.stop()

    def test_rf38_directorio_campos_esenciales(self):
        res = self.client.get("/api/especialistas")
        self.assertEqual(res.status_code, 200)
        doctores = res.get_json()
        self.assertEqual(len(doctores), 3)

        maria = next(d for d in doctores if d["dni"] == "40111222")
        self.assertEqual(maria["nombre"], "Dra. María Gómez Pérez")
        self.assertEqual(maria["especialidad"], "Ginecología")
        self.assertEqual(maria["iniciales"], "MG")
        self.assertEqual(maria["fotoUrl"], "https://cdn.example.com/maria.jpg")
        self.assertTrue(maria["sedePrincipal"])

        carlos = next(d for d in doctores if d["dni"] == "40333444")
        self.assertEqual(carlos["nombre"], "Dr. Carlos Mendoza Ruiz")
        self.assertEqual(carlos["iniciales"], "CM")
        self.assertIsNone(carlos["fotoUrl"])
        self.assertEqual(carlos["sedePrincipal"], "Clínica San Isidro")

    def test_rf39_filtrar_por_categoria(self):
        res_id = self.client.get("/api/especialistas?especialidad=2")
        self.assertEqual(res_id.status_code, 200)
        data_id = res_id.get_json()
        self.assertEqual(len(data_id), 1)
        self.assertEqual(data_id[0]["especialidad"], "Ginecología")

        # También soporta filtrado por nombre sin tildes
        res_nombre = self.client.get("/api/especialistas?especialidad=endocrinologia")
        self.assertEqual(res_nombre.status_code, 200)
        data_nombre = res_nombre.get_json()
        self.assertEqual(len(data_nombre), 1)
        self.assertEqual(data_nombre[0]["dni"], "40333444")

    def test_rf40_buscar_por_nombre_y_filtrar_por_modalidad(self):
        # Búsqueda sin tildes ni mayúsculas
        res_q = self.client.get("/api/especialistas?q=maria")
        self.assertEqual(res_q.status_code, 200)
        self.assertEqual([d["dni"] for d in res_q.get_json()], ["40111222"])

        # Filtro modalidad Virtual (María y Lucía)
        res_virt = self.client.get("/api/especialistas?modalidad=Virtual")
        self.assertEqual(res_virt.status_code, 200)
        self.assertEqual(
            {d["dni"] for d in res_virt.get_json()},
            {"40111222", "40555666"},
        )

        # Filtro modalidad Presencial (María y Carlos)
        res_pres = self.client.get("/api/especialistas?modalidad=Presencial")
        self.assertEqual(res_pres.status_code, 200)
        self.assertEqual(
            {d["dni"] for d in res_pres.get_json()},
            {"40111222", "40333444"},
        )

        # Combinación categoría + búsqueda + modalidad
        res_combo = self.client.get("/api/especialistas?especialidad=1&q=carlos&modalidad=Virtual")
        self.assertEqual(res_combo.status_code, 200)
        self.assertEqual(res_combo.get_json(), [])

    def test_rf41_perfil_ampliado_especialista(self):
        # Con datos explícitos de BD
        res_maria = self.client.get("/api/especialistas/40111222")
        self.assertEqual(res_maria.status_code, 200)
        maria = res_maria.get_json()
        self.assertEqual(maria["biografia"], "Ginecóloga dedicada al climaterio y menopausia.")
        self.assertEqual(maria["experienciaMenopausia"], "12 años en salud hormonal femenina.")
        self.assertEqual(maria["idiomas"], ["Español", "Inglés"])
        self.assertEqual(len(maria["sedesDisponibles"]), 2)

        # Con fallback curado por especialidad y sede emparejada
        res_carlos = self.client.get("/api/especialistas/40333444")
        self.assertEqual(res_carlos.status_code, 200)
        carlos = res_carlos.get_json()
        self.assertTrue(len(carlos["biografia"]) > 20)
        self.assertTrue(len(carlos["experienciaMenopausia"]) > 20)
        self.assertIn("Español", carlos["idiomas"])
        self.assertEqual(len(carlos["sedesDisponibles"]), 1)
        self.assertEqual(carlos["sedesDisponibles"][0]["nombre"], "Clínica San Isidro")

        # Especialista inexistente -> 404
        res_404 = self.client.get("/api/especialistas/99999999")
        self.assertEqual(res_404.status_code, 404)

    def test_rf42_modalidad_disponible_y_validacion_agendar_cita(self):
        doctores = {d["dni"]: d for d in self.service.obtener_doctores()}

        self.assertTrue(doctores["40111222"]["ofreceVirtual"])
        self.assertFalse(doctores["40111222"]["soloPresencial"])
        self.assertEqual(doctores["40111222"]["modalidadEtiqueta"], "Virtual y presencial")

        # Carlos tiene centroAfiliado y ofrece_virtual=None -> solo presencial en clínica
        self.assertFalse(doctores["40333444"]["ofreceVirtual"])
        self.assertTrue(doctores["40333444"]["soloPresencial"])
        self.assertEqual(doctores["40333444"]["modalidadEtiqueta"], "Solo presencial en clínica")

        # Lucía solo virtual
        self.assertTrue(doctores["40555666"]["ofreceVirtual"])
        self.assertFalse(doctores["40555666"]["ofrecePresencial"])
        self.assertEqual(doctores["40555666"]["modalidadEtiqueta"], "Solo virtual (en línea)")

        # Intentar agendar Virtual con Carlos (solo presencial) -> 400
        with self.client.session_transaction() as sess:
            sess["user_id"] = 1

        dia_base = datetime.now() + timedelta(days=5)
        while dia_base.weekday() >= 5:
            dia_base += timedelta(days=1)
        fecha_futura = dia_base.replace(hour=10, minute=0, second=0, microsecond=0).isoformat()
        with patch.object(backend_app, "get_connection", return_value=FakeCitaConn()), \
             patch.object(
                 backend_app.doctor_repo,
                 "obtener_reglas_fecha_para_reserva",
                 return_value={"bloqueado": False, "motivoBloqueo": "", "usaPersonalizado": False, "ventanas": []},
             ), \
             patch.object(backend_app.especialistas_service._repo, "_asegurar_esquema_citas", create=True), \
             patch.object(backend_app.notificaciones_service, "enviar_confirmacion_cita_async"), \
             patch.object(backend_app.auditoria_service, "registrar_evento"):
            res_bad = self.client.post(
                "/api/agendar-cita",
                json={
                    "dniDoctor": "40333444",
                    "modalidad": "Virtual",
                    "idSede": None,
                    "fechaHora": fecha_futura,
                },
            )
            self.assertEqual(res_bad.status_code, 400)
            self.assertIn("presencial", res_bad.get_json()["error"].lower())

            # Agendar Presencial con Carlos -> 201
            res_ok = self.client.post(
                "/api/agendar-cita",
                json={
                    "dniDoctor": "40333444",
                    "modalidad": "Presencial",
                    "idSede": 11,
                    "fechaHora": fecha_futura,
                },
            )
            self.assertEqual(res_ok.status_code, 201)


if __name__ == "__main__":
    unittest.main(verbosity=2)
