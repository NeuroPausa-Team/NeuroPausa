import datetime
import os
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import patch

os.environ["RATE_LIMIT_ENABLED"] = "false"

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ROOT_DIR = os.path.dirname(BACKEND_DIR)
sys.path.insert(0, BACKEND_DIR)

import app as backend_app
from services.stripe_payment_service import (
    StripePaymentRepository,
    StripePaymentService,
    checkout_esta_pagado,
    normalizar_plan_stripe,
)


class _FakeStripeCursor:
    def __init__(self, db):
        self.db = db
        self._res = []

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        pass

    def execute(self, sql, params=None):
        q = " ".join(sql.split()).lower()
        params = params or ()

        if q.startswith("create table ") or q.startswith("create index ") or q.startswith("alter table "):
            self._res = []
            return

        if q.startswith("insert into pagopendientestripe"):
            sid, uid, plan, tok_hash = params
            self.db["pendientes"][sid] = {
                "stripeSessionId": sid,
                "idUsuario": int(uid),
                "plan": plan,
                "estado": "pendiente",
                "returnTokenHash": tok_hash,
                "returnTokenUsado": False,
                "creadoEn": datetime.datetime.now(datetime.timezone.utc),
                "confirmadoEn": None,
            }
            self._res = []
            return

        if "select returntokenhash" in q and "from pagopendientestripe" in q:
            rec = self.db["pendientes"].get(params[0])
            if rec:
                self._res = [(rec.get("returnTokenHash"), rec.get("returnTokenUsado", False))]
            else:
                self._res = []
            return

        if q.startswith("update pagopendientestripe set returntokenusado = true"):
            rec = self.db["pendientes"].get(params[0])
            if rec:
                rec["returnTokenUsado"] = True
            self._res = []
            return

        if "from usuario u" in q and "where u.idusuario = %s" in q:
            uid = int(params[0])
            self._res = [(uid, "María", "Perimenopausia", "Paciente", True)]
            return

        if "from pagopendientestripe where stripesessionid = %s" in q:
            rec = self.db["pendientes"].get(params[0])
            if rec:
                self._res = [(
                    rec["stripeSessionId"],
                    rec["idUsuario"],
                    rec["plan"],
                    rec["estado"],
                    rec["creadoEn"],
                    rec["confirmadoEn"],
                )]
            else:
                self._res = []
            return

        if "from pagopendientestripe where idusuario = %s" in q:
            uid, lim = int(params[0]), int(params[1])
            matches = [
                r for r in self.db["pendientes"].values()
                if r["idUsuario"] == uid and r["estado"] == "pendiente"
            ]
            matches.sort(key=lambda r: r["creadoEn"], reverse=True)
            self._res = [
                (r["stripeSessionId"], r["idUsuario"], r["plan"], r["estado"], r["creadoEn"])
                for r in matches[:lim]
            ]
            return

        if q.startswith("update pagopendientestripe set estado = 'confirmado'"):
            rec = self.db["pendientes"].get(params[0])
            if rec:
                rec["estado"] = "confirmado"
                rec["confirmadoEn"] = datetime.datetime.now(datetime.timezone.utc)
            self._res = []
            return

        if q.startswith("update pagopendientestripe set estado = 'expirado'"):
            rec = self.db["pendientes"].get(params[0])
            if rec and rec["estado"] == "pendiente":
                rec["estado"] = "expirado"
            self._res = []
            return

        if q.startswith("insert into suscripcionusuario"):
            uid, plan, inicio, fin, sub_id, sid, _ = params
            self.db["suscripciones"][int(uid)] = {
                "plan": plan,
                "estado": "activa",
                "fechaInicio": inicio,
                "fechaFin": fin,
                "stripeSubscriptionId": sub_id,
                "stripeSessionId": sid,
            }
            self._res = []
            return

        if "from suscripcionusuario where idusuario = %s" in q:
            rec = self.db["suscripciones"].get(int(params[0]))
            if rec:
                self._res = [(
                    rec["plan"],
                    rec["estado"],
                    rec["fechaInicio"],
                    rec["fechaFin"],
                    rec["stripeSubscriptionId"],
                )]
            else:
                self._res = []
            return

        self._res = []

    def fetchone(self):
        return self._res[0] if self._res else None

    def fetchall(self):
        return list(self._res)


