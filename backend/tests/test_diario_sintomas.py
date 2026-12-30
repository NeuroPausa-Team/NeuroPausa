import datetime
import os
import sys
import unittest
from unittest.mock import patch

os.environ["RATE_LIMIT_ENABLED"] = "false"

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import app as backend_app
from services.diario_service import (
    calcular_puntaje_sueno,
    calcular_racha_diario,
    fecha_hoy_peru,
    generar_mensaje_asistente_ia,
    seleccionar_microhabitos_contextuales,
)


class FakeDiarioCursor:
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

        if "from suscripcionusuario" in q:
            sub = self.db.get("suscripciones", {}).get(params[0])
            self._result = [sub] if sub else []
            return

        if q.startswith("update suscripcionusuario"):
            self._result = []
            return

        if "select dnipaciente from paciente where idusuario = %s" in q:
            dni = self.db["dni_by_user"].get(params[0])
            self._result = [(dni,)] if dni else []
            return

        if q.startswith("insert into diariosintoma"):
            dni, fecha, cal_sueno, nivel_energia, horas, desp, comentarios = params
            new_id = self.db["next_diario_id"]
            self.db["next_diario_id"] += 1
            self.db["diarios"][new_id] = {
                "id": new_id,
                "dni": dni,
                "fecha": fecha,
                "calidad_sueno": cal_sueno,
                "nivel_energia": nivel_energia,
                "horas": horas,
                "despertares": desp,
                "comentarios": comentarios,
                "detalles": [],
            }
            self._result = [(new_id,)]
            return

        if q.startswith("insert into detallediariosintoma"):
            id_diario, id_cat, intensidad = params
            self.db["diarios"][id_diario]["detalles"].append((id_cat, intensidad))
            self._result = []
            return

        if "select iddiario from diariosintoma where iddiario = %s and dnipaciente = %s" in q:
            id_diario, dni = params
            rec = self.db["diarios"].get(id_diario)
            self._result = [(id_diario,)] if (rec and rec["dni"] == dni) else []
            return

        if q.startswith("update diariosintoma set"):
            cal_sueno, nivel_energia, horas, desp, comentarios, id_diario, dni = params
            rec = self.db["diarios"][id_diario]
            if rec["dni"] == dni:
                rec["calidad_sueno"] = cal_sueno
                rec["nivel_energia"] = nivel_energia
                rec["horas"] = horas
                rec["despertares"] = desp
                rec["comentarios"] = comentarios
            self._result = []
            return

        if q.startswith("delete from detallediariosintoma where iddiario = %s"):
            self.db["diarios"][params[0]]["detalles"] = []
            self._result = []
            return

        if q.startswith("delete from diariosintoma where iddiario = %s and dnipaciente = %s"):
            id_diario, dni = params
            if id_diario in self.db["diarios"] and self.db["diarios"][id_diario]["dni"] == dni:
                del self.db["diarios"][id_diario]
            self._result = []
            return

        if "select distinct fecharegistro::date as fecha from diariosintoma where dnipaciente = %s" in q:
            dni = params[0]
            fechas = sorted({r["fecha"] for r in self.db["diarios"].values() if r["dni"] == dni}, reverse=True)
            self._result = [(f,) for f in fechas]
            return

        if "from diariosintoma d" in q and "json_agg" in q:
            dni = params[0]
            idx = 1
            fecha_filtro = None
            sintoma_id = None
            if "d.fecharegistro::date = %s" in q:
                fecha_filtro = params[idx]
                idx += 1
            if "ddf.idcatsintoma = %s" in q:
                sintoma_id = params[idx]
                idx += 1
            limit = params[idx]

            items = [r for r in self.db["diarios"].values() if r["dni"] == dni]
            if fecha_filtro is not None:
                items = [r for r in items if r["fecha"] == fecha_filtro]
            if sintoma_id is not None:
                items = [r for r in items if any(d[0] == sintoma_id for d in r["detalles"])]

            items.sort(key=lambda r: (r["fecha"], r["id"]), reverse=True)
            items = items[:limit]

            rows = []
            for r in items:
                det_json = [
                    {
                        "idCatSintoma": cid,
                        "nombre": self.db["catalogo"].get(cid, f"Sintoma {cid}"),
                        "intensidad": inten,
                    }
                    for cid, inten in r["detalles"]
                ]
                rows.append((
                    r["id"],
                    r["fecha"],
                    r["nivel_energia"],
                    r["calidad_sueno"],
                    r["horas"],
                    r["despertares"],
                    r["comentarios"],
                    det_json,
                ))
            self._result = rows
            return

        if "select clavehabito from microhabitodiario" in q:
            dni, fecha = params
            claves = [
                clave
                for (d, f, clave), comp in self.db["microhabitos"].items()
                if d == dni and f == fecha and comp
            ]
            self._result = [(c,) for c in claves]
            return

        if q.startswith("insert into microhabitodiario"):
            dni, fecha, clave, completado = params
            self.db["microhabitos"][(dni, fecha, clave)] = completado
            self._result = []
            return

        if "select count(*) from microhabitodiario" in q:
            dni, fecha = params
            total = sum(
                1
                for (d, f, _), comp in self.db["microhabitos"].items()
                if d == dni and f == fecha and comp
            )
            self._result = [(total,)]
            return

        raise AssertionError(f"SQL no simulado en test_modulo3_diario: {sql}")

    def fetchone(self):
        return self._result[0] if self._result else None

    def fetchall(self):
        return list(self._result)


