import base64
import json
import os
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import patch

os.environ["RATE_LIMIT_ENABLED"] = "false"

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BACKEND_DIR)

import app as backend_app
from services.antibot_service import (
    AntiBotGuard,
    IPReputationGuard,
    is_malicious_probe_path,
    is_scanner_user_agent,
    solve_pow_nonce,
)
from services.security_privacy_service import es_origen_permitido, get_allowed_origins


class _DummyCursor:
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
        if "select idusuario, nombre, passwordhash from usuario where lower(correo) = %s" in q:
            u = self.db.get(params[0])
            self._res = [(u["id"], u["nombre"], u["password_hash"])] if u else []
            return
        if "select idusuario, passwordhash from usuario where lower(correo) = %s" in q:
            u = self.db.get(params[0])
            self._res = [(u["id"], u["password_hash"])] if u else []
            return
        if q.startswith("update usuario set passwordhash = %s where idusuario = %s"):
            nuevo_hash, uid = params
            for u in self.db.values():
                if u["id"] == uid:
                    u["password_hash"] = nuevo_hash
            self._res = []
            return
        self._res = []

    def fetchone(self):
        return self._res[0] if self._res else None


class _DummyConn:
    def __init__(self, db):
        self.db = db

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        pass

    def cursor(self):
        return _DummyCursor(self.db)

    def commit(self):
        pass

    def rollback(self):
        pass