class _FakeStripeConn:
    def __init__(self, db):
        self.db = db

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        pass

    def cursor(self):
        return _FakeStripeCursor(self.db)

    def commit(self):
        pass

    def rollback(self):
        pass


def _make_fake_stripe(sessions_by_id):
    return SimpleNamespace(
        api_key="",
        checkout=SimpleNamespace(
            Session=SimpleNamespace(
                retrieve=lambda sid: sessions_by_id[sid],
                create=lambda **kwargs: SimpleNamespace(
                    id="cs_created_test_1",
                    url="https://checkout.stripe.com/c/pay/cs_created_test_1",
                ),
            )
        ),
    )


class StripePaymentServiceUnitTests(unittest.TestCase):
    def setUp(self):
        self.db = {"pendientes": {}, "suscripciones": {}}
        self.repo = StripePaymentRepository(lambda: _FakeStripeConn(self.db))
        self.saved = []

        def fake_save(uid, plan, stripe_subscription_id=None, stripe_session_id=None):
            rec = {
                "plan": plan,
                "estado": "activa",
                "fechaInicio": "2026-12-30T20:00:00+00:00",
                "fechaFin": "2027-01-29T20:00:00+00:00",
                "diasRestantes": 30 if plan == "mensual" else 365,
            }
            self.saved.append((uid, plan, stripe_subscription_id, stripe_session_id))
            self.db["suscripciones"][int(uid)] = {
                "plan": plan,
                "estado": "activa",
                "fechaInicio": datetime.datetime.now(datetime.timezone.utc),
                "fechaFin": datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(days=30),
                "stripeSubscriptionId": stripe_subscription_id,
                "stripeSessionId": stripe_session_id,
            }
            return rec

        self.service = StripePaymentService(
            repository=self.repo,
            guardar_suscripcion_fn=fake_save,
            stripe_secret_provider=lambda: "sk_test_unit",
        )

    def test_helpers_normalizar_plan_y_estado_pagado(self):
        self.assertEqual(normalizar_plan_stripe("ANUAL"), "anual")
        self.assertEqual(normalizar_plan_stripe("invalido"), "mensual")
        self.assertTrue(checkout_esta_pagado({"payment_status": "paid", "status": "open"}))
        self.assertTrue(checkout_esta_pagado({"payment_status": "unpaid", "status": "complete"}))
        self.assertFalse(checkout_esta_pagado({"payment_status": "unpaid", "status": "open"}))

    def test_reconciliar_retorno_sin_cookie_requiere_pendiente_en_bd(self):
        fake_stripe = _make_fake_stripe({
            "cs_desconocido": SimpleNamespace(
                payment_status="paid",
                status="complete",
                subscription="sub_1",
                metadata=SimpleNamespace(to_dict=lambda: {"user_id": "7", "plan": "mensual"}),
            )
        })
        res, err, code = self.service.reconciliar_pago_por_session_id(
            "cs_desconocido",
            expected_user_id=None,
            require_pending_record_if_unauth=True,
            stripe_module=fake_stripe,
        )
        self.assertIsNone(res)
        self.assertEqual(code, 403)
        self.assertIn("no reconocida", err.lower())

    def test_reconciliar_retorno_sin_cookie_activa_plan_si_existe_en_pendientes(self):
        self.repo.registrar_pago_pendiente(7, "cs_valido_7", "anual")
        fake_stripe = _make_fake_stripe({
            "cs_valido_7": SimpleNamespace(
                payment_status="paid",
                status="complete",
                subscription="sub_anual_7",
                metadata=SimpleNamespace(to_dict=lambda: {"user_id": "7", "plan": "anual"}),
            )
        })
        res, err, code = self.service.reconciliar_pago_por_session_id(
            "cs_valido_7",
            expected_user_id=None,
            require_pending_record_if_unauth=True,
            stripe_module=fake_stripe,
        )
        self.assertIsNone(err)
        self.assertEqual(code, 200)
        self.assertTrue(res["pagado"])
        self.assertEqual(res["plan"], "anual")
        self.assertEqual(self.db["pendientes"]["cs_valido_7"]["estado"], "confirmado")
        self.assertEqual(len(self.saved), 1)
        self.assertEqual(self.saved[0][0], 7)

    def test_reconciliar_pagos_pendientes_usuario_activa_automaticamente(self):
        self.repo.registrar_pago_pendiente(15, "cs_pend_15", "mensual")
        fake_stripe = _make_fake_stripe({
            "cs_pend_15": SimpleNamespace(
                payment_status="paid",
                status="complete",
                subscription="sub_15",
                metadata=SimpleNamespace(to_dict=lambda: {"user_id": "15", "plan": "mensual"}),
            )
        })
        res = self.service.reconciliar_pagos_pendientes_usuario(15, stripe_module=fake_stripe)
        self.assertIsNotNone(res)
        self.assertTrue(res["pagado"])
        self.assertEqual(res["plan"], "mensual")
        self.assertEqual(self.db["pendientes"]["cs_pend_15"]["estado"], "confirmado")