class FakeDiarioConnection:
    def __init__(self, db):
        self.db = db

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        pass

    def cursor(self):
        return FakeDiarioCursor(self.db)

    def commit(self):
        pass

    def rollback(self):
        pass


class Modulo3DiarioTests(unittest.TestCase):
    def setUp(self):
        self.db = {
            "dni_by_user": {10: "12345678"},
            "catalogo": {1: "Sofocos", 2: "Insomnio", 3: "Ansiedad", 4: "Niebla mental"},
            "diarios": {},
            "next_diario_id": 1,
            "microhabitos": {},
            "suscripciones": {
                10: ("mensual", "activa", datetime.datetime.now(datetime.timezone.utc), datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(days=20), "sub_test_123")
            },
        }
        backend_app.app.config["TESTING"] = True
        backend_app._diario_schema_checked = False
        backend_app._SUSCRIPCION_TABLA_LISTA = False
        self.client = backend_app.app.test_client()
        with self.client.session_transaction() as sess:
            sess["user_id"] = 10
            sess["nombre"] = "María"

        self.patch_conn = patch.object(backend_app, "get_connection", side_effect=lambda: FakeDiarioConnection(self.db))
        self.patch_conn.start()

    def tearDown(self):
        self.patch_conn.stop()

    def test_rf17_rf18_rf19_rf20_rf28_registrar_con_intensidades_sueno_y_limite_500(self):
        # Nota > 500 chars -> 400 (RF-19)
        res_largo = self.client.post(
            "/api/registrar-diario",
            json={"energia": "Bien", "comentarios": "a" * 501, "sintomas": []},
        )
        self.assertEqual(res_largo.status_code, 400)

        # Registro completo con múltiples síntomas + intensidad + sueño real (RF-17, 18, 19, 20, 28)
        res_ok = self.client.post(
            "/api/registrar-diario",
            json={
                "energia": "Regular",
                "horasSueno": 5.0,
                "despertaresNocturnos": 3,
                "comentarios": "Tuve mucho calor nocturno y café en la tarde.",
                "sintomas": [
                    {"idCatSintoma": 1, "intensidad": 5},  # Sofocos Intensa
                    {"idCatSintoma": 2, "intensidad": 1},  # Insomnio Leve
                ],
            },
        )
        self.assertEqual(res_ok.status_code, 201)
        data = res_ok.get_json()
        self.assertEqual(data["calidadSueno"], 1)  # 5h (base 3) - 2 (3 despertares) = 1
        self.assertEqual(data["racha"], 1)

        # Verificar que diario-reciente retorna intensidades y sueño real
        res_list = self.client.get("/api/diario-reciente")
        self.assertEqual(res_list.status_code, 200)
        items = res_list.get_json()
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["energia"], "Regular")
        self.assertEqual(items[0]["horasSueno"], 5.0)
        self.assertEqual(items[0]["despertaresNocturnos"], 3)
        self.assertIn("Sofocos (Intensa)", items[0]["sintomas"])
        self.assertIn("Insomnio (Leve)", items[0]["sintomas"])

    def test_rf21_editar_y_eliminar_registro(self):
        res_create = self.client.post(
            "/api/registrar-diario",
            json={
                "energia": "Difícil",
                "horasSueno": 6.0,
                "despertaresNocturnos": 1,
                "comentarios": "Nota inicial",
                "sintomas": [{"idCatSintoma": 3, "intensidad": 3}],
            },
        )
        id_diario = res_create.get_json()["idDiario"]

        # Editar (RF-21)
        res_edit = self.client.put(
            f"/api/diario/{id_diario}",
            json={
                "energia": "Bien",
                "horasSueno": 8.0,
                "despertaresNocturnos": 0,
                "comentarios": "Nota corregida",
                "sintomas": [{"idCatSintoma": 1, "intensidad": 1}],
            },
        )
        self.assertEqual(res_edit.status_code, 200)

        items = self.client.get("/api/diario-reciente").get_json()
        self.assertEqual(items[0]["energia"], "Bien")
        self.assertEqual(items[0]["nota"], "Nota corregida")
        self.assertEqual(items[0]["horasSueno"], 8.0)

        # Eliminar (RF-21)
        res_del = self.client.delete(f"/api/diario/{id_diario}")
        self.assertEqual(res_del.status_code, 200)
        self.assertEqual(res_del.get_json()["racha"], 0)
        self.assertEqual(len(self.client.get("/api/diario-reciente").get_json()), 0)

    def test_rf27_filtros_por_fecha_y_sintoma(self):
        hoy = fecha_hoy_peru()
        ayer = hoy - datetime.timedelta(days=1)
        self.db["diarios"][1] = {
            "id": 1,
            "dni": "12345678",
            "fecha": hoy,
            "calidad_sueno": 4,
            "nivel_energia": 5,
            "horas": 7.5,
            "despertares": 0,
            "comentarios": "Hoy",
            "detalles": [(1, 3)],  # Sofocos
        }
        self.db["diarios"][2] = {
            "id": 2,
            "dni": "12345678",
            "fecha": ayer,
            "calidad_sueno": 2,
            "nivel_energia": 1,
            "horas": 5.0,
            "despertares": 2,
            "comentarios": "Ayer",
            "detalles": [(2, 5)],  # Insomnio
        }

        res_fecha = self.client.get(f"/api/diario-reciente?fecha={ayer.isoformat()}")
        self.assertEqual(res_fecha.status_code, 200)
        self.assertEqual(len(res_fecha.get_json()), 1)
        self.assertEqual(res_fecha.get_json()[0]["nota"], "Ayer")

        res_sintoma = self.client.get("/api/diario-reciente?sintomaId=1")
        self.assertEqual(res_sintoma.status_code, 200)
        self.assertEqual(len(res_sintoma.get_json()), 1)
        self.assertEqual(res_sintoma.get_json()[0]["nota"], "Hoy")

    def test_rf24_rf25_rf26_microhabitos_contextuales_completado_y_asistente_ia(self):
        # Registrar hoy con Sofocos intensos
        self.client.post(
            "/api/registrar-diario",
            json={
                "energia": "Difícil",
                "horasSueno": 5.5,
                "despertaresNocturnos": 2,
                "comentarios": "Sofocos fuertes",
                "sintomas": [{"idCatSintoma": 1, "intensidad": 5}],
            },
        )

        res_ins = self.client.get("/api/diario-insights")
        self.assertEqual(res_ins.status_code, 200)
        ins = res_ins.get_json()
        self.assertEqual(ins["sintomaPredominante"], "Sofocos")
        self.assertEqual(ins["microhabitos"][0]["sintomaAsociado"], "Sofocos")
        self.assertFalse(ins["microhabitos"][0]["completado"])
        # RF-26: mensaje IA interpreta síntoma + incluye aviso de no diagnóstico médico (Plan Premium activo)
        self.assertTrue(ins["esPremium"])
        self.assertTrue(ins["asistenteIA"]["habilitado"])
        self.assertIn("Sofocos", ins["asistenteIA"]["mensaje"])
        self.assertIn("no reemplaza", ins["asistenteIA"]["aviso"].lower())

        # Si se cancela el Plan Premium, el asistente IA debe desactivarse
        self.db["suscripciones"][10] = (
            "free",
            "cancelada",
            datetime.datetime.now(datetime.timezone.utc),
            datetime.datetime.now(datetime.timezone.utc),
            None,
        )
        res_cancelado = self.client.get("/api/diario-insights")
        self.assertEqual(res_cancelado.status_code, 200)
        ins_cancelado = res_cancelado.get_json()
        self.assertFalse(ins_cancelado["esPremium"])
        self.assertFalse(ins_cancelado["asistenteIA"]["habilitado"])
        self.assertNotIn("Sofocos", ins_cancelado["asistenteIA"]["mensaje"])
        self.assertIn("Plan Free", ins_cancelado["asistenteIA"]["mensaje"])

        # Restaurar Premium para continuar con el test
        self.db["suscripciones"][10] = (
            "mensual",
            "activa",
            datetime.datetime.now(datetime.timezone.utc),
            datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(days=20),
            "sub_test_123",
        )

        # RF-25: Marcar micro-hábito completado
        clave = ins["microhabitos"][0]["clave"]
        res_toggle = self.client.post("/api/microhabitos/toggle", json={"clave": clave, "completado": True})
        self.assertEqual(res_toggle.status_code, 200)
        self.assertEqual(res_toggle.get_json()["completadosHoy"], 1)

        ins2 = self.client.get("/api/diario-insights").get_json()
        self.assertTrue(ins2["microhabitos"][0]["completado"])
        self.assertEqual(ins2["completadosHoy"], 1)

    def test_rf30_recalculo_racha_y_reinicio_al_omitir_dia(self):
        hoy = datetime.date(2026, 12, 26)
        ayer = datetime.date(2026, 12, 25)
        anteayer = datetime.date(2026, 12, 24)
        hace_3 = datetime.date(2026, 12, 23)

        # 3 días consecutivos hasta hoy -> racha 3
        self.assertEqual(calcular_racha_diario([hoy, ayer, anteayer], hoy=hoy), (3, True))
        # Si omitió ayer (solo tiene anteayer y hace_3) y hoy aún no registra -> racha 0
        self.assertEqual(calcular_racha_diario([anteayer, hace_3], hoy=hoy), (0, False))
        # Si hoy vuelve a registrar tras omitir ayer -> racha reinicia en 1
        self.assertEqual(calcular_racha_diario([hoy, anteayer, hace_3], hoy=hoy), (1, True))
        # Puntaje de sueño óptimo vs malo (RF-28)
        self.assertEqual(calcular_puntaje_sueno(8.0, 0), 5)
        self.assertEqual(calcular_puntaje_sueno(4.5, 3), 1)

    def test_diario_insights_plan_free_sin_registros_y_resiliencia_microhabito(self):
        # Plan Free sin registros previos -> devuelve 2 micro-hábitos por defecto (200 OK)
        res_empty = self.client.get("/api/diario-insights")
        self.assertEqual(res_empty.status_code, 200)
        data_empty = res_empty.get_json()
        self.assertEqual(len(data_empty["microhabitos"]), 2)
        self.assertIsNone(data_empty["sintomaPredominante"])
        self.assertEqual(data_empty["completadosHoy"], 0)

        # Simular fallo puntual en consulta a MicroHabitoDiario -> no debe devolver 500
        orig_execute = FakeDiarioCursor.execute

        def failing_microhabito(cursor_self, sql, params=None):
            if "from microhabitodiario" in " ".join(sql.split()).lower():
                raise RuntimeError("Fallo simulado de tabla MicroHabitoDiario")
            return orig_execute(cursor_self, sql, params)

        with patch.object(FakeDiarioCursor, "execute", failing_microhabito):
            res_resiliente = self.client.get("/api/diario-insights")
            self.assertEqual(res_resiliente.status_code, 200)
            data_res = res_resiliente.get_json()
            self.assertEqual(len(data_res["microhabitos"]), 2)

    def test_rotacion_diaria_microhabitos_cambia_por_fecha(self):
        dia_1 = datetime.date(2026, 12, 28)
        dia_2 = datetime.date(2026, 12, 29)
        dia_3 = datetime.date(2026, 12, 30)

        h1, sintoma1 = seleccionar_microhabitos_contextuales(["Niebla mental"], [], set(), fecha=dia_1)
        h1_repeat, _ = seleccionar_microhabitos_contextuales(["Niebla mental"], [], set(), fecha=dia_1)
        h2, _ = seleccionar_microhabitos_contextuales(["Niebla mental"], [], set(), fecha=dia_2)
        h3, _ = seleccionar_microhabitos_contextuales(["Niebla mental"], [], set(), fecha=dia_3)

        self.assertEqual(sintoma1, "Niebla mental")
        self.assertEqual(len(h1), 2)
        self.assertEqual(len(h2), 2)
        self.assertEqual(len(h3), 2)
        # Mismo día devuelve exactamente los mismos micro-hábitos
        self.assertEqual([h["clave"] for h in h1], [h["clave"] for h in h1_repeat])
        # Días consecutivos rotan a combinaciones diferentes
        self.assertNotEqual([h["clave"] for h in h1], [h["clave"] for h in h2])
        self.assertNotEqual([h["clave"] for h in h2], [h["clave"] for h in h3])
        self.assertNotEqual([h["clave"] for h in h1], [h["clave"] for h in h3])

        # También rota en micro-hábitos por defecto (sin síntomas registrados)
        d1, _ = seleccionar_microhabitos_contextuales([], [], set(), fecha=dia_1)
        d2, _ = seleccionar_microhabitos_contextuales([], [], set(), fecha=dia_2)
        self.assertNotEqual([h["clave"] for h in d1], [h["clave"] for h in d2])


if __name__ == "__main__":
    unittest.main(verbosity=2)
