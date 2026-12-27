from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import datetime
import os
import sys
import threading
import time
import unittest
from unittest.mock import MagicMock, patch
import psycopg2

os.environ["RATE_LIMIT_ENABLED"] = "false"
os.environ["DISABLE_REMINDER_SCHEDULER"] = "true"

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import app as backend_app
from database.conexion import DatabasePool
from services.integridad_service import (
    DDL_INDICES_INTEGRIDAD,
    INDICE_CITA_DOCTOR_ACTIVA,
    INDICE_CITA_PACIENTE_ACTIVA,
    INDICE_USUARIO_CORREO,
    IntegridadDatosService,
    a_iso_lima,
    ahora_lima,
    clasificar_error_integridad,
    ejecutar_con_reintento_transaccional,
    hoy_lima,
    normalizar_datetime_lima,
    transaccion_atomica,
)


class RNFIntegridadConcurrenciaTests(unittest.TestCase):
    def setUp(self):
        backend_app.app.config["TESTING"] = True
        self.client = backend_app.app.test_client()

    # ===========================================================
    # RNF-13: ÍNDICES ÚNICOS Y ANTI-DUPLICADOS EN EL MISMO MILISEGUNDO
    # ===========================================================

    def test_rnf13_ddl_contiene_indices_unicos_exactos(self):
        ddl_unido = "\n".join(DDL_INDICES_INTEGRIDAD)
        self.assertIn(f"CREATE UNIQUE INDEX IF NOT EXISTS {INDICE_USUARIO_CORREO}", ddl_unido)
        self.assertIn("ON Usuario (LOWER(Correo))", ddl_unido)
        self.assertIn(f"CREATE UNIQUE INDEX IF NOT EXISTS {INDICE_CITA_DOCTOR_ACTIVA}", ddl_unido)
        self.assertIn("ON Cita (DNIDoctor, FechaHoraCita)", ddl_unido)
        self.assertIn("COALESCE(Estado, 'Programada') <> 'Cancelada'", ddl_unido)

        # Clasificación de errores de unicidad PostgreSQL
        tipo_u, msg_u = clasificar_error_integridad(
            psycopg2.IntegrityError(f'duplicate key value violates unique constraint "{INDICE_USUARIO_CORREO}"')
        )
        self.assertEqual(tipo_u, "correo")
        self.assertIn("correo", msg_u.lower())

        tipo_d, msg_d = clasificar_error_integridad(
            psycopg2.IntegrityError(f'duplicate key value violates unique constraint "{INDICE_CITA_DOCTOR_ACTIVA}"')
        )
        self.assertEqual(tipo_d, "doctor")
        self.assertIn("horario", msg_d.lower())

    def test_rnf13_endpoint_verificacion_integridad(self):
        with self.client.session_transaction() as sess:
            sess["user_id"] = 1

        estado_mock = {
            "indicesRequeridos": [INDICE_USUARIO_CORREO, INDICE_CITA_DOCTOR_ACTIVA, INDICE_CITA_PACIENTE_ACTIVA],
            "indicesPresentes": [INDICE_CITA_DOCTOR_ACTIVA, INDICE_CITA_PACIENTE_ACTIVA, INDICE_USUARIO_CORREO],
            "faltantes": [],
            "integridadCompleta": True,
            "zonaHorariaBD": "America/Lima",
            "zonaHorariaApp": "America/Lima",
            "ahoraLima": a_iso_lima(ahora_lima()),
        }
        with patch.object(backend_app.integridad_service, "asegurar_indices", return_value=True), \
             patch.object(backend_app.integridad_service, "verificar_indices", return_value=estado_mock):
            res = self.client.get("/api/integridad/estado")
            self.assertEqual(res.status_code, 200)
            body = res.get_json()
            self.assertTrue(body["integridadCompleta"])
            self.assertEqual(body["zonaHorariaBD"], "America/Lima")

    def test_rnf13_concurrencia_40_citas_mismo_milisegundo_doctor(self):
        """40 solicitudes simultáneas al mismo doctor y horario -> estrictamente 1 creada (201) y 39 conflictos (409)."""
        db_lock = threading.Lock()
        citas_activas = set()  # simula idx_cita_doctor_fecha_activa (dni_doctor, fecha_hora)
        seq_id = {"val": 0}
        barrier = threading.Barrier(40)

        class ConcurrentCitaCursor:
            def __init__(self):
                self._res = []

            def execute(self, sql, params=None):
                q = " ".join(sql.split()).lower()
                params = params or ()
                if (
                    q.startswith("set local time zone")
                    or q.startswith("select pg_advisory_xact_lock")
                    or q.startswith("alter table ")
                    or q.startswith("create unique index ")
                    or q.startswith("update cita set codigoreserva")
                ):
                    self._res = []
                    return
                if "select dnipaciente from paciente where idusuario = %s" in q:
                    self._res = [(f"7000{params[0]:04d}",)]
                    return
                if "select 1 from cita where dnidoctor = %s" in q:
                    # Simula ventana de race condition antes del INSERT
                    time.sleep(0.002)
                    with db_lock:
                        self._res = [(1,)] if (params[0], params[1]) in citas_activas else []
                    return
                if "select 1 from cita where dnipaciente = %s" in q:
                    self._res = []
                    return
                if q.startswith("insert into cita"):
                    _, dni_doc, _, fh, _ = params
                    with db_lock:
                        clave = (dni_doc, fh)
                        if clave in citas_activas:
                            raise psycopg2.IntegrityError(
                                f'duplicate key value violates unique constraint "{INDICE_CITA_DOCTOR_ACTIVA}"'
                            )
                        citas_activas.add(clave)
                        seq_id["val"] += 1
                        self._res = [(seq_id["val"],)]
                    return
                self._res = []

            def fetchone(self):
                return self._res[0] if self._res else None

            def close(self):
                pass

            def __enter__(self): return self
            def __exit__(self, *a): pass

        class ConcurrentCitaConn:
            def cursor(self): return ConcurrentCitaCursor()
            def commit(self): pass
            def rollback(self): pass
            def close(self): pass
            def __enter__(self): return self
            def __exit__(self, *a): pass

        fecha_slot = "2027-04-12T10:00:00"

        def agendar_worker(user_idx):
            client = backend_app.app.test_client()
            with client.session_transaction() as sess:
                sess["user_id"] = user_idx
                sess["rol"] = "Paciente"
            barrier.wait()  # liberar los 40 hilos en el mismo milisegundo
            resp = client.post("/api/agendar-cita", json={
                "dniDoctor": "40111222",
                "modalidad": "Virtual",
                "fechaHora": fecha_slot,
            })
            return resp.status_code

        with patch.object(backend_app, "get_connection", side_effect=lambda: ConcurrentCitaConn()), \
             patch.object(backend_app.integridad_service, "asegurar_indices", return_value=True), \
             patch.object(backend_app.especialistas_service, "obtener_doctor_por_dni", return_value={
                 "dni": "40111222", "nombre": "Dra. María Gómez", "especialidad": "Ginecología",
                 "ofreceVirtual": True, "ofrecePresencial": True,
             }), \
             patch.object(backend_app.doctor_repo, "obtener_reglas_fecha_para_reserva", return_value={
                 "bloqueado": False, "motivoBloqueo": None, "usaPersonalizado": False, "ventanas": [],
             }), \
             patch.object(backend_app.notificaciones_service, "enviar_confirmacion_cita_async"), \
             patch.object(backend_app.auditoria_service, "registrar_evento"):
            with ThreadPoolExecutor(max_workers=40) as ex:
                resultados = list(ex.map(agendar_worker, range(1, 41)))

        conteo = Counter(resultados)
        self.assertEqual(conteo[201], 1, f"Debió crearse exactamente 1 cita, resultado: {conteo}")
        self.assertEqual(conteo[409], 39, f"Las otras 39 debieron recibir 409 Conflict, resultado: {conteo}")
        self.assertEqual(conteo[500], 0, f"No debe haber errores 500 bajo concurrencia: {conteo}")

    # ===========================================================
    # RNF-14: TRANSACCIONES ATÓMICAS Y ROLLBACK GARANTIZADO
    # ===========================================================

    def test_rnf14_transaccion_atomica_hace_rollback_y_fija_timezone(self):
        eventos = []

        class SpyCursor:
            def execute(self, sql, params=None):
                eventos.append(("exec", " ".join(sql.split())))
            def close(self):
                eventos.append(("cursor_close",))

        class SpyConn:
            def __init__(self):
                self.autocommit = True
            def cursor(self): return SpyCursor()
            def commit(self): eventos.append(("commit",))
            def rollback(self): eventos.append(("rollback",))
            def close(self): eventos.append(("conn_close",))

        # Caso 1: Éxito -> SET LOCAL TIME ZONE + COMMIT
        eventos.clear()
        with transaccion_atomica(lambda: SpyConn()) as (conn, cur):
            self.assertFalse(conn.autocommit)
            cur.execute("UPDATE Cita SET Estado = 'Cancelada' WHERE IdCita = 1")
        self.assertIn(("exec", "SET LOCAL TIME ZONE 'America/Lima'"), eventos)
        self.assertIn(("commit",), eventos)
        self.assertNotIn(("rollback",), eventos)

        # Caso 2: Error a mitad -> ROLLBACK garantizado, sin COMMIT
        eventos.clear()
        with self.assertRaises(RuntimeError):
            with transaccion_atomica(lambda: SpyConn()) as (conn, cur):
                cur.execute("INSERT INTO Cita VALUES (...)")
                raise RuntimeError("Fallo simulado antes de commit")
        self.assertIn(("rollback",), eventos)
        self.assertNotIn(("commit",), eventos)
        self.assertIn(("conn_close",), eventos)

    def test_rnf14_reintento_automatico_ante_deadlock_pg(self):
        intentos = {"n": 0}

        class FakeDeadlockError(psycopg2.Error):
            pgcode = "40P01"

        def operacion():
            intentos["n"] += 1
            if intentos["n"] < 3:
                raise FakeDeadlockError("deadlock detected")
            return "ok-at-3"

        res = ejecutar_con_reintento_transaccional(operacion, max_reintentos=3, espera_base_seg=0.001)
        self.assertEqual(res, "ok-at-3")
        self.assertEqual(intentos["n"], 3)

    def test_rnf14_rollback_en_agendar_no_envia_correo(self):
        """Si falla el UPDATE posterior al INSERT dentro de /api/agendar-cita, hace rollback y NO envía correo."""
        estado_tx = {"commits": 0, "rollbacks": 0}

        class FailingMidTxCursor:
            def __init__(self):
                self._res = []
            def execute(self, sql, params=None):
                q = " ".join(sql.split()).lower()
                if q.startswith("set local time zone") or q.startswith("select pg_advisory_xact_lock") or q.startswith("alter table ") or q.startswith("create unique index "):
                    self._res = []
                elif "select dnipaciente from paciente" in q:
                    self._res = [("12345678",)]
                elif "select 1 from cita" in q:
                    self._res = []
                elif q.startswith("insert into cita"):
                    self._res = [(501,)]
                elif q.startswith("update cita set codigoreserva"):
                    raise RuntimeError("Fallo simulado a mitad de transacción")
            def fetchone(self):
                return self._res[0] if self._res else None
            def close(self): pass
            def __enter__(self): return self
            def __exit__(self, *a): pass

        class FailingMidTxConn:
            def cursor(self): return FailingMidTxCursor()
            def commit(self): estado_tx["commits"] += 1
            def rollback(self): estado_tx["rollbacks"] += 1
            def close(self): pass
            def __enter__(self): return self
            def __exit__(self, *a): pass

        with self.client.session_transaction() as sess:
            sess["user_id"] = 1
            sess["rol"] = "Paciente"

        mock_email = MagicMock()
        with patch.object(backend_app, "get_connection", side_effect=lambda: FailingMidTxConn()), \
             patch.object(backend_app.integridad_service, "asegurar_indices", return_value=True), \
             patch.object(backend_app.especialistas_service, "obtener_doctor_por_dni", return_value={
                 "dni": "40111222", "nombre": "Dra. María", "especialidad": "Ginecología",
                 "ofreceVirtual": True, "ofrecePresencial": True,
             }), \
             patch.object(backend_app.doctor_repo, "obtener_reglas_fecha_para_reserva", return_value={
                 "bloqueado": False, "motivoBloqueo": None, "usaPersonalizado": False, "ventanas": [],
             }), \
             patch.object(backend_app.notificaciones_service, "enviar_confirmacion_cita_async", mock_email):
            res = self.client.post("/api/agendar-cita", json={
                "dniDoctor": "40111222",
                "modalidad": "Virtual",
                "fechaHora": "2027-04-12T10:00:00",
            })
            self.assertEqual(res.status_code, 500)

        self.assertGreaterEqual(estado_tx["rollbacks"], 1)
        self.assertEqual(estado_tx["commits"], 0)
        mock_email.assert_not_called()

    # ===========================================================
    # RNF-15: CONSISTENCIA DE ZONA HORARIA (America/Lima, UTC-5)
    # ===========================================================

    def test_rnf15_normalizacion_utc_y_desfase_medianoche_peru(self):
        # 15:00 UTC == 10:00 America/Lima (UTC-5)
        dt_utc, err1 = normalizar_datetime_lima("2027-03-10T15:00:00Z")
        dt_off, err2 = normalizar_datetime_lima("2027-03-10T12:00:00-03:00")
        dt_local, err3 = normalizar_datetime_lima("2027-03-10T10:00:00")

        self.assertIsNone(err1)
        self.assertIsNone(err2)
        self.assertIsNone(err3)
        self.assertEqual(dt_utc, datetime.datetime(2027, 3, 10, 10, 0, 0))
        self.assertEqual(dt_off, dt_utc)
        self.assertEqual(dt_local, dt_utc)
        self.assertIsNone(dt_utc.tzinfo)
        self.assertEqual(a_iso_lima(dt_utc), "2027-03-10T10:00:00-05:00")

        # Desfase de día calendario: 2027-03-11 02:30 UTC == 2027-03-10 21:30 en Perú
        dt_medianoche, err4 = normalizar_datetime_lima("2027-03-11T02:30:00Z")
        self.assertIsNone(err4)
        self.assertEqual(dt_medianoche, datetime.datetime(2027, 3, 10, 21, 30, 0))
        self.assertIsInstance(hoy_lima(), datetime.date)

    def test_rnf15_pool_configura_timezone_america_lima(self):
        capturado = {}

        def fake_pool(**kwargs):
            capturado.update(kwargs)
            return MagicMock()

        pool_inst = DatabasePool.__new__(DatabasePool)
        pool_inst._pool = None
        pool_inst._semaphore = None
        pool_inst._pool_timeout = 15.0

        with patch.dict(os.environ, {"DATABASE_URL": "postgresql://user:pass@localhost:5432/testdb"}, clear=False), \
             patch("database.conexion.pool.ThreadedConnectionPool", side_effect=fake_pool):
            pool_inst._init_pool()

        self.assertEqual(capturado.get("options"), "-c timezone=America/Lima")


if __name__ == "__main__":
    unittest.main(verbosity=2)