class SeguridadYAntiBotTests(unittest.TestCase):
    def setUp(self):
        backend_app.app.config["TESTING"] = True
        backend_app.app.config["ANTIBOT_ENFORCE_IN_TESTS"] = False
        backend_app.login_attempt_tracker.clear_all()
        backend_app.recovery_token_store.clear_all()
        backend_app.session_revocation_store.clear_all()
        backend_app.ip_reputation_guard.clear_all()
        backend_app.antibot_guard.clear_all()
        self.client = backend_app.app.test_client()
        self.users_db = {
            "victima@neuropausa.pe": {
                "id": 42,
                "nombre": "Ana <script>alert(1)</script>",
                "password_hash": backend_app.hash_password_seguro("Password1"),
            }
        }

    def tearDown(self):
        backend_app.app.config["ANTIBOT_ENFORCE_IN_TESTS"] = False
        backend_app.ip_reputation_guard.clear_all()
        backend_app.session_revocation_store.clear_all()

    def test_recuperacion_no_expone_code_hash_en_token_y_bloquea_fuerza_bruta(self):
        captured = {}

        def fake_send(correo, nombre, codigo, reset_link):
            captured["codigo"] = codigo
            return True

        with patch.object(backend_app, "get_connection", side_effect=lambda: _DummyConn(self.users_db)), \
             patch.object(backend_app, "enviar_correo_recuperacion", side_effect=fake_send):
            res = self.client.post("/api/solicitar-recuperacion", json={"correo": "victima@neuropausa.pe"})
            self.assertEqual(res.status_code, 200)
            token = res.get_json()["recoveryToken"]

            # Decodificar payload sin clave: NO debe contener code_hash ni el código
            first_part = token.split(".")[0]
            padded = first_part + "=" * ((4 - len(first_part) % 4) % 4)
            decoded = json.loads(base64.urlsafe_b64decode(padded.encode("utf-8")).decode("utf-8"))
            self.assertNotIn("code_hash", decoded)
            self.assertNotIn(captured["codigo"], json.dumps(decoded))

            # 5 intentos incorrectos invalidan el token inmediatamente
            for _ in range(5):
                r_bad = self.client.post(
                    "/api/restablecer-contrasena",
                    json={
                        "token": token,
                        "codigo": "000000",
                        "nuevaPassword": "NewPassword2",
                        "confirmPassword": "NewPassword2",
                    },
                )
                self.assertEqual(r_bad.status_code, 400)

            # Incluso con el código correcto después de 5 fallos, ya fue revocado
            r_after = self.client.post(
                "/api/restablecer-contrasena",
                json={
                    "token": token,
                    "codigo": captured["codigo"],
                    "nuevaPassword": "NewPassword2",
                    "confirmPassword": "NewPassword2",
                },
            )
            self.assertEqual(r_after.status_code, 400)

    def test_recuperacion_anti_enumeracion_correo_inexistente(self):
        with patch.object(backend_app, "get_connection", side_effect=lambda: _DummyConn(self.users_db)):
            res = self.client.post("/api/solicitar-recuperacion", json={"correo": "noexiste@test.com"})
            self.assertEqual(res.status_code, 200)
            body = res.get_json()
            self.assertIn("recoveryToken", body)
            self.assertIn("si el correo", body["mensaje"].lower())

    def test_stripe_webhook_rechaza_sin_secreto_o_sin_firma(self):
        fake_payload = {
            "type": "checkout.session.completed",
            "data": {"object": {"metadata": {"user_id": "42", "plan": "anual"}, "id": "cs_fake"}},
        }

        # Sin STRIPE_WEBHOOK_SECRET configurado -> 503
        with patch.dict(os.environ, {"STRIPE_WEBHOOK_SECRET": ""}, clear=False):
            r_no_secret = self.client.post("/api/stripe-webhook", json=fake_payload)
            self.assertEqual(r_no_secret.status_code, 503)

        # Con STRIPE_WEBHOOK_SECRET pero sin header Stripe-Signature -> 400 (nunca aceptar JSON crudo)
        with patch.dict(os.environ, {"STRIPE_WEBHOOK_SECRET": "whsec_test_123"}, clear=False):
            r_no_sig = self.client.post("/api/stripe-webhook", json=fake_payload)
            self.assertEqual(r_no_sig.status_code, 400)

    def test_verificar_pago_bloquea_idor_de_otra_usuaria(self):
        with self.client.session_transaction() as sess:
            sess["user_id"] = 10

        fake_checkout = SimpleNamespace(
            payment_status="paid",
            status="complete",
            subscription="sub_123",
            metadata=SimpleNamespace(to_dict=lambda: {"user_id": "99", "plan": "anual"}),
        )

        fake_stripe = SimpleNamespace(
            api_key="",
            checkout=SimpleNamespace(
                Session=SimpleNamespace(retrieve=lambda _sid: fake_checkout)
            ),
        )

        with patch.dict(os.environ, {"STRIPE_SECRET_KEY": "sk_test_123"}, clear=False), \
             patch.dict(sys.modules, {"stripe": fake_stripe}):
            res = self.client.get("/api/verificar-pago?session_id=cs_test_other_user")
            self.assertEqual(res.status_code, 403)

    def test_confirmar_pago_retorno_rechaza_session_id_desconocido_sin_sesion(self):
        fake_stripe = SimpleNamespace(
            api_key="",
            checkout=SimpleNamespace(
                Session=SimpleNamespace(
                    retrieve=lambda _sid: SimpleNamespace(
                        payment_status="paid",
                        status="complete",
                        subscription="sub_x",
                        metadata=SimpleNamespace(to_dict=lambda: {"user_id": "42", "plan": "anual"}),
                    )
                )
            ),
        )
        with patch.object(backend_app.stripe_payment_repo, "obtener_pago_pendiente_por_session", return_value=None), \
             patch.dict(os.environ, {"STRIPE_SECRET_KEY": "sk_test_123"}, clear=False), \
             patch.dict(sys.modules, {"stripe": fake_stripe}):
            res = self.client.post("/api/confirmar-pago-retorno", json={"sessionId": "cs_forged_999"})
            self.assertEqual(res.status_code, 403)

    def test_revocacion_de_sesion_en_servidor_tras_logout(self):
        with self.client.session_transaction() as sess:
            sess["user_id"] = 42
            sess["rol"] = "Paciente"
            sess["session_jti"] = "jti-activo-123"
            sess["session_iat"] = 1000.0

        # Simular logout que revoca el JTI
        backend_app.session_revocation_store.revoke_session("jti-activo-123")

        # Si un atacante intenta reutilizar la cookie robada con ese JTI -> 401 inmediato
        res = self.client.get("/api/usuario-actual")
        self.assertEqual(res.status_code, 401)

    def test_cabeceras_csp_payload_maximo_y_cors_produccion(self):
        res = self.client.get("/")
        self.assertIn("default-src 'none'", res.headers.get("Content-Security-Policy", ""))
        self.assertEqual(res.headers.get("X-Permitted-Cross-Domain-Policies"), "none")
        self.assertEqual(res.headers.get("Cross-Origin-Opener-Policy"), "same-origin-allow-popups")

        # En producción localhost NO debe ser origen permitido
        self.assertFalse(es_origen_permitido("http://localhost:5500", is_production=True))
        self.assertTrue(es_origen_permitido("https://neuropausa-team.github.io", is_production=True))
        self.assertNotIn("http://localhost:5500", get_allowed_origins(is_production=True))

        # Payload > MAX_CONTENT_LENGTH -> 413
        big_data = "x" * (backend_app.app.config["MAX_CONTENT_LENGTH"] + 1024)
        res_big = self.client.post("/api/login", data=big_data, content_type="application/json")
        self.assertEqual(res_big.status_code, 413)

    def test_escape_html_en_correos_bienvenida_y_recuperacion(self):
        captured_html = []

        def fake_send_html(_to, _name, _subj, html_body):
            captured_html.append(html_body)
            return True, None

        with patch.object(backend_app, "_enviar_correo_html", side_effect=fake_send_html):
            backend_app.enviar_bienvenida_paciente("a@b.com", '<img src=x onerror="alert(1)">')
            backend_app.enviar_correo_recuperacion("a@b.com", "<script>x</script>", "123456", "https://neuropausa-team.github.io/NeuroPausa/frontend/auth/presentation/pages/recuperar.html")

        self.assertEqual(len(captured_html), 2)
        self.assertNotIn("<img src=x", captured_html[0])
        self.assertIn("&lt;img src=x", captured_html[0])
        self.assertNotIn("<script>x</script>", captured_html[1])
        self.assertIn("&lt;script&gt;x&lt;/script&gt;", captured_html[1])

    def test_antibot_honeypot_pow_timing_y_replay(self):
        now = [1000.0]
        guard = AntiBotGuard(
            secret_key_provider=lambda: "clave-secreta-super-larga-32-chars!!",
            ttl_seconds=900,
            default_difficulty=10,
            default_min_delay_ms=800,
            clock=lambda: now[0],
        )

        # 1. Honeypot lleno -> siempre rechazado (403) incluso con enforce=False
        ok, _, code = guard.validate_submission({"_antibot": {"hp": "http://spam.bot"}}, enforce=False)
        self.assertFalse(ok)
        self.assertEqual(code, 403)

        # 2. Sin challenge cuando enforce=True -> 403
        ok, _, code = guard.validate_submission({"correo": "a@b.com"}, enforce=True)
        self.assertFalse(ok)
        self.assertEqual(code, 403)

        # 3. Challenge válido pero envío instantáneo (< 800ms) -> 429
        ch = guard.issue_challenge()
        pow_nonce = solve_pow_nonce(ch["nonce"], ch["difficulty"])
        self.assertIsNotNone(pow_nonce)
        ok, _, code = guard.validate_submission(
            {"_antibot": {"challengeToken": ch["challengeToken"], "powNonce": pow_nonce, "hp": ""}},
            enforce=True,
        )
        self.assertFalse(ok)
        self.assertEqual(code, 429)

        # 4. Tras 1.5s con PoW válido -> permitido (200)
        now[0] += 1.5
        ok, err, code = guard.validate_submission(
            {"_antibot": {"challengeToken": ch["challengeToken"], "powNonce": pow_nonce, "hp": ""}},
            enforce=True,
        )
        self.assertTrue(ok, err)
        self.assertEqual(code, 200)

        # 5. Replay del mismo challenge -> rechazado (403)
        ok, _, code = guard.validate_submission(
            {"_antibot": {"challengeToken": ch["challengeToken"], "powNonce": pow_nonce, "hp": ""}},
            enforce=True,
        )
        self.assertFalse(ok)
        self.assertEqual(code, 403)

    def test_bloqueo_escaneres_rutas_trampa_y_autobaneo_ip(self):
        self.assertTrue(is_scanner_user_agent("sqlmap/1.7.11"))
        self.assertTrue(is_scanner_user_agent("Mozilla/5.0 Nikto/2.1.6"))
        self.assertFalse(is_scanner_user_agent("Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/120.0"))
        self.assertTrue(is_malicious_probe_path("/.env"))
        self.assertTrue(is_malicious_probe_path("/wp-login.php"))
        self.assertFalse(is_malicious_probe_path("/api/login"))

        # Escáner en endpoint real -> 403
        res_scan = self.client.get("/api/especialidades", headers={"User-Agent": "sqlmap/1.8"})
        self.assertEqual(res_scan.status_code, 403)

        # Sondeo de /.env -> 404 + strike
        res_probe = self.client.get("/.env")
        self.assertEqual(res_probe.status_code, 404)

        # Al acumular strikes suficientes, la IP queda baneada temporalmente (403 incluso en peticiones normales)
        res_scan2 = self.client.get("/api/especialidades", headers={"User-Agent": "nuclei/3.0"})
        self.assertEqual(res_scan2.status_code, 403)
        res_banned = self.client.get("/")
        self.assertEqual(res_banned.status_code, 403)

    def test_endpoint_challenge_antibot_y_flujo_http_completo(self):
        backend_app.app.config["ANTIBOT_ENFORCE_IN_TESTS"] = True
        res_ch = self.client.get("/api/security/challenge")
        self.assertEqual(res_ch.status_code, 200)
        ch = res_ch.get_json()
        self.assertIn("challengeToken", ch)
        self.assertIn("nonce", ch)

        # POST /api/login sin _antibot cuando enforce=True -> 403
        r_no_bot = self.client.post("/api/login", json={"correo": "a@b.com", "password": "Password1"})
        self.assertEqual(r_no_bot.status_code, 403)

        # POST /api/login con honeypot lleno -> 403
        r_hp = self.client.post(
            "/api/login",
            json={"correo": "a@b.com", "password": "Password1", "_antibot": {"hp": "bot-filled"}},
        )
        self.assertEqual(r_hp.status_code, 403)


if __name__ == "__main__":
    unittest.main(verbosity=2)