class StripeEndpointsIntegrationTests(unittest.TestCase):
    def setUp(self):
        backend_app.app.config["TESTING"] = True
        backend_app.app.config["ANTIBOT_ENFORCE_IN_TESTS"] = False
        backend_app.session_revocation_store.clear_all()
        backend_app.ip_reputation_guard.clear_all()
        backend_app.stripe_payment_repo.reset_schema_flag()
        backend_app._SUSCRIPCION_TABLA_LISTA = False
        self.client = backend_app.app.test_client()
        self.db = {"pendientes": {}, "suscripciones": {}}

    def test_flujo_completo_pago_con_perdida_de_cookie_y_autoreconciliacion(self):
        fake_stripe = _make_fake_stripe({
            "cs_created_test_1": SimpleNamespace(
                payment_status="paid",
                status="complete",
                subscription="sub_live_99",
                metadata=SimpleNamespace(to_dict=lambda: {"user_id": "21", "plan": "anual"}),
            )
        })

        with patch.object(backend_app, "get_connection", side_effect=lambda: _FakeStripeConn(self.db)), \
             patch.dict(os.environ, {"STRIPE_SECRET_KEY": "sk_test_live"}, clear=False), \
             patch.dict(sys.modules, {"stripe": fake_stripe}):

            # 1. Usuaria autenticada crea sesión de pago
            with self.client.session_transaction() as sess:
                sess["user_id"] = 21
                sess["rol"] = "Paciente"

            r_create = self.client.post("/api/crear-sesion-pago", json={"plan": "anual"})
            self.assertEqual(r_create.status_code, 200)
            create_data = r_create.get_json()
            sid = create_data["id"]
            ret_token = create_data["returnToken"]
            self.assertTrue(ret_token)
            self.assertIn(sid, self.db["pendientes"])

            # 2. Simular pérdida total de cookie al regresar desde checkout.stripe.com CON returnToken válido
            anon_client = backend_app.app.test_client()
            r_ret = anon_client.post(
                "/api/confirmar-pago-retorno",
                json={"sessionId": sid, "returnToken": ret_token},
            )
            self.assertEqual(r_ret.status_code, 200)
            body_ret = r_ret.get_json()
            self.assertTrue(body_ret["pagado"])
            self.assertFalse(body_ret["requiereLogin"])
            self.assertTrue(body_ret["sesionRestaurada"])
            self.assertEqual(body_ret["plan"], "anual")
            self.assertEqual(self.db["suscripciones"][21]["plan"], "anual")

            # 3. Sin ir a login, el mismo cliente ya tiene cookie restaurada y ve su plan Premium Anual
            r_estado = anon_client.get("/api/estado-suscripcion")
            self.assertEqual(r_estado.status_code, 200)
            self.assertEqual(r_estado.get_json()["plan"], "anual")

            # 4. Reutilizar el mismo returnToken en otro cliente NO restaura sesión (un solo uso)
            other_client = backend_app.app.test_client()
            r_reuse = other_client.post(
                "/api/confirmar-pago-retorno",
                json={"sessionId": sid, "returnToken": ret_token},
            )
            self.assertEqual(r_reuse.status_code, 200)
            self.assertTrue(r_reuse.get_json()["requiereLogin"])
            self.assertFalse(r_reuse.get_json()["sesionRestaurada"])

    def test_estado_suscripcion_autoreconcilia_si_no_se_llamo_verificar_pago(self):
        self.db["pendientes"]["cs_solo_bd"] = {
            "stripeSessionId": "cs_solo_bd",
            "idUsuario": 33,
            "plan": "mensual",
            "estado": "pendiente",
            "creadoEn": datetime.datetime.now(datetime.timezone.utc),
            "confirmadoEn": None,
        }
        fake_stripe = _make_fake_stripe({
            "cs_solo_bd": SimpleNamespace(
                payment_status="paid",
                status="complete",
                subscription="sub_33",
                metadata=SimpleNamespace(to_dict=lambda: {"user_id": "33", "plan": "mensual"}),
            )
        })

        with patch.object(backend_app, "get_connection", side_effect=lambda: _FakeStripeConn(self.db)), \
             patch.dict(os.environ, {"STRIPE_SECRET_KEY": "sk_test_live"}, clear=False), \
             patch.dict(sys.modules, {"stripe": fake_stripe}):
            with self.client.session_transaction() as sess:
                sess["user_id"] = 33
                sess["rol"] = "Paciente"

            # Aunque el usuario perdió la URL ?pago=exito&session_id=..., /api/estado-suscripcion lo detecta solo
            r_estado = self.client.get("/api/estado-suscripcion")
            self.assertEqual(r_estado.status_code, 200)
            self.assertEqual(r_estado.get_json()["plan"], "mensual")
            self.assertEqual(self.db["pendientes"]["cs_solo_bd"]["estado"], "confirmado")


class StripeFrontendContractTests(unittest.TestCase):
    def _leer(self, rel_path):
        with open(os.path.join(ROOT_DIR, rel_path), encoding="utf-8") as f:
            return f.read()

    def test_session_js_preserva_session_id_de_stripe_al_redirigir_a_login(self):
        src = self._leer("frontend/dashboard/application/scripts/session.js")
        self.assertIn("guardarPagoPendiente", src)
        self.assertIn("obtenerPagoPendiente", src)
        self.assertIn("limpiarPagoPendiente", src)
        self.assertIn("pago=exito&session_id=", src)

    def test_login_html_confirma_y_reenvia_session_id_al_dashboard(self):
        src = self._leer("frontend/auth/presentation/pages/login.html")
        self.assertIn("/api/confirmar-pago-retorno", src)
        self.assertIn("dashboard.html?pago=exito&session_id=", src)
        self.assertIn("mensaje-pago-pendiente", src)

    def test_dashboard_html_preconfirma_retorno_y_consulta_estado_sin_cache(self):
        src = self._leer("frontend/dashboard/presentation/pages/dashboard.html")
        self.assertIn("preconfirmarRetornoStripeSiExiste", src)
        self.assertIn("/api/confirmar-pago-retorno", src)
        self.assertIn("guardarPagoPendiente", src)
        self.assertIn("cache: 'no-store'", src)


if __name__ == "__main__":
    unittest.main(verbosity=2)
