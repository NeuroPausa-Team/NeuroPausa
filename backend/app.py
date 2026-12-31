from flask import Flask, request, jsonify, session, Response, g
from flask_cors import CORS
from werkzeug.security import generate_password_hash, check_password_hash
from werkzeug.middleware.proxy_fix import ProxyFix
from itsdangerous import URLSafeTimedSerializer, BadSignature, SignatureExpired
import traceback
import html as html_lib
import os
import sys
import json
import time
import datetime
import secrets
import hashlib
import smtplib
import atexit
import threading
from functools import wraps
from concurrent.futures import ThreadPoolExecutor
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
import psycopg2


import sib_api_v3_sdk
from sib_api_v3_sdk.rest import ApiException

sys.path.append(os.path.dirname(__file__))
from database.conexion import get_connection, PoolTimeoutError
from services.salud_service import SaludRepository, SaludService, EvaluadorSaludEstandar, TTLCache
from services.especialistas_service import EspecialistasRepository, EspecialistasService
from services.notificaciones_service import NotificacionesService
from services.auditoria_service import AuditoriaService
from services.admin_service import AdminService
from services.doctor_service import (
    DoctorRepository,
    normalizar_rol,
    validar_bloqueo_doctor,
    validar_enlace_videollamada,
    validar_horarios_disponibilidad,
    validar_seguimiento_cita,
)
from services.integridad_service import (
    IntegridadDatosService,
    adquirir_bloqueo_horario_xact,
    clasificar_error_integridad,
    ejecutar_con_reintento_transaccional,
    hoy_lima,
    transaccion_atomica,
)
from services.auth_security_service import (
    LoginAttemptTracker,
    RecoveryTokenStore,
    SessionRevocationStore,
    normalizar_correo,
    normalizar_etapa,
    validar_correo,
    validar_dni,
    validar_password,
)
from services.antibot_service import (
    AntiBotGuard,
    IPReputationGuard,
    is_malicious_probe_path,
    is_scanner_user_agent,
)
from services.stripe_payment_service import (
    StripePaymentRepository,
    StripePaymentService,
)
from services.diario_service import (
    MAPA_NUM_A_ENERGIA,
    calcular_racha_diario,
    etiqueta_intensidad,
    fecha_hoy_peru,
    generar_mensaje_asistente_ia,
    seleccionar_microhabitos_contextuales,
    validar_entrada_diario,
)
from services.citas_rules_service import (
    ahora_peru,
    generar_bloques_dia,
    generar_codigo_reserva,
    generar_contenido_ics,
    generar_enlace_videollamada,
    hora_en_ventanas_doctor,
    normalizar_fecha_hora_peru,
    puede_reprogramar_cita,
    validar_horario_cita,
)
from services.perfil_service import (
    FAQ_SOPORTE,
    PREFERENCIAS_IA_DEFAULT,
    formatear_mes_anio_es,
    formatear_nombre_plan,
    generar_pdf_portabilidad,
    normalizar_preferencias_ia,
    validar_consulta_soporte,
    validar_fecha_nacimiento,
    validar_telefono,
)
from services.security_privacy_service import (
    ALLOWED_ORIGINS,
    InMemoryRateLimiter,
    construir_dashboard_url,
    es_origen_permitido,
    es_ruta_datos_sensibles,
    get_allowed_origins,
    hash_password_seguro,
    obtener_origen_permitido,
    validar_reset_base_url,
)

salud_service = SaludService(
    repository=SaludRepository(get_connection),
    strategy=EvaluadorSaludEstandar(),
    cache=TTLCache(ttl_seconds=60),
)

especialistas_service = EspecialistasService(
    repository=EspecialistasRepository(get_connection),
    cache_catalogo=TTLCache(ttl_seconds=300),
    cache_citas=TTLCache(ttl_seconds=60),
)

doctor_repo = DoctorRepository(lambda: get_connection())
integridad_service = IntegridadDatosService(lambda: get_connection())

from dotenv import load_dotenv

load_dotenv(os.path.join(os.path.dirname(__file__), ".env"))

app = Flask(__name__)
IS_PRODUCTION = bool(os.getenv("RENDER") or os.getenv("RENDER_EXTERNAL_URL"))

_DEFAULT_DEV_SECRET = "cambia_esto_por_una_clave_larga_y_random"
_env_secret_key = (os.getenv("SECRET_KEY") or "").strip()
if IS_PRODUCTION and (not _env_secret_key or _env_secret_key == _DEFAULT_DEV_SECRET or len(_env_secret_key) < 32):
    _seed = (os.getenv("DATABASE_URL") or "") + "|" + (os.getenv("STRIPE_SECRET_KEY") or "") + "|" + (os.getenv("RENDER_SERVICE_ID") or "neuropausa")
    app.secret_key = hashlib.sha256(_seed.encode("utf-8")).hexdigest()
    print(
        "WARN (RNF-10): SECRET_KEY no configurada o menor a 32 caracteres en Render. "
        "Usando clave derivada temporalmente; configura SECRET_KEY (>= 32 caracteres) en Render Environment."
    )
else:
    app.secret_key = _env_secret_key or _DEFAULT_DEV_SECRET

if IS_PRODUCTION:
    # Respeta X-Forwarded-For / X-Forwarded-Proto del reverse proxy (Render)
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)

app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "None" if IS_PRODUCTION else "Lax"
app.config["SESSION_COOKIE_SECURE"] = IS_PRODUCTION
app.config["SESSION_COOKIE_PARTITIONED"] = IS_PRODUCTION
app.config["MAX_CONTENT_LENGTH"] = max(65536, int(os.getenv("MAX_CONTENT_LENGTH_BYTES", str(1 * 1024 * 1024))))
app.config["PERMANENT_SESSION_LIFETIME"] = datetime.timedelta(
    hours=max(1, int(os.getenv("SESSION_LIFETIME_HOURS", "12")))
)
app.config["SESSION_REFRESH_EACH_REQUEST"] = True

RECOVERY_CODE_TTL_SECONDS = 900  # 15 minutos (RF-05)
LOGIN_MAX_FAILED_ATTEMPTS = 5  # 5 intentos consecutivos (RF-09)
LOGIN_LOCKOUT_SECONDS = max(60, int(os.getenv("LOGIN_LOCKOUT_SECONDS", "900")))

login_attempt_tracker = LoginAttemptTracker(
    max_attempts=LOGIN_MAX_FAILED_ATTEMPTS,
    lockout_seconds=LOGIN_LOCKOUT_SECONDS,
)
recovery_token_store = RecoveryTokenStore(ttl_seconds=RECOVERY_CODE_TTL_SECONDS, max_verify_attempts=5)
session_revocation_store = SessionRevocationStore(
    ttl_seconds=int(app.config["PERMANENT_SESSION_LIFETIME"].total_seconds())
)
ip_reputation_guard = IPReputationGuard(
    max_strikes=int(os.getenv("IP_BAN_MAX_STRIKES", "6")),
    strike_window_seconds=int(os.getenv("IP_BAN_WINDOW_SECONDS", "600")),
    ban_seconds=int(os.getenv("IP_BAN_DURATION_SECONDS", "900")),
)
antibot_guard = AntiBotGuard(
    secret_key_provider=lambda: str(app.secret_key or ""),
    ttl_seconds=900,
    default_difficulty=int(os.getenv("ANTIBOT_POW_DIFFICULTY", "12")),
    default_min_delay_ms=int(os.getenv("ANTIBOT_MIN_DELAY_MS", "800")),
)


def _antibot_enforce_enabled() -> bool:
    if app.config.get("TESTING"):
        return bool(app.config.get("ANTIBOT_ENFORCE_IN_TESTS", False))
    return os.getenv("ANTIBOT_ENFORCE", "true").strip().lower() != "false"


def _validar_antibot(datos, min_delay_ms_override=None):
    ok, err_msg, code = antibot_guard.validate_submission(
        datos,
        enforce=_antibot_enforce_enabled(),
        min_delay_ms_override=min_delay_ms_override,
        remote_ip=_ip_cliente(),
    )
    if not ok:
        ip_reputation_guard.record_strike(_ip_cliente(), weight=2 if code == 403 else 1)
        return jsonify({"error": err_msg}), code
    return None


@app.errorhandler(413)
def _payload_demasiado_grande(_err):
    return jsonify({"error": "La solicitud excede el tamaño máximo permitido."}), 413

# ===========================================================
# RATE LIMITING (Protección contra ráfagas y saturación de CPU)
# ===========================================================
try:
    from flask_limiter import Limiter
    from flask_limiter.util import get_remote_address

    limiter = Limiter(
        key_func=get_remote_address,
        app=app,
        storage_uri=os.getenv("RATE_LIMIT_STORAGE_URI", "memory://"),
        default_limits=[os.getenv("RATE_LIMIT_DEFAULT", "200 per minute")],
        enabled=os.getenv("RATE_LIMIT_ENABLED", "true").lower() != "false",
    )
except ImportError:
    limiter = InMemoryRateLimiter(
        enabled=os.getenv("RATE_LIMIT_ENABLED", "true").lower() != "false"
    )
    print("INFO: Flask-Limiter no está instalado; usando InMemoryRateLimiter de respaldo (RNF-11).")

# ===========================================================
# RNF-01: Instrumentación de latencia por petición (< 1.5s)
# ===========================================================

SLOW_REQUEST_THRESHOLD_MS = float(os.getenv("SLOW_REQUEST_THRESHOLD_MS", "1500"))


@app.before_request
def _registrar_inicio_peticion():
    g._request_started_at = time.perf_counter()

    # Límite estricto de tamaño de payload antes de llegar a las rutas
    max_len = app.config.get("MAX_CONTENT_LENGTH")
    if max_len and request.content_length and request.content_length > max_len:
        return jsonify({"error": "La solicitud excede el tamaño máximo permitido."}), 413

    # Protección anti-bots / escáneres y bloqueo temporal por reputación de IP
    if request.path not in ("/health", "/ping"):
        client_ip = _ip_cliente()
        banned, retry_after = ip_reputation_guard.check_banned(client_ip)
        if banned:
            return jsonify({
                "error": "Acceso bloqueado temporalmente por actividad automatizada sospechosa.",
                "retryAfterSeconds": retry_after,
            }), 403

        ua = request.headers.get("User-Agent", "")
        if is_scanner_user_agent(ua):
            ip_reputation_guard.record_strike(client_ip, weight=3)
            return jsonify({"error": "Solicitud bloqueada por política de seguridad."}), 403

        qs = request.query_string.decode("utf-8", errors="ignore") if request.query_string else ""
        if is_malicious_probe_path(request.path, qs):
            ip_reputation_guard.record_strike(client_ip, weight=2)
            return jsonify({"error": "Recurso no encontrado."}), 404

    # Revocación de sesiones en servidor (logout / cambio de contraseña / cambio de rol)
    if "user_id" in session:
        if session_revocation_store.is_revoked(
            session.get("user_id"),
            session.get("session_jti"),
            session.get("session_iat"),
        ):
            session.clear()
            if request.path.startswith("/api/") and request.path not in ("/api/login", "/api/registrar", "/api/logout"):
                return jsonify({"error": "Tu sesión ha expirado o fue cerrada. Inicia sesión nuevamente."}), 401

    # RNF-06: Exigir HTTPS en producción (detrás del reverse proxy de Render)
    if IS_PRODUCTION and request.path not in ("/health", "/ping"):
        proto = (request.headers.get("X-Forwarded-Proto") or request.scheme or "").split(",")[0].strip().lower()
        if proto and proto != "https":
            return jsonify({"error": "Todas las comunicaciones deben realizarse por HTTPS."}), 403

    # RNF-08: Rechazar peticiones mutadoras con Origin no autorizado (y exigir Origin/Referer en producción)
    if (
        request.method in ("POST", "PUT", "DELETE", "PATCH")
        and request.path.startswith("/api/")
        and request.path != "/api/stripe-webhook"
    ):
        origin_hdr = (request.headers.get("Origin") or "").strip()
        if origin_hdr:
            if not es_origen_permitido(origin_hdr, is_production=IS_PRODUCTION):
                return jsonify({"error": "Origen no autorizado por política CORS."}), 403
        elif IS_PRODUCTION:
            referer_hdr = (request.headers.get("Referer") or "").strip()
            ref_origin = ""
            if referer_hdr:
                from urllib.parse import urlparse as _urlparse
                _p = _urlparse(referer_hdr)
                if _p.scheme and _p.netloc:
                    ref_origin = f"{_p.scheme}://{_p.netloc}"
            if not es_origen_permitido(ref_origin, is_production=True):
                return jsonify({"error": "Origen requerido y autorizado por política de seguridad."}), 403


@app.after_request
def _agregar_header_latencia(response):
    started = getattr(g, "_request_started_at", None)
    if started is not None:
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        response.headers["X-Response-Time-Ms"] = f"{elapsed_ms:.1f}"
        if elapsed_ms > SLOW_REQUEST_THRESHOLD_MS and request.path.startswith("/api/"):
            print(f"WARN LATENCIA RNF-01: {request.method} {request.path} tardó {elapsed_ms:.1f} ms")

    # RNF-06: Cabeceras de seguridad de transporte y navegador
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    response.headers.setdefault("Permissions-Policy", "geolocation=(), microphone=(), camera=()")
    response.headers.setdefault("X-Permitted-Cross-Domain-Policies", "none")
    response.headers.setdefault("Cross-Origin-Opener-Policy", "same-origin-allow-popups")
    response.headers.setdefault(
        "Content-Security-Policy",
        "default-src 'none'; frame-ancestors 'none'; base-uri 'none'",
    )
    if IS_PRODUCTION or request.is_secure:
        response.headers.setdefault(
            "Strict-Transport-Security",
            "max-age=31536000; includeSubDomains; preload",
        )

    # RNF-12: Nunca cachear respuestas con datos sensibles de salud en navegador o proxies
    if es_ruta_datos_sensibles(request.path):
        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
        response.headers["Pragma"] = "no-cache"

    return response

CORS(
    app,
    supports_credentials=True,
    origins=list(get_allowed_origins(IS_PRODUCTION)),
)


@app.route("/api/security/challenge", methods=["GET"])
@limiter.limit("60 per minute")
def obtener_challenge_antibot():
    """Emite un challenge firmado + PoW ligero para formularios públicos y de autenticación."""
    challenge = antibot_guard.issue_challenge()
    resp = jsonify(challenge)
    resp.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    return resp, 200


# Pool acotado de hilos para envío asíncrono de correos (evita bloquear workers HTTP)
_email_executor = ThreadPoolExecutor(
    max_workers=max(1, int(os.getenv("EMAIL_WORKERS", "4"))),
    thread_name_prefix="email-worker",
)
atexit.register(_email_executor.shutdown, wait=False)


def _enviar_bienvenida_safe(correo_paciente, nombre_paciente):
    try:
        enviar_bienvenida_paciente(correo_paciente, nombre_paciente)
    except Exception:
        print(f"ERROR en envío asíncrono de bienvenida a {correo_paciente}:")
        print(traceback.format_exc())


def enviar_bienvenida_async(correo_paciente, nombre_paciente):
    _email_executor.submit(_enviar_bienvenida_safe, correo_paciente, nombre_paciente)


# ===========================================================
# ENVÍO DE CORREO CON BREVO (+ FALLBACK SMTP OPCIONAL)
# ===========================================================

def _enviar_via_smtp(correo_destino, asunto, html_content):
    smtp_user = (os.getenv("SMTP_USER") or "").strip()
    smtp_password = (os.getenv("SMTP_PASSWORD") or "").strip()
    if not smtp_user or not smtp_password:
        return False, "SMTP no configurado"

    smtp_host = (os.getenv("SMTP_HOST") or "smtp.gmail.com").strip()
    smtp_port = int(os.getenv("SMTP_PORT", "465"))
    sender_email = (os.getenv("BREVO_SENDER_EMAIL") or smtp_user).strip()

    try:
        msg = MIMEMultipart("alternative")
        msg["Subject"] = asunto
        msg["From"] = f"NeuroPausa <{sender_email}>"
        msg["To"] = correo_destino
        msg.attach(MIMEText(html_content, "html", "utf-8"))

        if smtp_port == 465:
            with smtplib.SMTP_SSL(smtp_host, smtp_port, timeout=15) as server:
                server.login(smtp_user, smtp_password)
                server.sendmail(sender_email, [correo_destino], msg.as_string())
        else:
            with smtplib.SMTP(smtp_host, smtp_port, timeout=15) as server:
                server.starttls()
                server.login(smtp_user, smtp_password)
                server.sendmail(sender_email, [correo_destino], msg.as_string())

        print(f"¡Correo enviado correctamente vía SMTP a {correo_destino}!")
        return True, None
    except Exception as ex:
        print(f"Error al enviar correo vía SMTP: {ex}")
        return False, str(ex)


def _enviar_correo_html(correo_destino, nombre_destino, asunto, html_content):
    api_key = (os.getenv("BREVO_API_KEY") or "").strip()
    sender_email = (os.getenv("BREVO_SENDER_EMAIL") or "neuropausa2@gmail.com").strip()
    brevo_error = None

    if api_key:
        try:
            configuration = sib_api_v3_sdk.Configuration()
            configuration.host = "https://api.brevo.com/v3"
            configuration.api_key["api-key"] = api_key

            api_instance = sib_api_v3_sdk.TransactionalEmailsApi(
                sib_api_v3_sdk.ApiClient(configuration)
            )

            correo = sib_api_v3_sdk.SendSmtpEmail(
                sender={"name": "NeuroPausa", "email": sender_email},
                to=[{"email": correo_destino, "name": nombre_destino}],
                subject=asunto,
                html_content=html_content
            )

            api_instance.send_transac_email(correo)
            print(f"¡Correo '{asunto}' enviado correctamente a través de Brevo a {correo_destino}!")
            auditoria_service.registrar_envio_correo(correo_destino, asunto, True, proveedor="brevo")
            return True, None
        except ApiException as e:
            body = getattr(e, "body", "") or ""
            print(f"Error de API Brevo ({getattr(e, 'status', 'N/A')}): {e}")
            if body:
                print(f"Cuerpo del error de Brevo: {body}")
            if "unrecognised IP" in str(body) or "authorised_ips" in str(body):
                brevo_error = "Brevo bloqueó la IP del servidor (Authorised IPs). Desactiva la restricción de IP en https://app.brevo.com/security/authorised_ips"
            else:
                brevo_error = str(body or e)
        except Exception as ex:
            print(f"Error general en envío de correo con Brevo: {ex}")
            brevo_error = str(ex)
    else:
        print("ERROR: La variable BREVO_API_KEY no está configurada en el entorno.")
        brevo_error = "BREVO_API_KEY no configurada"

    # Fallback automático a SMTP si está configurado
    smtp_ok, smtp_err = _enviar_via_smtp(correo_destino, asunto, html_content)
    if smtp_ok:
        auditoria_service.registrar_envio_correo(correo_destino, asunto, True, proveedor="smtp")
        return True, None

    error_final = brevo_error or smtp_err
    auditoria_service.registrar_envio_correo(
        correo_destino, asunto, False, proveedor="brevo", error_detalle=error_final
    )
    return False, error_final


# Servicio transversal de auditoría, logs Brevo y privacidad (RF-83..RF-85)
auditoria_service = AuditoriaService(connection_factory=get_connection)
admin_service = AdminService(connection_factory=get_connection)


# Servicio de notificaciones y recordatorios automáticos por correo (RF-59..RF-64)
notificaciones_service = NotificacionesService(
    connection_factory=get_connection,
    enviar_correo_fn=_enviar_correo_html,
    executor=_email_executor,
)
if os.getenv("DISABLE_REMINDER_SCHEDULER", "false").lower() != "true":
    notificaciones_service.iniciar_scheduler_recordatorios(
        intervalo_segundos=int(os.getenv("REMINDER_INTERVAL_SECONDS", "300"))
    )


def enviar_bienvenida_paciente(correo_paciente, nombre_paciente):
    nombre_safe = html_lib.escape(str(nombre_paciente or "Usuaria"))
    html = f"""
        <html>
        <body style="margin:0;padding:0;background:#F5F0E8;font-family:Arial, sans-serif;">
        <table width="100%" cellpadding="0" cellspacing="0" style="background:#F5F0E8;padding:20px 0;">
        <tr><td align="center">
        <table width="600" style="background:white;border-radius:10px;overflow:hidden;box-shadow: 0 4px 10px rgba(0,0,0,0.05);">

        <tr><td style="background:#6B9E7E;padding:30px;text-align:center;">
        <img src="https://neuropausa-team.github.io/NeuroPausa/frontend/shared/assets/images/ImagenNeuroPausaLogo.png" width="120" style="display:block;margin:0 auto 15px auto;max-width:120px;height:auto;" alt="NeuroPausa Logo">
        <h1 style="color:white;margin:0;font-size:28px;">NeuroPausa</h1>
        <p style="color:#E8F5E9;margin:5px 0 0 0;font-size:14px;">Tu camino hacia el bienestar</p>
        </td></tr>

        <tr><td style="padding:40px 30px;">
        <h2 style="color:#2C3E50;margin-top:0;">¡Hola, {nombre_safe}!</h2>
        <p style="color:#555;font-size:16px;line-height:1.5;">
            Nos alegra mucho darte la bienvenida a <b>NeuroPausa</b>. Tu cuenta ha sido creada exitosamente y ya puedes acceder a todas nuestras herramientas diseñadas para ayudarte a encontrar el equilibrio y la tranquilidad en tu día a día.
        </p>

        <div style="background:#F8F9FA;border-left:4px solid #6B9E7E;padding:15px;margin:20px 0;border-radius:4px;">
            <p style="margin:0;color:#333;font-size:14px;">
                <b>Consejo rápido:</b> Recuerda tomar descansos activos durante tu jornada para cuidar tu salud mental y física.
            </p>
        </div>

        <p style="color:#555;font-size:16px;line-height:1.5;margin-bottom:30px;">
            Haz clic en el siguiente botón para iniciar sesión en tu cuenta:
        </p>

        <div style="text-align:center;">
            <a href="https://neuropausa-team.github.io/NeuroPausa/frontend/auth/presentation/pages/login.html" style="background:#6B9E7E;color:white;padding:14px 28px;text-decoration:none;border-radius:6px;font-weight:bold;font-size:16px;display:inline-block;">Acceder a mi cuenta</a>
        </div>
        </td></tr>

        <tr><td style="background:#F1F4F2;padding:20px;text-align:center;color:#888;font-size:12px;">
            <p style="margin:0;">© 2026 NeuroPausa. Todos los derechos reservados.</p>
            <p style="margin:5px 0 0 0;">Lima, Perú</p>
        </td></tr>

        </table></td></tr></table>
        </body></html>
        """
    ok, _ = _enviar_correo_html(correo_paciente, nombre_paciente, "¡Bienvenida a NeuroPausa!", html)
    return ok


def get_recovery_serializer():
    return URLSafeTimedSerializer(app.secret_key)


def _password_signature(password_hash):
    return hashlib.sha256((password_hash or "").encode("utf-8")).hexdigest()[:24]


def enviar_correo_recuperacion(correo_paciente, nombre_paciente, codigo, reset_link):
    nombre_safe = html_lib.escape(str(nombre_paciente or "Usuaria"))
    codigo_safe = html_lib.escape(str(codigo or ""))
    reset_link_safe = html_lib.escape(str(reset_link or ""), quote=True)
    html = f"""
        <html>
        <body style="margin:0;padding:0;background:#F5F0E8;font-family:Arial, sans-serif;">
        <table width="100%" cellpadding="0" cellspacing="0" style="background:#F5F0E8;padding:20px 0;">
        <tr><td align="center">
        <table width="600" style="background:white;border-radius:10px;overflow:hidden;box-shadow: 0 4px 10px rgba(0,0,0,0.05);">

        <tr><td style="background:#6B9E7E;padding:28px;text-align:center;">
        <img src="https://neuropausa-team.github.io/NeuroPausa/frontend/shared/assets/images/ImagenNeuroPausaLogo.png" width="100" style="display:block;margin:0 auto 12px auto;max-width:100px;height:auto;" alt="NeuroPausa Logo">
        <h1 style="color:white;margin:0;font-size:26px;">NeuroPausa</h1>
        <p style="color:#E8F5E9;margin:5px 0 0 0;font-size:14px;">Recuperación de contraseña</p>
        </td></tr>

        <tr><td style="padding:36px 30px;">
        <h2 style="color:#2C3E50;margin-top:0;">Hola, {nombre_safe}</h2>
        <p style="color:#555;font-size:15px;line-height:1.6;">
            Recibimos una solicitud para restablecer la contraseña de tu cuenta en <b>NeuroPausa</b>.
            Usa el siguiente código de verificación (válido por 15 minutos):
        </p>

        <div style="background:#F3F8F5;border:2px dashed #6B9E7E;padding:18px;margin:22px 0;border-radius:10px;text-align:center;">
            <span style="font-size:32px;letter-spacing:8px;font-weight:bold;color:#08551F;">{codigo_safe}</span>
        </div>

        <p style="color:#555;font-size:15px;line-height:1.6;margin-bottom:24px;">
            También puedes hacer clic directamente en el siguiente botón para cambiar tu contraseña:
        </p>

        <div style="text-align:center;margin-bottom:24px;">
            <a href="{reset_link_safe}" style="background:#08551F;color:white;padding:14px 28px;text-decoration:none;border-radius:8px;font-weight:bold;font-size:15px;display:inline-block;">Restablecer contraseña</a>
        </div>

        <p style="color:#888;font-size:13px;line-height:1.5;">
            Si no solicitaste este cambio, puedes ignorar este correo de forma segura. Tu contraseña actual seguirá sin cambios.
        </p>
        </td></tr>

        <tr><td style="background:#F1F4F2;padding:18px;text-align:center;color:#888;font-size:12px;">
            <p style="margin:0;">© 2026 NeuroPausa. Todos los derechos reservados.</p>
            <p style="margin:5px 0 0 0;">Lima, Perú</p>
        </td></tr>

        </table></td></tr></table>
        </body></html>
        """
    ok, _ = _enviar_correo_html(
        correo_paciente,
        nombre_paciente,
        "Código para recuperar tu contraseña - NeuroPausa",
        html,
    )
    return ok


# ===========================================================
# REGISTRO (RF-01, RF-02)
# ===========================================================

@app.route("/api/registrar", methods=["POST"])
@limiter.limit("10 per minute")
def registrar_paciente():
    try:
        datos = request.get_json()
        if not datos:
            return jsonify({"error": "No se recibieron datos JSON"}), 400

        err_bot = _validar_antibot(datos)
        if err_bot:
            return err_bot

        nombre = (datos.get("nombre") or "").strip()
        apellidos = (datos.get("apellidos") or "").strip()
        nombre_completo = (datos.get("nombreCompleto") or "").strip()
        if not nombre and nombre_completo:
            partes = nombre_completo.split(None, 1)
            nombre = partes[0]
            apellidos = partes[1] if len(partes) > 1 else ""

        correo_norm = normalizar_correo(datos.get("correo"))
        password = datos.get("password") or ""
        confirm_password = datos.get("confirmPassword") or ""
        dni_raw = datos.get("dni")
        etapa_raw = datos.get("etapa")

        if not nombre or not correo_norm or not password or not confirm_password or not dni_raw or not etapa_raw:
            return jsonify({"error": "Completa todos los campos obligatorios (nombre, correo, DNI, etapa y contraseña)"}), 400

        if not validar_correo(correo_norm):
            return jsonify({"error": "Ingresa un correo electrónico válido"}), 400

        dni_ok, dni_o_error = validar_dni(dni_raw)
        if not dni_ok:
            return jsonify({"error": dni_o_error}), 400
        dni_limpio = dni_o_error

        etapa_canonica = normalizar_etapa(etapa_raw)
        if not etapa_canonica:
            return jsonify({"error": "Selecciona una etapa actual válida"}), 400

        if password != confirm_password:
            return jsonify({"error": "Las contraseñas no coinciden"}), 400

        pwd_ok, pwd_error = validar_password(password)
        if not pwd_ok:
            return jsonify({"error": pwd_error}), 400

        integridad_service.asegurar_indices()

        def _tx_registrar():
            with transaccion_atomica(get_connection) as (conn, cursor):
                # RF-02 + RNF-13: Validar unicidad de correo sin distinguir mayúsculas/minúsculas
                cursor.execute("SELECT IdUsuario FROM Usuario WHERE LOWER(Correo) = %s", (correo_norm,))
                if cursor.fetchone():
                    return jsonify({"error": "Este correo ya está registrado"}), 409

                # Validar unicidad de DNI
                cursor.execute("SELECT DNIPaciente FROM Paciente WHERE DNIPaciente = %s", (dni_limpio,))
                if cursor.fetchone():
                    return jsonify({"error": "Este DNI ya está registrado"}), 409

                cursor.execute("SELECT IdRol FROM Rol WHERE NombreRol = %s", ("Paciente",))
                rol_row = cursor.fetchone()
                if not rol_row:
                    return jsonify({"error": "Rol 'Paciente' no configurado en la base de datos"}), 500
                id_rol = rol_row[0]

                password_hash = hash_password_seguro(password)
                cursor.execute(
                    """INSERT INTO Usuario (IdRol, Correo, PasswordHash, Nombre, Apellidos, Etapa)
                       VALUES (%s, %s, %s, %s, %s, %s)
                       RETURNING IdUsuario""",
                    (id_rol, correo_norm, password_hash, nombre, apellidos, etapa_canonica)
                )
                id_usuario = cursor.fetchone()[0]

                # Registrar DNI de la paciente de forma atómica (maneja Edad nullable o NOT NULL)
                cursor.execute("SAVEPOINT sp_insert_paciente")
                try:
                    cursor.execute(
                        """INSERT INTO Paciente (DNIPaciente, IdUsuario, Nombre, Apellidos, Edad, Direccion, Telefono)
                           VALUES (%s, %s, %s, %s, %s, %s, %s)""",
                        (dni_limpio, id_usuario, nombre, apellidos, None, "", "")
                    )
                    cursor.execute("RELEASE SAVEPOINT sp_insert_paciente")
                except psycopg2.IntegrityError as ie:
                    # Si la columna Edad tiene restricción NOT NULL, reintentar con valor por defecto 0
                    if getattr(ie, "pgcode", None) == "23502":
                        cursor.execute("ROLLBACK TO SAVEPOINT sp_insert_paciente")
                        cursor.execute(
                            """INSERT INTO Paciente (DNIPaciente, IdUsuario, Nombre, Apellidos, Edad, Direccion, Telefono)
                               VALUES (%s, %s, %s, %s, %s, %s, %s)""",
                            (dni_limpio, id_usuario, nombre, apellidos, 0, "", "")
                        )
                        cursor.execute("RELEASE SAVEPOINT sp_insert_paciente")
                    else:
                        raise
            return None

        resp_error = ejecutar_con_reintento_transaccional(_tx_registrar)
        if resp_error is not None:
            return resp_error

        enviar_bienvenida_async(correo_norm, nombre)

        return jsonify({"mensaje": "Registro exitoso"}), 201

    except PoolTimeoutError:
        raise
    except psycopg2.IntegrityError as ie:
        _, msg_err = clasificar_error_integridad(ie)
        return jsonify({"error": msg_err}), 409
    except Exception:
        print("ERROR CRÍTICO EN /api/registrar:")
        print(traceback.format_exc())
        return jsonify({"error": "Error interno del servidor"}), 500


# ===========================================================
# LOGIN (RF-06, RF-09)
# ===========================================================

def _formatear_espera_bloqueo(segundos):
    minutos = max(1, (int(segundos) + 59) // 60)
    if minutos == 1:
        return "1 minuto"
    return f"{minutos} minutos"


@app.route("/api/login", methods=["POST"])
@limiter.limit(os.getenv("RATE_LIMIT_LOGIN", "15 per minute"))
def login():
    try:
        datos = request.get_json()
        if not datos:
            return jsonify({"error": "No se recibieron datos JSON"}), 400

        err_bot = _validar_antibot(datos, min_delay_ms_override=0)
        if err_bot:
            return err_bot

        correo_norm = normalizar_correo(datos.get("correo"))
        password = datos.get("password") or ""

        if not correo_norm or not password:
            return jsonify({"error": "Correo y contraseña son obligatorios"}), 400

        # RF-09: Verificar bloqueo temporal antes de autenticar
        bloqueado, segundos_restantes = login_attempt_tracker.check_locked(correo_norm)
        if bloqueado:
            return jsonify({
                "error": f"Tu cuenta está temporalmente bloqueada por múltiples intentos fallidos. Intenta nuevamente en {_formatear_espera_bloqueo(segundos_restantes)}.",
                "locked": True,
                "retryAfterSeconds": segundos_restantes,
            }), 429

        with get_connection() as conn:
            with conn.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT u.IdUsuario, u.PasswordHash, u.Nombre, u.OnboardingCompleto, u.Etapa,
                           COALESCE(r.NombreRol, 'Paciente') AS NombreRol,
                           COALESCE(u.Activo, TRUE) AS Activo
                    FROM Usuario u
                    LEFT JOIN Rol r ON r.IdRol = u.IdRol
                    WHERE LOWER(u.Correo) = %s
                    """,
                    (correo_norm,)
                )
                usuario = cursor.fetchone()

        if not usuario or not check_password_hash(usuario[1], password):
            ahora_bloqueado, intentos, segundos_bloqueo = login_attempt_tracker.record_failure(correo_norm)
            if ahora_bloqueado:
                return jsonify({
                    "error": f"Has superado el límite de {LOGIN_MAX_FAILED_ATTEMPTS} intentos fallidos consecutivos. Por seguridad, tu acceso quedó bloqueado temporalmente por {_formatear_espera_bloqueo(segundos_bloqueo)}.",
                    "locked": True,
                    "retryAfterSeconds": segundos_bloqueo,
                }), 429

            restantes = max(0, LOGIN_MAX_FAILED_ATTEMPTS - intentos)
            return jsonify({
                "error": "Correo o contraseña incorrectos",
                "intentosRestantes": restantes,
            }), 401

        # Login exitoso: reiniciar contador de intentos fallidos y emitir sesión permanente renovable
        if len(usuario) > 6 and not usuario[6]:
            return jsonify({
                "error": "Esta cuenta se encuentra desactivada. Contacta al administrador."
            }), 403

        login_attempt_tracker.reset(correo_norm)
        id_usuario, _, nombre, onboarding_completo, etapa = usuario[0], usuario[1], usuario[2], usuario[3], usuario[4]
        rol_raw = usuario[5] if len(usuario) > 5 else "Paciente"
        rol_norm = normalizar_rol(rol_raw)

        dni_doctor = None
        if rol_norm == "Doctor":
            perfil_doc = doctor_repo.obtener_perfil_doctor_por_usuario(id_usuario)
            if not perfil_doc:
                return jsonify({
                    "error": "Tu cuenta médica aún no está vinculada a un registro de especialista. Contacta al administrador."
                }), 403
            dni_doctor = perfil_doc["dniDoctor"]

        session.clear()
        session.permanent = True
        session['user_id'] = id_usuario
        session['nombre'] = nombre
        session['etapa'] = etapa
        session['rol'] = rol_norm
        session['session_jti'] = secrets.token_urlsafe(16)
        session['session_iat'] = time.time()
        if dni_doctor:
            session['dni_doctor'] = dni_doctor

        plan_activo = None
        if rol_norm == "Paciente" and (os.getenv("STRIPE_SECRET_KEY") or "").strip():
            try:
                reconciliado = stripe_payment_service.reconciliar_pagos_pendientes_usuario(id_usuario)
                if reconciliado and reconciliado.get("pagado"):
                    plan_activo = reconciliado.get("plan")
                    session["plan_activo"] = plan_activo
            except Exception:
                pass

        return jsonify({
            "mensaje": "Login exitoso",
            "nombre": nombre,
            "etapa": etapa,
            "rol": rol_norm,
            "dniDoctor": dni_doctor,
            "planActivo": plan_activo,
            "onboardingCompleto": True if rol_norm == "Doctor" else bool(onboarding_completo)
        }), 200

    except PoolTimeoutError:
        raise
    except Exception:
        print("ERROR CRÍTICO EN /api/login:")
        print(traceback.format_exc())
        return jsonify({"error": "Error interno del servidor"}), 500


# ===========================================================
# LOGOUT (RF-07)
# ===========================================================

@app.route("/api/logout", methods=["POST"])
def logout():
    session_revocation_store.revoke_session(session.get("session_jti"))
    session.clear()
    response = jsonify({"mensaje": "Sesión cerrada"})
    response.delete_cookie(
        app.config.get("SESSION_COOKIE_NAME", "session"),
        path=app.config.get("SESSION_COOKIE_PATH", "/"),
        domain=app.config.get("SESSION_COOKIE_DOMAIN"),
        secure=app.config.get("SESSION_COOKIE_SECURE", False),
        httponly=app.config.get("SESSION_COOKIE_HTTPONLY", True),
        samesite=app.config.get("SESSION_COOKIE_SAMESITE", "Lax"),
    )
    response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    return response, 200


# ===========================================================
# RECUPERACIÓN DE CONTRASEÑA (RF-04, RF-05)
# ===========================================================

@app.route("/api/solicitar-recuperacion", methods=["POST"])
@limiter.limit("5 per minute")
def solicitar_recuperacion():
    try:
        datos = request.get_json()
        if not datos:
            return jsonify({"error": "No se recibieron datos JSON"}), 400

        err_bot = _validar_antibot(datos)
        if err_bot:
            return err_bot

        correo = normalizar_correo(datos.get("correo"))
        if not correo or not validar_correo(correo):
            return jsonify({"error": "Ingresa un correo electrónico válido"}), 400

        mensaje_generico = "Si el correo está registrado, te enviamos un código de verificación de 6 dígitos a tu correo electrónico."

        with get_connection() as conn:
            with conn.cursor() as cursor:
                cursor.execute(
                    "SELECT IdUsuario, Nombre, PasswordHash FROM Usuario WHERE LOWER(Correo) = %s",
                    (correo,)
                )
                usuario = cursor.fetchone()

        serializer = get_recovery_serializer()

        # Anti-enumeración: si el correo no existe, responder 200 con mensaje idéntico
        # y un token señuelo que nunca podrá validarse en el servidor.
        if not usuario:
            dummy_token = serializer.dumps(
                {
                    "correo": correo,
                    "pwd_sig": secrets.token_hex(12),
                    "jti": secrets.token_urlsafe(16),
                },
                salt="recuperar-contrasena"
            )
            return jsonify({
                "mensaje": mensaje_generico,
                "recoveryToken": dummy_token,
            }), 200

        _, nombre, password_hash = usuario
        codigo = f"{secrets.randbelow(900000) + 100000}"
        # Seguridad crítica: el hash del código se guarda EXCLUSIVAMENTE en el servidor,
        # nunca dentro del token enviado al cliente (evita crackeo offline de 6 dígitos).
        jti = recovery_token_store.issue(correo, codigo=codigo, secret_key=str(app.secret_key or ""))

        token = serializer.dumps(
            {
                "correo": correo,
                "pwd_sig": _password_signature(password_hash),
                "jti": jti,
            },
            salt="recuperar-contrasena"
        )

        reset_base_url = validar_reset_base_url(datos.get("resetBaseUrl"))

        reset_link = f"{reset_base_url}?token={token}&code={codigo}"
        enviado = enviar_correo_recuperacion(correo, nombre or "Usuaria", codigo, reset_link)

        if not enviado:
            recovery_token_store.mark_used(correo, jti)
            return jsonify({"error": "No se pudo enviar el correo de recuperación. Intenta nuevamente en unos minutos."}), 500

        return jsonify({
            "mensaje": mensaje_generico,
            "recoveryToken": token
        }), 200

    except PoolTimeoutError:
        raise
    except Exception:
        print("ERROR CRÍTICO EN /api/solicitar-recuperacion:")
        print(traceback.format_exc())
        return jsonify({"error": "Error interno del servidor"}), 500


@app.route("/api/restablecer-contrasena", methods=["POST"])
@limiter.limit("10 per minute")
def restablecer_contrasena():
    try:
        datos = request.get_json()
        if not datos:
            return jsonify({"error": "No se recibieron datos JSON"}), 400

        err_bot = _validar_antibot(datos, min_delay_ms_override=0)
        if err_bot:
            return err_bot

        token = (datos.get("token") or "").strip()
        codigo = str(datos.get("codigo") or "").strip()
        nueva_password = datos.get("nuevaPassword") or ""
        confirm_password = datos.get("confirmPassword") or ""

        if not token or not codigo or not nueva_password or not confirm_password:
            return jsonify({"error": "Completa todos los campos obligatorios"}), 400

        if nueva_password != confirm_password:
            return jsonify({"error": "Las contraseñas no coinciden"}), 400

        pwd_ok, pwd_error = validar_password(nueva_password)
        if not pwd_ok:
            return jsonify({"error": pwd_error}), 400

        serializer = get_recovery_serializer()
        try:
            payload = serializer.loads(
                token,
                salt="recuperar-contrasena",
                max_age=RECOVERY_CODE_TTL_SECONDS,
            )
        except SignatureExpired:
            return jsonify({"error": "El código ha expirado. Solicita uno nuevo."}), 400
        except BadSignature:
            return jsonify({"error": "Token de recuperación inválido. Solicita un nuevo código."}), 400

        correo = normalizar_correo(payload.get("correo"))
        jti = payload.get("jti")

        # RF-05 + Seguridad crítica: verificar código contra el servidor (con límite de 5 intentos)
        codigo_ok, motivo_codigo = recovery_token_store.verify_code(
            correo,
            jti,
            codigo,
            secret_key=str(app.secret_key or ""),
        )
        if not codigo_ok:
            return jsonify({"error": motivo_codigo or "El código de verificación es incorrecto"}), 400

        with get_connection() as conn:
            with conn.cursor() as cursor:
                cursor.execute(
                    "SELECT IdUsuario, PasswordHash FROM Usuario WHERE LOWER(Correo) = %s",
                    (correo,)
                )
                usuario = cursor.fetchone()

                if not usuario:
                    return jsonify({"error": "El código de verificación es incorrecto"}), 400

                if _password_signature(usuario[1]) != payload.get("pwd_sig"):
                    recovery_token_store.mark_used(correo, jti)
                    return jsonify({"error": "Este código ya fue utilizado. Solicita uno nuevo si lo necesitas."}), 400

                nuevo_hash = hash_password_seguro(nueva_password)
                cursor.execute(
                    "UPDATE Usuario SET PasswordHash = %s WHERE IdUsuario = %s",
                    (nuevo_hash, usuario[0])
                )
            conn.commit()

        # RF-05: Invalidar código, desbloquear intentos de login y revocar sesiones anteriores
        recovery_token_store.mark_used(correo, jti)
        login_attempt_tracker.reset(correo)
        session_revocation_store.revoke_all_for_user(usuario[0])

        return jsonify({
            "mensaje": "Contraseña actualizada correctamente. Ya puedes iniciar sesión."
        }), 200

    except PoolTimeoutError:
        raise
    except Exception:
        print("ERROR CRÍTICO EN /api/restablecer-contrasena:")
        print(traceback.format_exc())
        return jsonify({"error": "Error interno del servidor"}), 500


# ===========================================================
# COMPLETAR ONBOARDING
# ===========================================================

@app.route("/api/completar-onboarding", methods=["POST"])
def completar_onboarding():
    try:
        if 'user_id' not in session:
            return jsonify({"error": "No has iniciado sesión"}), 401

        datos = request.get_json()
        etapa = datos.get("etapa")
        sintomas = datos.get("sintomas", [])
        que_buscas = datos.get("queBuscas")

        sintomas_texto = ", ".join(sintomas)

        with get_connection() as conn:
            with conn.cursor() as cursor:
                cursor.execute(
                    """UPDATE Usuario 
                    SET Etapa = %s, SintomasInteres = %s, QueBuscas = %s, OnboardingCompleto = TRUE
                    WHERE IdUsuario = %s""",
                    (etapa, sintomas_texto, que_buscas, session['user_id'])
                )
            conn.commit()

        if etapa:
            session['etapa'] = etapa

        return jsonify({"mensaje": "Perfil completado"}), 200

    except PoolTimeoutError:
        raise
    except Exception:
        print("ERROR EN /api/completar-onboarding:")
        print(traceback.format_exc())
        return jsonify({"error": "Error interno del servidor"}), 500


# ===========================================================
# HELPERS MÓDULO 2 (RF-10, RF-11): TRATO PREFERIDO Y RACHA
# ===========================================================

_TRATO_COLUMNA_LISTA = False
_TRATOS_VALIDOS = {"femenino", "neutro", "formal", "masculino"}


def _asegurar_columna_trato_preferido(conn, cursor):
    global _TRATO_COLUMNA_LISTA
    if _TRATO_COLUMNA_LISTA:
        return
    cursor.execute(
        "ALTER TABLE Usuario ADD COLUMN IF NOT EXISTS TratoPreferido VARCHAR(20) DEFAULT 'femenino'"
    )
    conn.commit()
    _TRATO_COLUMNA_LISTA = True


def _normalizar_trato(trato):
    valor = (trato or "femenino").strip().lower()
    return valor if valor in _TRATOS_VALIDOS else "femenino"


def _construir_saludo_personalizado(nombre, trato_preferido):
    nombre_limpio = (nombre or "").strip() or "Usuaria"
    trato = _normalizar_trato(trato_preferido)
    tz_peru = datetime.timezone(datetime.timedelta(hours=-5))
    hora = datetime.datetime.now(tz_peru).hour
    if hora < 12:
        momento = "Buenos días"
    elif hora < 19:
        momento = "Buenas tardes"
    else:
        momento = "Buenas noches"

    if trato == "neutro":
        return {
            "saludoChico": f"{momento}, qué gusto verte de nuevo",
            "saludo": f"¡Hola, {nombre_limpio}!",
            "mensajeSaludo": "Nos alegra acompañarte hoy en tu camino de bienestar y equilibrio.",
        }
    if trato == "formal":
        return {
            "saludoChico": f"{momento}",
            "saludo": f"Le damos la bienvenida, {nombre_limpio}",
            "mensajeSaludo": "Esperamos que hoy tenga una jornada serena. Aquí puede revisar su seguimiento y próximas consultas.",
        }
    if trato == "masculino":
        return {
            "saludoChico": f"{momento}",
            "saludo": f"Bienvenido, {nombre_limpio}",
            "mensajeSaludo": "Nos alegra acompañarte hoy. Tómate un momento para cuidar tu bienestar.",
        }
    return {
        "saludoChico": f"{momento}",
        "saludo": f"Bienvenida, {nombre_limpio}",
        "mensajeSaludo": "Nos alegra acompañarte hoy. Tómate una pausa para escuchar cómo te sientes.",
    }


def _calcular_racha_actual(fechas):
    """Calcula días consecutivos activos (solo cuenta si el último registro fue hoy o ayer)."""
    if not fechas:
        return 0, False
    tz_peru = datetime.timezone(datetime.timedelta(hours=-5))
    hoy_peru = datetime.datetime.now(tz_peru).date()
    ultima_fecha = fechas[0]
    registro_hoy = ultima_fecha >= hoy_peru
    if (hoy_peru - ultima_fecha).days > 1:
        return 0, False

    racha = 1
    for i in range(1, len(fechas)):
        if (fechas[i - 1] - fechas[i]).days == 1:
            racha += 1
        else:
            break
    return racha, registro_hoy


# ===========================================================
# USUARIO ACTUAL (RF-10)
# ===========================================================

@app.route("/api/usuario-actual", methods=["GET"])
def usuario_actual():
    try:
        if 'user_id' not in session:
            return jsonify({"error": "No hay sesión activa"}), 401

        with get_connection() as conn:
            with conn.cursor() as cursor:
                _asegurar_columna_trato_preferido(conn, cursor)
                cursor.execute(
                    """
                    SELECT u.Nombre, u.Etapa, COALESCE(u.TratoPreferido, 'femenino'),
                           COALESCE(r.NombreRol, 'Paciente')
                    FROM Usuario u
                    LEFT JOIN Rol r ON r.IdRol = u.IdRol
                    WHERE u.IdUsuario = %s
                    """,
                    (session['user_id'],)
                )
                fila = cursor.fetchone()

        if not fila:
            return jsonify({"error": "Usuario no encontrado"}), 404

        nombre, etapa, trato = fila[0], fila[1], _normalizar_trato(fila[2])
        rol_norm = normalizar_rol(fila[3] if len(fila) > 3 else session.get("rol"))
        session['nombre'] = nombre
        session['etapa'] = etapa
        session['trato_preferido'] = trato
        session['rol'] = rol_norm

        dni_doctor = session.get('dni_doctor')
        if rol_norm == "Doctor" and not dni_doctor:
            perfil_doc = doctor_repo.obtener_perfil_doctor_por_usuario(session['user_id'])
            if perfil_doc:
                dni_doctor = perfil_doc["dniDoctor"]
                session['dni_doctor'] = dni_doctor

        saludo_info = _construir_saludo_personalizado(nombre, trato)

        return jsonify({
            "nombre": nombre,
            "etapa": etapa,
            "rol": rol_norm,
            "dniDoctor": dni_doctor if rol_norm == "Doctor" else None,
            "tratoPreferido": trato,
            **saludo_info,
        }), 200
    except PoolTimeoutError:
        raise
    except Exception:
        print("ERROR EN /api/usuario-actual:")
        print(traceback.format_exc())
        return jsonify({"error": "Error interno del servidor"}), 500


# ===========================================================
# ESTADO DEL PERFIL (¿ya tiene DNI registrado?)
# ===========================================================

@app.route("/api/estado-perfil", methods=["GET"])
def estado_perfil():
    if 'user_id' not in session:
        return jsonify({"error": "No hay sesión activa"}), 401

    with get_connection() as conn:
        with conn.cursor() as cursor:
            cursor.execute("SELECT DNIPaciente FROM Paciente WHERE IdUsuario = %s", (session['user_id'],))
            fila = cursor.fetchone()

    return jsonify({"tienePerfil": fila is not None}), 200


# ===========================================================
# COMPLETAR PERFIL BÁSICO (DNI, edad, dirección, teléfono)
# ===========================================================

@app.route("/api/completar-perfil-basico", methods=["POST"])
def completar_perfil_basico():
    try:
        if 'user_id' not in session:
            return jsonify({"error": "No has iniciado sesión"}), 401

        datos = request.get_json()
        dni = datos.get("dni")
        edad = datos.get("edad")
        direccion = datos.get("direccion", "")
        telefono = datos.get("telefono", "")

        if not dni or not edad:
            return jsonify({"error": "DNI y edad son obligatorios"}), 400

        if len(dni) != 8 or not dni.isdigit():
            return jsonify({"error": "El DNI debe tener 8 dígitos"}), 400

        with get_connection() as conn:
            with conn.cursor() as cursor:
                cursor.execute("SELECT Nombre, Apellidos FROM Usuario WHERE IdUsuario = %s", (session['user_id'],))
                usuario_row = cursor.fetchone()
                if not usuario_row:
                    return jsonify({"error": "Usuario no encontrado"}), 404
                nombre, apellidos = usuario_row[0], usuario_row[1]

                cursor.execute("SELECT DNIPaciente FROM Paciente WHERE DNIPaciente = %s", (dni,))
                if cursor.fetchone():
                    return jsonify({"error": "Este DNI ya está registrado"}), 400

                cursor.execute(
                    """INSERT INTO Paciente (DNIPaciente, IdUsuario, Nombre, Apellidos, Edad, Direccion, Telefono)
                       VALUES (%s, %s, %s, %s, %s, %s, %s)""",
                    (dni, session['user_id'], nombre, apellidos, edad, direccion, telefono)
                )
            conn.commit()

        return jsonify({"mensaje": "Perfil completado"}), 201

    except PoolTimeoutError:
        raise
    except psycopg2.IntegrityError:
        return jsonify({"error": "Este DNI o perfil ya está registrado"}), 409
    except Exception:
        print("ERROR EN /api/completar-perfil-basico:")
        print(traceback.format_exc())
        return jsonify({"error": "Error interno del servidor"}), 500


# ===========================================================
# CATÁLOGO DE SÍNTOMAS
# ===========================================================

@app.route("/api/catalogo-sintomas", methods=["GET"])
def catalogo_sintomas():
    with get_connection() as conn:
        with conn.cursor() as cursor:
            cursor.execute("SELECT IdCatSintoma, NombreSintoma, Categoria FROM CatlogoSintoma")
            filas = cursor.fetchall()

    sintomas = [{"id": f[0], "nombre": f[1], "categoria": f[2]} for f in filas]
    return jsonify(sintomas), 200


# ===========================================================
# ESQUEMA Y HELPERS DEL MÓDULO 3: DIARIO Y MICRO-HÁBITOS
# ===========================================================

_diario_schema_checked = False
_diario_schema_lock = threading.Lock()


def _asegurar_esquema_diario(conn, cursor):
    global _diario_schema_checked
    if _diario_schema_checked:
        return
    with _diario_schema_lock:
        if _diario_schema_checked:
            return
        try:
            cursor.execute("ALTER TABLE DiarioSintoma ADD COLUMN IF NOT EXISTS NivelEnergia INTEGER")
            cursor.execute("ALTER TABLE DiarioSintoma ADD COLUMN IF NOT EXISTS HorasSueno NUMERIC(4,1)")
            cursor.execute("ALTER TABLE DiarioSintoma ADD COLUMN IF NOT EXISTS DespertaresNocturnos INTEGER")
            cursor.execute(
                """
                CREATE TABLE IF NOT EXISTS MicroHabitoDiario (
                    IdHabitoDiario SERIAL PRIMARY KEY,
                    DNIPaciente VARCHAR(20) NOT NULL,
                    Fecha DATE NOT NULL,
                    ClaveHabito VARCHAR(60) NOT NULL,
                    Completado BOOLEAN NOT NULL DEFAULT TRUE,
                    FechaActualizacion TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    UNIQUE (DNIPaciente, Fecha, ClaveHabito)
                )
                """
            )
            conn.commit()
            _diario_schema_checked = True
        except Exception:
            try:
                conn.rollback()
            except Exception:
                pass


def _obtener_racha_paciente(cursor, dni_paciente):
    cursor.execute(
        """
        SELECT DISTINCT FechaRegistro::date AS Fecha
        FROM DiarioSintoma
        WHERE DNIPaciente = %s
        ORDER BY Fecha DESC
        """,
        (dni_paciente,),
    )
    fechas = [row[0] for row in cursor.fetchall() if row[0] is not None]
    return calcular_racha_diario(fechas)


def _consultar_registros_diario(cursor, dni_paciente, fecha_filtro=None, sintoma_id=None, limit=10):
    where_clauses = ["d.DNIPaciente = %s"]
    params = [dni_paciente]

    if fecha_filtro:
        where_clauses.append("d.FechaRegistro::date = %s")
        params.append(fecha_filtro)

    if sintoma_id is not None:
        where_clauses.append(
            "EXISTS (SELECT 1 FROM DetalleDiarioSintoma ddf WHERE ddf.IdDiario = d.IdDiario AND ddf.IdCatSintoma = %s)"
        )
        params.append(sintoma_id)

    where_sql = " AND ".join(where_clauses)
    params.append(limit)

    cursor.execute(
        f"""
        SELECT
            d.IdDiario,
            d.FechaRegistro,
            COALESCE(d.NivelEnergia, d.CalidadSueno) AS EnergiaNum,
            d.CalidadSueno,
            d.HorasSueno,
            d.DespertaresNocturnos,
            d.ComentariosGenerales,
            COALESCE(
                json_agg(
                    json_build_object(
                        'idCatSintoma', c.IdCatSintoma,
                        'nombre', c.NombreSintoma,
                        'intensidad', dd.Nivelinternsidad
                    )
                ) FILTER (WHERE c.IdCatSintoma IS NOT NULL),
                '[]'::json
            ) AS SintomasDetalle
        FROM DiarioSintoma d
        LEFT JOIN DetalleDiarioSintoma dd ON dd.IdDiario = d.IdDiario
        LEFT JOIN CatlogoSintoma c ON c.IdCatSintoma = dd.IdCatSintoma
        WHERE {where_sql}
        GROUP BY d.IdDiario, d.FechaRegistro, d.NivelEnergia, d.CalidadSueno, d.HorasSueno, d.DespertaresNocturnos, d.ComentariosGenerales
        ORDER BY d.FechaRegistro DESC, d.IdDiario DESC
        LIMIT %s
        """,
        tuple(params),
    )
    filas = cursor.fetchall()

    registros = []
    for f in filas:
        detalle_raw = f[7] or []
        sintomas_detalle = []
        sintomas_texto_partes = []
        for det in detalle_raw:
            nivel = int(det.get("intensidad") or 3)
            etiqueta = etiqueta_intensidad(nivel)
            nombre = det.get("nombre") or ""
            sintomas_detalle.append({
                "idCatSintoma": det.get("idCatSintoma"),
                "nombre": nombre,
                "intensidad": nivel,
                "intensidadEtiqueta": etiqueta,
            })
            if nombre:
                sintomas_texto_partes.append(f"{nombre} ({etiqueta})")

        fecha_val = f[1]
        if isinstance(fecha_val, datetime.datetime):
            fecha_date = fecha_val.date()
        else:
            fecha_date = fecha_val

        registros.append({
            "idDiario": f[0],
            "fecha": fecha_date.strftime("%d/%m/%Y") if fecha_date else "",
            "fechaIso": fecha_date.isoformat() if fecha_date else "",
            "energia": MAPA_NUM_A_ENERGIA.get(int(f[2] or 3), "Regular"),
            "calidadSueno": int(f[3]) if f[3] is not None else None,
            "horasSueno": float(f[4]) if f[4] is not None else None,
            "despertaresNocturnos": int(f[5]) if f[5] is not None else None,
            "sintomas": ", ".join(sintomas_texto_partes) if sintomas_texto_partes else "Sin síntomas registrados",
            "sintomasDetalle": sintomas_detalle,
            "nota": (f[6] or "").strip(),
        })
    return registros


# ===========================================================
# REGISTRAR ENTRADA DEL DIARIO (RF-17, RF-18, RF-19, RF-20, RF-28, RF-30)
# ===========================================================

@app.route("/api/registrar-diario", methods=["POST"])
def registrar_diario():
    try:
        if 'user_id' not in session:
            return jsonify({"error": "No has iniciado sesión"}), 401

        datos = request.get_json()
        entrada, error = validar_entrada_diario(datos)
        if error:
            return jsonify({"error": error}), 400

        with get_connection() as conn:
            with conn.cursor() as cursor:
                _asegurar_esquema_diario(conn, cursor)
                cursor.execute("SELECT DNIPaciente FROM Paciente WHERE IdUsuario = %s", (session['user_id'],))
                paciente_row = cursor.fetchone()
                if not paciente_row:
                    return jsonify({"error": "Debes completar tu perfil (DNI) antes de usar el diario"}), 400
                dni_paciente = paciente_row[0]

                hoy = fecha_hoy_peru()
                cursor.execute(
                    """INSERT INTO DiarioSintoma
                       (DNIPaciente, FechaRegistro, CalidadSueno, NivelEnergia, HorasSueno, DespertaresNocturnos, ComentariosGenerales)
                       VALUES (%s, %s, %s, %s, %s, %s, %s)
                       RETURNING IdDiario""",
                    (
                        dni_paciente,
                        hoy,
                        entrada["calidad_sueno"],
                        entrada["nivel_energia"],
                        entrada["horas_sueno"],
                        entrada["despertares"],
                        entrada["comentarios"],
                    ),
                )
                id_diario = cursor.fetchone()[0]

                for s in entrada["sintomas"]:
                    cursor.execute(
                        """INSERT INTO DetalleDiarioSintoma (IdDiario, IdCatSintoma, Nivelinternsidad)
                           VALUES (%s, %s, %s)""",
                        (id_diario, s["idCatSintoma"], s["intensidad"]),
                    )

                racha, registro_hoy = _obtener_racha_paciente(cursor, dni_paciente)
            conn.commit()
        salud_service.invalidar_cache(session['user_id'])

        return jsonify({
            "mensaje": "Registro guardado correctamente",
            "idDiario": id_diario,
            "calidadSueno": entrada["calidad_sueno"],
            "racha": racha,
            "registroHoy": registro_hoy,
        }), 201

    except PoolTimeoutError:
        raise
    except Exception:
        print("ERROR EN /api/registrar-diario:")
        print(traceback.format_exc())
        return jsonify({"error": "Error interno del servidor"}), 500


# ===========================================================
# EDITAR Y ELIMINAR REGISTRO DEL DIARIO (RF-21, RF-28, RF-30)
# ===========================================================

@app.route("/api/diario/<int:id_diario>", methods=["PUT"])
def editar_diario(id_diario):
    try:
        if 'user_id' not in session:
            return jsonify({"error": "No has iniciado sesión"}), 401

        datos = request.get_json()
        entrada, error = validar_entrada_diario(datos)
        if error:
            return jsonify({"error": error}), 400

        with get_connection() as conn:
            with conn.cursor() as cursor:
                _asegurar_esquema_diario(conn, cursor)
                cursor.execute("SELECT DNIPaciente FROM Paciente WHERE IdUsuario = %s", (session['user_id'],))
                paciente_row = cursor.fetchone()
                if not paciente_row:
                    return jsonify({"error": "Perfil no encontrado"}), 404
                dni_paciente = paciente_row[0]

                cursor.execute(
                    "SELECT IdDiario FROM DiarioSintoma WHERE IdDiario = %s AND DNIPaciente = %s",
                    (id_diario, dni_paciente),
                )
                if not cursor.fetchone():
                    return jsonify({"error": "Registro no encontrado"}), 404

                cursor.execute(
                    """UPDATE DiarioSintoma
                       SET CalidadSueno = %s,
                           NivelEnergia = %s,
                           HorasSueno = %s,
                           DespertaresNocturnos = %s,
                           ComentariosGenerales = %s
                       WHERE IdDiario = %s AND DNIPaciente = %s""",
                    (
                        entrada["calidad_sueno"],
                        entrada["nivel_energia"],
                        entrada["horas_sueno"],
                        entrada["despertares"],
                        entrada["comentarios"],
                        id_diario,
                        dni_paciente,
                    ),
                )

                cursor.execute("DELETE FROM DetalleDiarioSintoma WHERE IdDiario = %s", (id_diario,))
                for s in entrada["sintomas"]:
                    cursor.execute(
                        """INSERT INTO DetalleDiarioSintoma (IdDiario, IdCatSintoma, Nivelinternsidad)
                           VALUES (%s, %s, %s)""",
                        (id_diario, s["idCatSintoma"], s["intensidad"]),
                    )

                racha, registro_hoy = _obtener_racha_paciente(cursor, dni_paciente)
            conn.commit()
        salud_service.invalidar_cache(session['user_id'])

        return jsonify({
            "mensaje": "Registro actualizado correctamente",
            "idDiario": id_diario,
            "racha": racha,
            "registroHoy": registro_hoy,
        }), 200

    except PoolTimeoutError:
        raise
    except Exception:
        print("ERROR EN PUT /api/diario:")
        print(traceback.format_exc())
        return jsonify({"error": "Error interno del servidor"}), 500


@app.route("/api/diario/<int:id_diario>", methods=["DELETE"])
def eliminar_diario(id_diario):
    try:
        if 'user_id' not in session:
            return jsonify({"error": "No has iniciado sesión"}), 401

        with get_connection() as conn:
            with conn.cursor() as cursor:
                _asegurar_esquema_diario(conn, cursor)
                cursor.execute("SELECT DNIPaciente FROM Paciente WHERE IdUsuario = %s", (session['user_id'],))
                paciente_row = cursor.fetchone()
                if not paciente_row:
                    return jsonify({"error": "Perfil no encontrado"}), 404
                dni_paciente = paciente_row[0]

                cursor.execute(
                    "SELECT IdDiario FROM DiarioSintoma WHERE IdDiario = %s AND DNIPaciente = %s",
                    (id_diario, dni_paciente),
                )
                if not cursor.fetchone():
                    return jsonify({"error": "Registro no encontrado"}), 404

                cursor.execute("DELETE FROM DetalleDiarioSintoma WHERE IdDiario = %s", (id_diario,))
                cursor.execute(
                    "DELETE FROM DiarioSintoma WHERE IdDiario = %s AND DNIPaciente = %s",
                    (id_diario, dni_paciente),
                )

                racha, registro_hoy = _obtener_racha_paciente(cursor, dni_paciente)
            conn.commit()
        salud_service.invalidar_cache(session['user_id'])

        return jsonify({
            "mensaje": "Registro eliminado correctamente",
            "racha": racha,
            "registroHoy": registro_hoy,
        }), 200

    except PoolTimeoutError:
        raise
    except Exception:
        print("ERROR EN DELETE /api/diario:")
        print(traceback.format_exc())
        return jsonify({"error": "Error interno del servidor"}), 500


# ===========================================================
# REGISTROS RECIENTES DEL DIARIO CON FILTROS (RF-23, RF-27)
# ===========================================================

@app.route("/api/diario-reciente", methods=["GET"])
def diario_reciente():
    try:
        if 'user_id' not in session:
            return jsonify({"error": "No hay sesión activa"}), 401

        fecha_param = (request.args.get("fecha") or "").strip()
        fecha_filtro = None
        if fecha_param:
            try:
                fecha_filtro = datetime.date.fromisoformat(fecha_param)
            except ValueError:
                return jsonify({"error": "Formato de fecha inválido (usa YYYY-MM-DD)"}), 400

        sintoma_param = (request.args.get("sintomaId") or "").strip()
        sintoma_id = None
        if sintoma_param:
            try:
                sintoma_id = int(sintoma_param)
            except ValueError:
                return jsonify({"error": "ID de síntoma inválido"}), 400

        try:
            limit = max(1, min(50, int(request.args.get("limit") or 10)))
        except ValueError:
            limit = 10

        with get_connection() as conn:
            with conn.cursor() as cursor:
                _asegurar_esquema_diario(conn, cursor)
                cursor.execute("SELECT DNIPaciente FROM Paciente WHERE IdUsuario = %s", (session['user_id'],))
                paciente_row = cursor.fetchone()
                if not paciente_row:
                    return jsonify([]), 200
                dni_paciente = paciente_row[0]

                registros = _consultar_registros_diario(
                    cursor,
                    dni_paciente,
                    fecha_filtro=fecha_filtro,
                    sintoma_id=sintoma_id,
                    limit=limit,
                )

        return jsonify(registros), 200

    except PoolTimeoutError:
        raise
    except Exception:
        print("ERROR EN /api/diario-reciente:")
        print(traceback.format_exc())
        return jsonify({"error": "Error interno del servidor"}), 500


# ===========================================================
# MICRO-HÁBITOS CONTEXTUALES, ASISTENTE IA Y RACHA (RF-24, RF-25, RF-26, RF-30)
# ===========================================================

@app.route("/api/diario-insights", methods=["GET"])
def diario_insights():
    try:
        if 'user_id' not in session:
            return jsonify({"error": "No hay sesión activa"}), 401

        hoy = fecha_hoy_peru()
        sub_info = obtener_suscripcion_usuario(session['user_id'])
        plan_actual = sub_info.get("plan", "free")
        estado_sub = sub_info.get("estado", "free")
        es_premium = (estado_sub == "activa" and plan_actual in DURACION_PLANES_DIAS)
        session["plan_activo"] = plan_actual

        with get_connection() as conn:
            with conn.cursor() as cursor:
                _asegurar_esquema_diario(conn, cursor)
                cursor.execute("SELECT DNIPaciente FROM Paciente WHERE IdUsuario = %s", (session['user_id'],))
                paciente_row = cursor.fetchone()
                if not paciente_row:
                    habitos, _ = seleccionar_microhabitos_contextuales([], [], set(), fecha=hoy)
                    return jsonify({
                        "microhabitos": habitos,
                        "sintomaPredominante": None,
                        "completadosHoy": 0,
                        "totalHabitos": len(habitos),
                        "fechaRotacion": hoy.isoformat(),
                        "esPremium": es_premium,
                        "plan": plan_actual,
                        "estadoSuscripcion": estado_sub,
                        "asistenteIA": generar_mensaje_asistente_ia([], es_premium=es_premium),
                        "racha": 0,
                        "registroHoy": False,
                    }), 200

                dni_paciente = paciente_row[0]
                registros = _consultar_registros_diario(cursor, dni_paciente, limit=10)
                racha, registro_hoy = _obtener_racha_paciente(cursor, dni_paciente)

                completados_hoy = set()
                try:
                    cursor.execute(
                        """
                        SELECT ClaveHabito
                        FROM MicroHabitoDiario
                        WHERE DNIPaciente = %s AND Fecha = %s AND Completado = TRUE
                        """,
                        (dni_paciente, hoy),
                    )
                    completados_hoy = {row[0] for row in cursor.fetchall() if row[0]}
                except Exception:
                    try:
                        conn.rollback()
                    except Exception:
                        pass
                    completados_hoy = set()

        hoy_iso = hoy.isoformat()
        sintomas_hoy = []
        sintomas_recientes = []
        for reg in registros:
            nombres = [d["nombre"] for d in (reg.get("sintomasDetalle") or []) if d.get("nombre")]
            sintomas_recientes.extend(nombres)
            if reg.get("fechaIso") == hoy_iso:
                sintomas_hoy.extend(nombres)

        habitos, sintoma_top = seleccionar_microhabitos_contextuales(
            sintomas_hoy, sintomas_recientes, completados_hoy, fecha=hoy
        )
        asistente = generar_mensaje_asistente_ia(registros, es_premium=es_premium)
        completados_en_lista = sum(1 for h in habitos if h["completado"])

        return jsonify({
            "microhabitos": habitos,
            "sintomaPredominante": sintoma_top,
            "completadosHoy": completados_en_lista,
            "totalHabitos": len(habitos),
            "fechaRotacion": hoy.isoformat(),
            "esPremium": es_premium,
            "plan": plan_actual,
            "estadoSuscripcion": estado_sub,
            "asistenteIA": asistente,
            "racha": racha,
            "registroHoy": registro_hoy,
        }), 200

    except PoolTimeoutError:
        raise
    except Exception:
        print("ERROR EN /api/diario-insights:")
        print(traceback.format_exc())
        return jsonify({"error": "Error interno del servidor"}), 500


@app.route("/api/microhabitos/toggle", methods=["POST"])
def toggle_microhabito():
    try:
        if 'user_id' not in session:
            return jsonify({"error": "No has iniciado sesión"}), 401

        datos = request.get_json() or {}
        clave = (datos.get("clave") or "").strip()[:60]
        completado = bool(datos.get("completado", True))

        if not clave:
            return jsonify({"error": "Clave de micro-hábito requerida"}), 400

        hoy = fecha_hoy_peru()

        with get_connection() as conn:
            with conn.cursor() as cursor:
                _asegurar_esquema_diario(conn, cursor)
                cursor.execute("SELECT DNIPaciente FROM Paciente WHERE IdUsuario = %s", (session['user_id'],))
                paciente_row = cursor.fetchone()
                if not paciente_row:
                    return jsonify({"error": "Debes completar tu perfil (DNI) primero"}), 400
                dni_paciente = paciente_row[0]

                cursor.execute(
                    """
                    INSERT INTO MicroHabitoDiario (DNIPaciente, Fecha, ClaveHabito, Completado, FechaActualizacion)
                    VALUES (%s, %s, %s, %s, CURRENT_TIMESTAMP)
                    ON CONFLICT (DNIPaciente, Fecha, ClaveHabito)
                    DO UPDATE SET Completado = EXCLUDED.Completado, FechaActualizacion = CURRENT_TIMESTAMP
                    """,
                    (dni_paciente, hoy, clave, completado),
                )

                cursor.execute(
                    """
                    SELECT COUNT(*)
                    FROM MicroHabitoDiario
                    WHERE DNIPaciente = %s AND Fecha = %s AND Completado = TRUE
                    """,
                    (dni_paciente, hoy),
                )
                total_completados = int(cursor.fetchone()[0] or 0)
            conn.commit()

        return jsonify({
            "mensaje": "Micro-hábito completado" if completado else "Micro-hábito desmarcado",
            "clave": clave,
            "completado": completado,
            "completadosHoy": total_completados,
        }), 200

    except PoolTimeoutError:
        raise
    except Exception:
        print("ERROR EN /api/microhabitos/toggle:")
        print(traceback.format_exc())
        return jsonify({"error": "Error interno del servidor"}), 500

# ===========================================================
# INDICADORES DE SALUD (RF-31..RF-37: rangos 7d / 30d / 90d + PDF)
# ===========================================================

@app.route("/api/indicadores-salud", methods=["GET"])
def indicadores_salud():
    try:
        if 'user_id' not in session:
            return jsonify({"error": "No hay sesión activa"}), 401

        rango = request.args.get("rango", "7d")
        resultado = salud_service.obtener_indicadores(session['user_id'], rango=rango)
        return jsonify(resultado), 200

    except PoolTimeoutError:
        raise
    except Exception:
        print("ERROR EN /api/indicadores-salud:")
        print(traceback.format_exc())
        return jsonify({"error": "Error interno del servidor"}), 500


@app.route("/api/resumen-salud-pdf", methods=["GET"])
def resumen_salud_pdf():
    try:
        if 'user_id' not in session:
            return jsonify({"error": "No hay sesión activa"}), 401

        rango = request.args.get("rango", "7d")
        datos = salud_service.obtener_datos_exportacion(session['user_id'], rango=rango)
        return jsonify(datos), 200

    except PoolTimeoutError:
        raise
    except Exception:
        print("ERROR EN /api/resumen-salud-pdf:")
        print(traceback.format_exc())
        return jsonify({"error": "Error interno del servidor"}), 500


# ===========================================================
# ESQUEMA Y DATOS DEL PERFIL (Módulo 8: RF-65..RF-71)
# ===========================================================

_PERFIL_SCHEMA_LISTO = False


def _asegurar_esquema_perfil(conn, cursor):
    global _PERFIL_SCHEMA_LISTO
    if _PERFIL_SCHEMA_LISTO:
        return
    try:
        cursor.execute("ALTER TABLE Usuario ADD COLUMN IF NOT EXISTS FechaNacimiento DATE")
        cursor.execute("ALTER TABLE Usuario ADD COLUMN IF NOT EXISTS PreferenciasIA TEXT")
        cursor.execute("ALTER TABLE Usuario ADD COLUMN IF NOT EXISTS ConsentimientoSalud BOOLEAN NOT NULL DEFAULT TRUE")
        cursor.execute("ALTER TABLE Usuario ADD COLUMN IF NOT EXISTS FechaConsentimientoSalud TIMESTAMP")
        cursor.execute(
            """
            CREATE TABLE IF NOT EXISTS SoporteTicket (
                IdTicket SERIAL PRIMARY KEY,
                IdUsuario INTEGER REFERENCES Usuario(IdUsuario) ON DELETE SET NULL,
                Correo VARCHAR(160) NOT NULL,
                Categoria VARCHAR(80) NOT NULL,
                Asunto VARCHAR(140) NOT NULL,
                Mensaje TEXT NOT NULL,
                Estado VARCHAR(30) NOT NULL DEFAULT 'Recibido',
                FechaCreacion TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        conn.commit()
        _PERFIL_SCHEMA_LISTO = True
    except Exception:
        try:
            conn.rollback()
        except Exception:
            pass


@app.route("/api/perfil-datos", methods=["GET"])
def perfil_datos():
    try:
        if 'user_id' not in session:
            return jsonify({"error": "No hay sesión activa"}), 401

        with get_connection() as conn:
            with conn.cursor() as cursor:
                _asegurar_columna_trato_preferido(conn, cursor)
                _asegurar_esquema_perfil(conn, cursor)
                cursor.execute(
                    """SELECT Nombre, Apellidos, Correo, Etapa, FechaRegistro,
                              COALESCE(TratoPreferido, 'femenino'), FechaNacimiento, PreferenciasIA
                       FROM Usuario WHERE IdUsuario = %s""",
                    (session['user_id'],)
                )
                u = cursor.fetchone()
                if not u:
                    return jsonify({"error": "Usuario no encontrado"}), 404
                nombre, apellidos, correo, etapa, fecha_registro, trato_preferido, fecha_nac, prefs_ia_raw = u
                trato_preferido = _normalizar_trato(trato_preferido)
                preferencias_ia = normalizar_preferencias_ia(prefs_ia_raw)

                # Buscar datos de Paciente si ya completó su perfil
                cursor.execute(
                    "SELECT DNIPaciente, Telefono, Direccion FROM Paciente WHERE IdUsuario = %s",
                    (session['user_id'],)
                )
                p = cursor.fetchone()
                telefono = p[1] if p else ""
                direccion = p[2] if p else ""
                dni_paciente = p[0] if p else None

                # Calcular racha real (días consecutivos activos en el Diario)
                racha = 0
                if dni_paciente:
                    cursor.execute(
                        """SELECT DISTINCT FechaRegistro::date AS Fecha
                        FROM DiarioSintoma WHERE DNIPaciente = %s
                        ORDER BY Fecha DESC""",
                        (dni_paciente,)
                    )
                    fechas = [f[0] for f in cursor.fetchall()]
                    racha, _ = _calcular_racha_actual(fechas)

        try:
            sub_info = obtener_suscripcion_usuario(session['user_id'])
        except Exception:
            sub_info = {"plan": "free", "estado": "free", "diasRestantes": 0}

        plan_activo = sub_info.get("plan", "free")
        plan_estado = sub_info.get("estado", "free")
        plan_nombre = formatear_nombre_plan(plan_activo, plan_estado)

        try:
            compartir_diario_doctor = doctor_repo.obtener_consentimiento_diario_usuario(session['user_id'])
        except Exception:
            compartir_diario_doctor = False

        return jsonify({
            "nombre": nombre,
            "apellidos": apellidos or "",
            "correo": correo,
            "etapa": etapa or "No definida",
            "fechaNacimiento": fecha_nac.isoformat() if isinstance(fecha_nac, (datetime.date, datetime.datetime)) else (str(fecha_nac) if fecha_nac else ""),
            "miembroDesde": formatear_mes_anio_es(fecha_registro),
            "racha": racha,
            "telefono": telefono,
            "direccion": direccion,
            "tratoPreferido": trato_preferido,
            "planActivo": plan_activo,
            "planEstado": plan_estado,
            "planNombre": plan_nombre,
            "diasRestantes": sub_info.get("diasRestantes", 0),
            "preferenciasIA": preferencias_ia,
            "compartirDiarioDoctor": compartir_diario_doctor,
        }), 200

    except PoolTimeoutError:
        raise
    except Exception:
        print("ERROR EN /api/perfil-datos:")
        print(traceback.format_exc())
        return jsonify({"error": "Error interno del servidor"}), 500


# ===========================================================
# ACTUALIZAR PERFIL (RF-65: nombre, teléfono, fecha nacimiento, etapa)
# ===========================================================

@app.route("/api/actualizar-perfil", methods=["POST"])
def actualizar_perfil():
    try:
        if 'user_id' not in session:
            return jsonify({"error": "No has iniciado sesión"}), 401

        datos = request.get_json() or {}
        nombre = (datos.get("nombre") or "").strip()
        apellidos = (datos.get("apellidos") or "").strip()
        direccion = (datos.get("direccion") or "").strip()
        trato_preferido = _normalizar_trato(datos.get("tratoPreferido")) if "tratoPreferido" in datos else None

        if not nombre:
            return jsonify({"error": "El nombre es obligatorio"}), 400

        tel_ok, telefono, tel_err = validar_telefono(datos.get("telefono"))
        if not tel_ok:
            return jsonify({"error": tel_err}), 400

        fn_presente = "fechaNacimiento" in datos
        fecha_nac_val = None
        if fn_presente:
            fn_ok, fecha_nac_val, fn_err = validar_fecha_nacimiento(datos.get("fechaNacimiento"))
            if not fn_ok:
                return jsonify({"error": fn_err}), 400

        etapa_presente = "etapa" in datos and bool((datos.get("etapa") or "").strip())
        etapa_canonica = None
        if etapa_presente:
            etapa_canonica = normalizar_etapa(datos.get("etapa"))
            if not etapa_canonica:
                return jsonify({"error": "Selecciona una etapa actual válida"}), 400

        with get_connection() as conn:
            with conn.cursor() as cursor:
                _asegurar_columna_trato_preferido(conn, cursor)
                _asegurar_esquema_perfil(conn, cursor)

                sets = ["Nombre = %s", "Apellidos = %s"]
                params = [nombre, apellidos]
                if trato_preferido is not None:
                    sets.append("TratoPreferido = %s")
                    params.append(trato_preferido)
                if etapa_presente:
                    sets.append("Etapa = %s")
                    params.append(etapa_canonica)
                if fn_presente:
                    sets.append("FechaNacimiento = %s")
                    params.append(fecha_nac_val)

                params.append(session['user_id'])
                cursor.execute(
                    f"UPDATE Usuario SET {', '.join(sets)} WHERE IdUsuario = %s",
                    tuple(params)
                )

                cursor.execute("SELECT DNIPaciente FROM Paciente WHERE IdUsuario = %s", (session['user_id'],))
                p = cursor.fetchone()
                if p:
                    if fecha_nac_val is not None:
                        hoy = hoy_lima()
                        edad_calc = hoy.year - fecha_nac_val.year - ((hoy.month, hoy.day) < (fecha_nac_val.month, fecha_nac_val.day))
                        cursor.execute(
                            "UPDATE Paciente SET Nombre = %s, Apellidos = %s, Telefono = %s, Direccion = %s, Edad = %s WHERE IdUsuario = %s",
                            (nombre, apellidos, telefono, direccion, edad_calc, session['user_id'])
                        )
                    else:
                        cursor.execute(
                            "UPDATE Paciente SET Nombre = %s, Apellidos = %s, Telefono = %s, Direccion = %s WHERE IdUsuario = %s",
                            (nombre, apellidos, telefono, direccion, session['user_id'])
                        )
            conn.commit()

        session['nombre'] = nombre
        if trato_preferido is not None:
            session['trato_preferido'] = trato_preferido
        if etapa_canonica:
            session['etapa'] = etapa_canonica

        return jsonify({"mensaje": "Perfil actualizado correctamente"}), 200

    except PoolTimeoutError:
        raise
    except Exception:
        print("ERROR EN /api/actualizar-perfil:")
        print(traceback.format_exc())
        return jsonify({"error": "Error interno del servidor"}), 500


# ===========================================================
# CAMBIAR CONTRASEÑA (RF-66: verificación de contraseña vigente)
# ===========================================================

@app.route("/api/cambiar-contrasena", methods=["POST"])
@limiter.limit("10 per minute")
def cambiar_contrasena():
    try:
        if 'user_id' not in session:
            return jsonify({"error": "No has iniciado sesión"}), 401

        datos = request.get_json() or {}
        password_actual = datos.get("passwordActual") or ""
        nueva_password = datos.get("nuevaPassword") or ""
        confirm_password = datos.get("confirmPassword") or ""

        if not password_actual or not nueva_password or not confirm_password:
            return jsonify({"error": "Completa tu contraseña actual y la nueva contraseña"}), 400

        if nueva_password != confirm_password:
            return jsonify({"error": "La nueva contraseña y su confirmación no coinciden"}), 400

        pwd_ok, pwd_err = validar_password(nueva_password)
        if not pwd_ok:
            return jsonify({"error": pwd_err}), 400

        with get_connection() as conn:
            with conn.cursor() as cursor:
                cursor.execute(
                    "SELECT PasswordHash FROM Usuario WHERE IdUsuario = %s",
                    (session['user_id'],)
                )
                fila = cursor.fetchone()
                if not fila:
                    return jsonify({"error": "Usuario no encontrado"}), 404

                hash_actual = fila[0]
                if not check_password_hash(hash_actual, password_actual):
                    return jsonify({"error": "La contraseña actual es incorrecta"}), 400

                if check_password_hash(hash_actual, nueva_password):
                    return jsonify({"error": "La nueva contraseña debe ser diferente a la actual"}), 400

                nuevo_hash = hash_password_seguro(nueva_password)
                cursor.execute(
                    "UPDATE Usuario SET PasswordHash = %s WHERE IdUsuario = %s",
                    (nuevo_hash, session['user_id'])
                )
            conn.commit()

        return jsonify({"mensaje": "Contraseña actualizada correctamente"}), 200

    except PoolTimeoutError:
        raise
    except Exception:
        print("ERROR EN /api/cambiar-contrasena:")
        print(traceback.format_exc())
        return jsonify({"error": "Error interno del servidor"}), 500


# ===========================================================
# PREFERENCIAS DE PRIVACIDAD E IA (RF-68)
# ===========================================================

@app.route("/api/preferencias-ia", methods=["POST"])
def actualizar_preferencias_ia():
    try:
        if 'user_id' not in session:
            return jsonify({"error": "No has iniciado sesión"}), 401

        datos = request.get_json() or {}
        preferencias = normalizar_preferencias_ia(datos)

        with get_connection() as conn:
            with conn.cursor() as cursor:
                _asegurar_esquema_perfil(conn, cursor)
                cursor.execute(
                    "UPDATE Usuario SET PreferenciasIA = %s WHERE IdUsuario = %s",
                    (json.dumps(preferencias), session['user_id'])
                )
            conn.commit()

        return jsonify({
            "mensaje": "Preferencias de IA y privacidad guardadas",
            "preferenciasIA": preferencias,
        }), 200

    except PoolTimeoutError:
        raise
    except Exception:
        print("ERROR EN /api/preferencias-ia:")
        print(traceback.format_exc())
        return jsonify({"error": "Error interno del servidor"}), 500


# ===========================================================
# PORTABILIDAD DE DATOS PERSONALES EN JSON O PDF (RF-69)
# ===========================================================

@app.route("/api/exportar-datos", methods=["GET"])
@limiter.limit("5 per minute")
def exportar_datos_personales():
    try:
        if 'user_id' not in session:
            return jsonify({"error": "No hay sesión activa"}), 401

        formato = (request.args.get("formato") or "json").strip().lower()
        if formato not in ("json", "pdf"):
            return jsonify({"error": "Formato inválido. Usa 'json' o 'pdf'"}), 400

        with get_connection() as conn:
            with conn.cursor() as cursor:
                _asegurar_columna_trato_preferido(conn, cursor)
                _asegurar_esquema_perfil(conn, cursor)
                _asegurar_esquema_diario(conn, cursor)

                cursor.execute(
                    """SELECT Nombre, Apellidos, Correo, Etapa, FechaRegistro,
                              COALESCE(TratoPreferido, 'femenino'), FechaNacimiento, PreferenciasIA
                       FROM Usuario WHERE IdUsuario = %s""",
                    (session['user_id'],)
                )
                u = cursor.fetchone()
                if not u:
                    return jsonify({"error": "Usuario no encontrado"}), 404

                nombre, apellidos, correo, etapa, fecha_reg, trato, fecha_nac, prefs_ia_raw = u
                cursor.execute(
                    "SELECT DNIPaciente, Telefono, Direccion, Edad FROM Paciente WHERE IdUsuario = %s",
                    (session['user_id'],)
                )
                p = cursor.fetchone()
                dni_paciente = p[0] if p else None

                registros_diario = (
                    _consultar_registros_diario(cursor, dni_paciente, limit=200)
                    if dni_paciente else []
                )

        try:
            citas = especialistas_service.obtener_citas_usuario(session['user_id'])
        except Exception:
            citas = []

        try:
            sub_info = obtener_suscripcion_usuario(session['user_id'])
        except Exception:
            sub_info = {"plan": "free", "estado": "free", "diasRestantes": 0}

        exportado_en = datetime.datetime.now(datetime.timezone.utc).isoformat()
        paquete = {
            "plataforma": "NeuroPausa",
            "exportadoEn": exportado_en,
            "cuenta": {
                "nombre": nombre or "",
                "apellidos": apellidos or "",
                "correo": correo or "",
                "dni": dni_paciente,
                "telefono": (p[1] if p else "") or "",
                "direccion": (p[2] if p else "") or "",
                "edad": p[3] if p else None,
                "fechaNacimiento": fecha_nac.isoformat() if isinstance(fecha_nac, (datetime.date, datetime.datetime)) else (str(fecha_nac) if fecha_nac else ""),
                "etapa": etapa or "No definida",
                "tratoPreferido": _normalizar_trato(trato),
                "miembroDesde": formatear_mes_anio_es(fecha_reg),
            },
            "suscripcion": {
                "plan": sub_info.get("plan", "free"),
                "planNombre": formatear_nombre_plan(sub_info.get("plan"), sub_info.get("estado")),
                "estado": sub_info.get("estado", "free"),
                "diasRestantes": sub_info.get("diasRestantes", 0),
            },
            "preferenciasIA": normalizar_preferencias_ia(prefs_ia_raw),
            "diarioSintomas": registros_diario,
            "citas": citas,
        }

        fecha_archivo = hoy_lima().isoformat()
        if formato == "pdf":
            pdf_bytes = generar_pdf_portabilidad(paquete)
            return Response(
                pdf_bytes,
                status=200,
                mimetype="application/pdf",
                headers={
                    "Content-Disposition": f'attachment; filename="neuropausa-mis-datos-{fecha_archivo}.pdf"',
                    "Cache-Control": "no-store",
                },
            )

        json_bytes = json.dumps(paquete, ensure_ascii=False, indent=2).encode("utf-8")
        return Response(
            json_bytes,
            status=200,
            mimetype="application/json; charset=utf-8",
            headers={
                "Content-Disposition": f'attachment; filename="neuropausa-mis-datos-{fecha_archivo}.json"',
                "Cache-Control": "no-store",
            },
        )

    except PoolTimeoutError:
        raise
    except Exception:
        print("ERROR EN /api/exportar-datos:")
        print(traceback.format_exc())
        return jsonify({"error": "Error interno del servidor"}), 500


# ===========================================================
# ELIMINACIÓN DEFINITIVA DE CUENTA Y DATOS (RF-70)
# ===========================================================

@app.route("/api/eliminar-cuenta", methods=["POST"])
@limiter.limit("5 per minute")
def eliminar_cuenta():
    try:
        if 'user_id' not in session:
            return jsonify({"error": "No has iniciado sesión"}), 401

        datos = request.get_json() or {}
        password = datos.get("password") or ""
        confirmacion_texto = (datos.get("confirmacionTexto") or "").strip().upper()
        confirmado = bool(datos.get("confirmado"))

        # Doble confirmación de seguridad (RF-70)
        if not confirmado or confirmacion_texto != "ELIMINAR":
            return jsonify({
                "error": "Debes confirmar la acción marcando la casilla y escribiendo exactamente ELIMINAR"
            }), 400

        if not password:
            return jsonify({"error": "Ingresa tu contraseña actual para confirmar la eliminación"}), 400

        user_id = session['user_id']

        with get_connection() as conn:
            with conn.cursor() as cursor:
                cursor.execute(
                    "SELECT PasswordHash, Correo FROM Usuario WHERE IdUsuario = %s",
                    (user_id,)
                )
                u = cursor.fetchone()
                if not u:
                    return jsonify({"error": "Usuario no encontrado"}), 404

                if not check_password_hash(u[0], password):
                    return jsonify({"error": "La contraseña ingresada es incorrecta"}), 401
                correo_eliminado = u[1]

                cursor.execute("SELECT DNIPaciente FROM Paciente WHERE IdUsuario = %s", (user_id,))
                p = cursor.fetchone()
                dni_paciente = p[0] if p else None

                if dni_paciente:
                    cursor.execute(
                        """DELETE FROM DetalleDiarioSintoma
                           WHERE IdDiario IN (SELECT IdDiario FROM DiarioSintoma WHERE DNIPaciente = %s)""",
                        (dni_paciente,)
                    )
                    cursor.execute("DELETE FROM DiarioSintoma WHERE DNIPaciente = %s", (dni_paciente,))

                    # Tablas opcionales protegidas con SAVEPOINT (sentencias SQL estáticas parametrizadas - RNF-07)
                    for sql_opt in (
                        "DELETE FROM MicroHabitoDiario WHERE DNIPaciente = %s",
                        "DELETE FROM Cita WHERE DNIPaciente = %s",
                    ):
                        cursor.execute("SAVEPOINT sp_del_opt")
                        try:
                            cursor.execute(sql_opt, (dni_paciente,))
                            cursor.execute("RELEASE SAVEPOINT sp_del_opt")
                        except Exception:
                            cursor.execute("ROLLBACK TO SAVEPOINT sp_del_opt")

                    cursor.execute("DELETE FROM Paciente WHERE IdUsuario = %s", (user_id,))

                for sql_u in (
                    "DELETE FROM SuscripcionUsuario WHERE IdUsuario = %s",
                    "DELETE FROM SoporteTicket WHERE IdUsuario = %s",
                    "DELETE FROM PreferenciaNotificacion WHERE IdUsuario = %s",
                ):
                    cursor.execute("SAVEPOINT sp_del_u")
                    try:
                        cursor.execute(sql_u, (user_id,))
                        cursor.execute("RELEASE SAVEPOINT sp_del_u")
                    except Exception:
                        cursor.execute("ROLLBACK TO SAVEPOINT sp_del_u")

                cursor.execute("DELETE FROM Usuario WHERE IdUsuario = %s", (user_id,))
            conn.commit()

        salud_service.invalidar_cache(user_id)
        especialistas_service.invalidar_citas_usuario(user_id)
        # RF-84: Auditoría de eliminación definitiva de cuenta
        auditoria_service.registrar_evento(
            tipo_evento="CUENTA_ELIMINADA",
            id_usuario=user_id,
            usuario_correo=correo_eliminado,
            rol_usuario=session.get("rol", "Paciente"),
            entidad="Usuario",
            entidad_id=user_id,
            detalle={"accion": "eliminacion_definitiva_por_usuario"},
            ip_origen=_ip_cliente(),
        )

        session.clear()
        response = jsonify({"mensaje": "Tu cuenta y todos tus datos fueron eliminados definitivamente."})
        response.delete_cookie(
            app.config.get("SESSION_COOKIE_NAME", "session"),
            path=app.config.get("SESSION_COOKIE_PATH", "/"),
            domain=app.config.get("SESSION_COOKIE_DOMAIN"),
            secure=app.config.get("SESSION_COOKIE_SECURE", False),
            httponly=app.config.get("SESSION_COOKIE_HTTPONLY", True),
            samesite=app.config.get("SESSION_COOKIE_SAMESITE", "Lax"),
        )
        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
        return response, 200

    except PoolTimeoutError:
        raise
    except Exception:
        print("ERROR EN /api/eliminar-cuenta:")
        print(traceback.format_exc())
        return jsonify({"error": "Error interno del servidor"}), 500


# ===========================================================
# AYUDA, PREGUNTAS FRECUENTES (FAQ) Y CONTACTO SOPORTE (RF-71)
# ===========================================================

def _enviar_ticket_soporte_safe(ticket_id, nombre_usuaria, correo_usuaria, categoria, asunto, mensaje):
    try:
        destino = (os.getenv("SOPORTE_EMAIL") or os.getenv("BREVO_SENDER_EMAIL") or "neuropausa2@gmail.com").strip()
        html = f"""
        <html><body style="font-family:Arial,sans-serif;background:#F5F0E8;padding:20px;">
        <div style="max-width:600px;margin:0 auto;background:#fff;border-radius:10px;padding:24px;">
            <h2 style="color:#1F3326;margin-top:0;">Nueva consulta de soporte #{ticket_id}</h2>
            <p><strong>Usuaria:</strong> {nombre_usuaria} ({correo_usuaria})</p>
            <p><strong>Categoría:</strong> {categoria}</p>
            <p><strong>Asunto:</strong> {asunto}</p>
            <div style="background:#F7F5F0;padding:14px;border-radius:8px;margin-top:12px;">
                <p style="margin:0;white-space:pre-line;">{mensaje}</p>
            </div>
        </div></body></html>
        """
        _enviar_correo_html(destino, "Equipo NeuroPausa", f"[Soporte #{ticket_id}] {asunto}", html)
    except Exception:
        print(f"WARN al enviar notificación de soporte #{ticket_id}:")
        print(traceback.format_exc())


@app.route("/api/soporte-faq", methods=["GET"])
def soporte_faq():
    return jsonify(FAQ_SOPORTE), 200


@app.route("/api/soporte-contacto", methods=["POST"])
@limiter.limit("5 per minute")
def soporte_contacto():
    try:
        if 'user_id' not in session:
            return jsonify({"error": "No has iniciado sesión"}), 401

        consulta, err = validar_consulta_soporte(request.get_json() or {})
        if err:
            return jsonify({"error": err}), 400

        with get_connection() as conn:
            with conn.cursor() as cursor:
                _asegurar_esquema_perfil(conn, cursor)
                cursor.execute(
                    "SELECT Nombre, Apellidos, Correo FROM Usuario WHERE IdUsuario = %s",
                    (session['user_id'],)
                )
                u = cursor.fetchone()
                if not u:
                    return jsonify({"error": "Usuario no encontrado"}), 404

                nombre_completo = f"{u[0] or ''} {u[1] or ''}".strip() or "Usuaria"
                correo_usuaria = u[2] or ""

                cursor.execute(
                    """INSERT INTO SoporteTicket (IdUsuario, Correo, Categoria, Asunto, Mensaje, Estado)
                       VALUES (%s, %s, %s, %s, %s, 'Recibido')
                       RETURNING IdTicket""",
                    (
                        session['user_id'],
                        correo_usuaria,
                        consulta["categoria"],
                        consulta["asunto"],
                        consulta["mensaje"],
                    )
                )
                ticket_id = cursor.fetchone()[0]
            conn.commit()

        _email_executor.submit(
            _enviar_ticket_soporte_safe,
            ticket_id,
            nombre_completo,
            correo_usuaria,
            consulta["categoria"],
            consulta["asunto"],
            consulta["mensaje"],
        )

        return jsonify({
            "mensaje": "Tu consulta fue enviada al equipo de NeuroPausa. Te responderemos pronto por correo.",
            "ticketId": ticket_id,
            "estado": "Recibido",
        }), 201

    except PoolTimeoutError:
        raise
    except Exception:
        print("ERROR EN /api/soporte-contacto:")
        print(traceback.format_exc())
        return jsonify({"error": "Error interno del servidor"}), 500

# ===========================================================
# ESPECIALIDADES, ESPECIALISTAS, SEDES Y BOOTSTRAP (CON CACHÉ)
# ===========================================================

@app.route("/api/especialistas-bootstrap", methods=["GET"])
def especialistas_bootstrap():
    try:
        if 'user_id' not in session:
            return jsonify({"error": "No hay sesión activa"}), 401
        return jsonify(especialistas_service.obtener_bootstrap(session['user_id'])), 200
    except Exception:
        print("ERROR EN /api/especialistas-bootstrap:")
        print(traceback.format_exc())
        return jsonify({"error": "Error interno del servidor"}), 500


@app.route("/api/especialidades", methods=["GET"])
def especialidades():
    return jsonify(especialistas_service.obtener_especialidades()), 200


@app.route("/api/especialistas", methods=["GET"])
def especialistas():
    id_especialidad = request.args.get("especialidad")
    query = request.args.get("q") or request.args.get("buscar")
    modalidad = request.args.get("modalidad")
    return jsonify(
        especialistas_service.obtener_doctores(
            id_especialidad=id_especialidad,
            query=query,
            modalidad=modalidad,
        )
    ), 200


@app.route("/api/especialistas/<dni_doctor>", methods=["GET"])
def especialista_detalle(dni_doctor):
    try:
        doctor = especialistas_service.obtener_doctor_por_dni(dni_doctor)
        if not doctor:
            return jsonify({"error": "Especialista no encontrado"}), 404
        return jsonify(doctor), 200
    except Exception:
        print("ERROR EN /api/especialistas/<dni>:")
        print(traceback.format_exc())
        return jsonify({"error": "Error interno del servidor"}), 500


@app.route("/api/sedes", methods=["GET"])
def sedes():
    return jsonify(especialistas_service.obtener_sedes()), 200


# ===========================================================
# HORARIOS DISPONIBLES (RF-44, RF-45, RF-46, RF-47, RF-48)
# ===========================================================

@app.route("/api/horarios-disponibles", methods=["GET"])
def horarios_disponibles():
    try:
        if 'user_id' not in session:
            return jsonify({"error": "No hay sesión activa"}), 401

        dni_doctor = (request.args.get("dniDoctor") or "").strip()
        fecha_str = (request.args.get("fecha") or "").strip()
        modalidad = (request.args.get("modalidad") or "Presencial").strip()
        id_sede_raw = (request.args.get("idSede") or "").strip()
        id_sede = int(id_sede_raw) if id_sede_raw.isdigit() else None

        if not dni_doctor or not fecha_str:
            return jsonify({"error": "dniDoctor y fecha son obligatorios"}), 400
        if modalidad not in ("Presencial", "Virtual"):
            return jsonify({"error": "Modalidad inválida"}), 400

        try:
            fecha_obj = datetime.date.fromisoformat(fecha_str)
        except ValueError:
            return jsonify({"error": "Formato de fecha inválido (usa YYYY-MM-DD)"}), 400

        # RF-75: Consultar horarios personalizados y bloqueos configurados por el doctor
        reglas_doc = doctor_repo.obtener_reglas_fecha_para_reserva(
            dni_doctor=dni_doctor,
            fecha=fecha_obj,
            modalidad=modalidad,
            id_sede=id_sede if modalidad == "Presencial" else None,
        )

        with get_connection() as conn:
            with conn.cursor() as cursor:
                especialistas_service._repo._asegurar_esquema_citas(conn, cursor)
                cursor.execute("SELECT DNIPaciente FROM Paciente WHERE IdUsuario = %s", (session['user_id'],))
                pac_row = cursor.fetchone()
                dni_paciente = pac_row[0] if pac_row else None

                cursor.execute(
                    """
                    SELECT FechaHoraCita
                    FROM Cita
                    WHERE DNIDoctor = %s
                      AND FechaHoraCita::date = %s
                      AND COALESCE(Estado, 'Programada') <> 'Cancelada'
                    """,
                    (dni_doctor, fecha_obj),
                )
                ocupados_doctor = {r[0].strftime("%H:%M") for r in cursor.fetchall() if r[0]}

                ocupados_paciente = set()
                if dni_paciente:
                    cursor.execute(
                        """
                        SELECT FechaHoraCita
                        FROM Cita
                        WHERE DNIPaciente = %s
                          AND FechaHoraCita::date = %s
                          AND COALESCE(Estado, 'Programada') <> 'Cancelada'
                        """,
                        (dni_paciente, fecha_obj),
                    )
                    ocupados_paciente = {r[0].strftime("%H:%M") for r in cursor.fetchall() if r[0]}

        bloques = generar_bloques_dia(
            fecha=fecha_obj,
            modalidad=modalidad,
            ocupados_doctor=ocupados_doctor,
            ocupados_paciente=ocupados_paciente,
            bloqueado_doctor=reglas_doc["bloqueado"],
            usa_disponibilidad_doctor=reglas_doc["usaPersonalizado"],
            ventanas_doctor=reglas_doc["ventanas"],
        )
        return jsonify({
            "fecha": fecha_obj.isoformat(),
            "modalidad": modalidad,
            "bloqueado": reglas_doc["bloqueado"],
            "motivoBloqueo": reglas_doc["motivoBloqueo"],
            "bloques": bloques,
        }), 200

    except PoolTimeoutError:
        raise
    except Exception:
        print("ERROR EN /api/horarios-disponibles:")
        print(traceback.format_exc())
        return jsonify({"error": "Error interno del servidor"}), 500


# ===========================================================
# AGENDAR CITA (RF-43..RF-49, RF-54, RF-57)
# ===========================================================

@app.route("/api/agendar-cita", methods=["POST"])
def agendar_cita():
    try:
        if 'user_id' not in session:
            return jsonify({"error": "No has iniciado sesión"}), 401

        datos = request.get_json() or {}
        dni_doctor = (datos.get("dniDoctor") or "").strip()
        modalidad = (datos.get("modalidad") or "").strip()  # "Presencial" | "Virtual"
        id_sede = datos.get("idSede")  # None si es Virtual
        fecha_hora = datos.get("fechaHora")  # ISO string, ej "2026-12-29T09:30:00"

        if not dni_doctor:
            return jsonify({"error": "Selecciona un especialista"}), 400
        if modalidad not in ("Presencial", "Virtual"):
            return jsonify({"error": "Modalidad inválida. Elige Presencial o Virtual"}), 400
        if modalidad == "Presencial" and not id_sede:
            return jsonify({"error": "Selecciona una sede clínica para citas presenciales"}), 400

        # RF-42: Validar que el especialista ofrezca la modalidad seleccionada
        doctor_info = especialistas_service.obtener_doctor_por_dni(dni_doctor)
        if doctor_info:
            if modalidad == "Virtual" and not doctor_info.get("ofreceVirtual", True):
                return jsonify({
                    "error": "Este especialista atiende únicamente de forma presencial en clínica"
                }), 400
            if modalidad == "Presencial" and not doctor_info.get("ofrecePresencial", True):
                return jsonify({
                    "error": "Este especialista atiende únicamente en modalidad virtual"
                }), 400

        # RF-44, RF-45, RF-46: Validar fecha/hora futura en UTC-5, horario laboral y bloque de 30 min
        fecha_hora_local, err_fecha = normalizar_fecha_hora_peru(fecha_hora)
        if err_fecha:
            return jsonify({"error": err_fecha}), 400

        horario_ok, err_horario = validar_horario_cita(fecha_hora_local, modalidad)
        if not horario_ok:
            return jsonify({"error": err_horario}), 400

        # RF-75: Verificar bloqueos de descanso/vacaciones y horarios configurados por el doctor
        sede_int = int(id_sede) if (modalidad == "Presencial" and str(id_sede).isdigit()) else None
        reglas_doc = doctor_repo.obtener_reglas_fecha_para_reserva(
            dni_doctor=dni_doctor,
            fecha=fecha_hora_local.date(),
            modalidad=modalidad,
            id_sede=sede_int,
        )
        if reglas_doc["bloqueado"]:
            return jsonify({
                "error": f"El especialista no atiende en esa fecha ({reglas_doc['motivoBloqueo']}). Por favor elige otro día."
            }), 400
        if reglas_doc["usaPersonalizado"] and not hora_en_ventanas_doctor(fecha_hora_local.time(), reglas_doc["ventanas"]):
            return jsonify({
                "error": "El especialista no tiene disponibilidad configurada en ese horario o sede. Elige un bloque disponible."
            }), 400

        # RNF-13 + RNF-14: Asegurar esquema e índices únicos ANTES de abrir la transacción atómica
        integridad_service.asegurar_indices()
        with get_connection() as conn_prep:
            with conn_prep.cursor() as cur_prep:
                especialistas_service._repo._asegurar_esquema_citas(conn_prep, cur_prep)

        def _tx_agendar():
            with transaccion_atomica(get_connection) as (conn, cursor):
                cursor.execute("SELECT DNIPaciente FROM Paciente WHERE IdUsuario = %s", (session['user_id'],))
                paciente_row = cursor.fetchone()
                if not paciente_row:
                    return None, (jsonify({"error": "Debes completar tu perfil (DNI) antes de agendar una cita"}), 400)
                dni_paciente = paciente_row[0]

                # RNF-14: Bloqueo transaccional por (doctor, fechaHora) contra colisiones en el mismo milisegundo
                adquirir_bloqueo_horario_xact(cursor, dni_doctor, fecha_hora_local)

                # RF-47 + RNF-13: Anti-colisión para el mismo doctor y horario
                cursor.execute(
                    """SELECT 1 FROM Cita
                    WHERE DNIDoctor = %s
                      AND FechaHoraCita = %s
                      AND COALESCE(Estado, 'Programada') <> 'Cancelada'
                    FOR UPDATE""",
                    (dni_doctor, fecha_hora_local),
                )
                if cursor.fetchone():
                    return None, (jsonify({
                        "error": "Este horario acaba de ser ocupado con este especialista. Por favor elige otro bloque disponible.",
                        "conflictType": "doctor",
                    }), 409)

                # RF-48: Anti-colisión para la misma paciente a la misma fecha y hora
                cursor.execute(
                    """SELECT 1 FROM Cita
                    WHERE DNIPaciente = %s
                      AND FechaHoraCita = %s
                      AND COALESCE(Estado, 'Programada') <> 'Cancelada'
                    FOR UPDATE""",
                    (dni_paciente, fecha_hora_local),
                )
                if cursor.fetchone():
                    return None, (jsonify({
                        "error": "Ya tienes otra cita confirmada en esa misma fecha y hora. Elige un horario distinto.",
                        "conflictType": "paciente",
                    }), 409)

                sede_final = id_sede if modalidad == "Presencial" else None
                cursor.execute(
                    """INSERT INTO Cita (DNIPaciente, DNIDoctor, IdSede, FechaHoraCita, TipoCita, Estado)
                    VALUES (%s, %s, %s, %s, %s, 'Confirmada')
                    RETURNING IdCita""",
                    (dni_paciente, dni_doctor, sede_final, fecha_hora_local, modalidad),
                )
                id_cita = cursor.fetchone()[0]
                codigo_reserva = generar_codigo_reserva(id_cita, fecha_hora_local)
                enlace_virtual = generar_enlace_videollamada(codigo_reserva) if modalidad == "Virtual" else None

                cursor.execute(
                    "UPDATE Cita SET CodigoReserva = %s, EnlaceVirtual = %s WHERE IdCita = %s",
                    (codigo_reserva, enlace_virtual, id_cita),
                )

                sede_nombre = ""
                sede_direccion = ""
                if sede_final:
                    cursor.execute("SELECT NombreSede, Direccion FROM Sede WHERE IdSede = %s", (sede_final,))
                    s_row = cursor.fetchone()
                    if s_row:
                        sede_nombre, sede_direccion = s_row[0] or "", s_row[1] or ""

                return {
                    "idCita": id_cita,
                    "codigoReserva": codigo_reserva,
                    "enlaceVirtual": enlace_virtual or "",
                    "sedeNombre": sede_nombre,
                    "sedeDireccion": sede_direccion,
                }, None

        tx_res, resp_err = ejecutar_con_reintento_transaccional(_tx_agendar)
        if resp_err is not None:
            return resp_err

        id_cita = tx_res["idCita"]
        codigo_reserva = tx_res["codigoReserva"]
        enlace_virtual = tx_res["enlaceVirtual"]
        sede_nombre = tx_res["sedeNombre"]
        sede_direccion = tx_res["sedeDireccion"]

        especialistas_service.invalidar_citas_usuario(session['user_id'])
        # RF-59: Correo de confirmación inmediato vía Brevo (asíncrono)
        notificaciones_service.enviar_confirmacion_cita_async(id_cita)
        # RF-84: Auditoría de creación de cita
        auditoria_service.registrar_evento(
            tipo_evento="CITA_CREADA",
            id_usuario=session.get("user_id"),
            rol_usuario=session.get("rol", "Paciente"),
            entidad="Cita",
            entidad_id=id_cita,
            detalle={"dniDoctor": dni_doctor, "modalidad": modalidad, "fechaHora": fecha_hora_local.isoformat()},
            ip_origen=_ip_cliente(),
        )

        comprobante = {
            "idCita": id_cita,
            "codigoReserva": codigo_reserva,
            "doctor": doctor_info["nombre"] if doctor_info else "Especialista NeuroPausa",
            "especialidad": doctor_info["especialidad"] if doctor_info else "Especialista",
            "modalidad": modalidad,
            "fechaHora": fecha_hora_local.isoformat(),
            "sede": sede_nombre,
            "direccionSede": sede_direccion,
            "enlaceVirtual": enlace_virtual or "",
            "estado": "Confirmada",
        }
        return jsonify({
            "mensaje": "Cita agendada correctamente",
            "comprobante": comprobante,
        }), 201

    except PoolTimeoutError:
        raise
    except psycopg2.IntegrityError as ie:
        conflict_type, msg_err = clasificar_error_integridad(ie)
        return jsonify({
            "error": msg_err,
            "conflictType": conflict_type,
        }), 409
    except Exception:
        print("ERROR EN /api/agendar-cita:")
        print(traceback.format_exc())
        return jsonify({"error": "Error interno del servidor"}), 500


@app.route("/api/solicitar-cita-publica", methods=["POST"])
@limiter.limit("10 per minute")
def solicitar_cita_publica():
    """
    Recibe una solicitud de cita desde la página pública cita.html,
    valida modalidad/sede y envía notificación por correo electrónico.
    """
    try:
        datos = request.get_json() or {}
        err_bot = _validar_antibot(datos)
        if err_bot:
            return err_bot
        nombre = (datos.get("nombre") or "").strip()
        edad_raw = datos.get("edad")
        correo = normalizar_correo(datos.get("correo") or "")
        telefono = (datos.get("telefono") or "").strip()
        modalidad = (datos.get("modalidad") or "").strip()
        sede = (datos.get("sede") or "").strip()
        direccion = (datos.get("direccion") or "").strip()[:200]
        fecha_preferida = (datos.get("fechaPreferida") or "").strip()[:30]
        hora_preferida = (datos.get("horaPreferida") or "").strip()[:20]
        motivo = (datos.get("motivo") or "").strip()[:800]

        if len(nombre) < 2:
            return jsonify({"error": "Ingresa tu nombre completo"}), 400
        if not validar_correo(correo):
            return jsonify({"error": "Ingresa un correo electrónico válido"}), 400
        if len(telefono) < 7:
            return jsonify({"error": "Ingresa un teléfono de contacto válido"}), 400

        edad_int = None
        if edad_raw not in (None, ""):
            try:
                edad_int = int(edad_raw)
            except (TypeError, ValueError):
                return jsonify({"error": "Ingresa una edad válida"}), 400
            if edad_int < 18 or edad_int > 100:
                return jsonify({"error": "La edad debe estar entre 18 y 100 años"}), 400

        if modalidad not in ("Virtual", "Presencial"):
            return jsonify({"error": "Selecciona una modalidad válida (Virtual o Presencial)"}), 400
        if modalidad == "Presencial" and not sede:
            return jsonify({"error": "Selecciona una sede en Lima para citas presenciales"}), 400
        if modalidad == "Virtual":
            sede = ""

        solicitud = {
            "nombre": nombre,
            "edad": edad_int,
            "correo": correo,
            "telefono": telefono,
            "modalidad": modalidad,
            "sede": sede,
            "direccion": direccion,
            "fechaPreferida": fecha_preferida,
            "horaPreferida": hora_preferida,
            "motivo": motivo,
        }

        correo_ok, correo_err = notificaciones_service.enviar_confirmacion_solicitud_cita_publica(solicitud)

        try:
            auditoria_service.registrar_evento(
                tipo_evento="CITA_PUBLICA_SOLICITADA",
                id_usuario=session.get("user_id"),
                rol_usuario=session.get("rol", "Visitante"),
                entidad="SolicitudCitaPublica",
                entidad_id=None,
                detalle={
                    "correo": correo,
                    "modalidad": modalidad,
                    "sede": sede or None,
                    "correoEnviado": correo_ok,
                },
                ip_origen=_ip_cliente(),
            )
        except Exception:
            pass

        if not correo_ok:
            return jsonify({
                "mensaje": "Solicitud recibida, pero no pudimos enviar el correo de confirmación en este momento. Nuestro equipo se pondrá en contacto contigo.",
                "correoEnviado": False,
                "detalleCorreo": correo_err,
                "solicitud": solicitud,
            }), 201

        return jsonify({
            "mensaje": f"Solicitud recibida. Hemos enviado la confirmación de tu cita a {correo}.",
            "correoEnviado": True,
            "solicitud": solicitud,
        }), 201

    except Exception:
        print("ERROR EN /api/solicitar-cita-publica:")
        print(traceback.format_exc())
        return jsonify({"error": "No se pudo procesar tu solicitud en este momento"}), 500


# ===========================================================
# MIS CITAS AGENDADAS
# ===========================================================

@app.route("/api/mis-citas", methods=["GET"])
def mis_citas():
    try:
        if 'user_id' not in session:
            return jsonify({"error": "No hay sesión activa"}), 401

        citas = especialistas_service.obtener_citas_usuario(session['user_id'])
        return jsonify(citas), 200

    except Exception:
        print("ERROR EN /api/mis-citas:")
        print(traceback.format_exc())
        return jsonify({"error": "Error interno del servidor"}), 500


# ===========================================================
# REPROGRAMAR CITA (RF-50)
# ===========================================================

@app.route("/api/citas/<int:id_cita>/reprogramar", methods=["PUT"])
def reprogramar_cita(id_cita):
    try:
        if 'user_id' not in session:
            return jsonify({"error": "No has iniciado sesión"}), 401

        datos = request.get_json() or {}
        nueva_fecha_str = datos.get("fechaHora")
        nueva_fecha_local, err_fecha = normalizar_fecha_hora_peru(nueva_fecha_str)
        if err_fecha:
            return jsonify({"error": err_fecha}), 400

        # RNF-13 + RNF-14: Preparar esquema e índices ANTES de iniciar la transacción atómica
        integridad_service.asegurar_indices()
        with get_connection() as conn_prep:
            with conn_prep.cursor() as cur_prep:
                especialistas_service._repo._asegurar_esquema_citas(conn_prep, cur_prep)
                notificaciones_service.asegurar_esquema(conn_prep, cur_prep)

        def _tx_reprogramar():
            with transaccion_atomica(get_connection) as (conn, cursor):
                cursor.execute("SELECT DNIPaciente FROM Paciente WHERE IdUsuario = %s", (session['user_id'],))
                pac_row = cursor.fetchone()
                if not pac_row:
                    return None, (jsonify({"error": "Perfil de paciente no encontrado"}), 404)
                dni_paciente = pac_row[0]

                cursor.execute(
                    """
                    SELECT IdCita, DNIDoctor, FechaHoraCita, TipoCita, Estado, CodigoReserva, IdSede
                    FROM Cita
                    WHERE IdCita = %s AND DNIPaciente = %s
                    FOR UPDATE
                    """,
                    (id_cita, dni_paciente),
                )
                cita_row = cursor.fetchone()
                if not cita_row:
                    return None, (jsonify({"error": "Cita no encontrada"}), 404)

                _, dni_doctor, fecha_actual, modalidad, estado_actual, _, id_sede_actual = cita_row
                puede, err_reprog = puede_reprogramar_cita(fecha_actual, estado_actual)
                if not puede:
                    return None, (jsonify({"error": err_reprog}), 400)

                horario_ok, err_horario = validar_horario_cita(nueva_fecha_local, modalidad or "Presencial")
                if not horario_ok:
                    return None, (jsonify({"error": err_horario}), 400)

                # RF-75: Validar bloqueos y horarios personalizados del doctor al reprogramar
                reglas_doc = doctor_repo.obtener_reglas_fecha_para_reserva(
                    dni_doctor=dni_doctor,
                    fecha=nueva_fecha_local.date(),
                    modalidad=modalidad or "Presencial",
                    id_sede=id_sede_actual if (modalidad or "Presencial") == "Presencial" else None,
                )
                if reglas_doc["bloqueado"]:
                    return None, (jsonify({
                        "error": f"El especialista no atiende en esa fecha ({reglas_doc['motivoBloqueo']}). Elige otro día."
                    }), 400)
                if reglas_doc["usaPersonalizado"] and not hora_en_ventanas_doctor(nueva_fecha_local.time(), reglas_doc["ventanas"]):
                    return None, (jsonify({
                        "error": "El especialista no tiene disponibilidad configurada en ese nuevo horario."
                    }), 400)

                # RNF-14: Bloqueo transaccional sobre el nuevo horario del doctor
                adquirir_bloqueo_horario_xact(cursor, dni_doctor, nueva_fecha_local)

                # RF-47 + RNF-13: Anti-colisión doctor
                cursor.execute(
                    """
                    SELECT 1 FROM Cita
                    WHERE DNIDoctor = %s
                      AND FechaHoraCita = %s
                      AND IdCita <> %s
                      AND COALESCE(Estado, 'Programada') <> 'Cancelada'
                    FOR UPDATE
                    """,
                    (dni_doctor, nueva_fecha_local, id_cita),
                )
                if cursor.fetchone():
                    return None, (jsonify({
                        "error": "El nuevo horario ya fue ocupado con este especialista. Elige otro bloque.",
                        "conflictType": "doctor",
                    }), 409)

                # RF-48: Anti-colisión paciente
                cursor.execute(
                    """
                    SELECT 1 FROM Cita
                    WHERE DNIPaciente = %s
                      AND FechaHoraCita = %s
                      AND IdCita <> %s
                      AND COALESCE(Estado, 'Programada') <> 'Cancelada'
                    FOR UPDATE
                    """,
                    (dni_paciente, nueva_fecha_local, id_cita),
                )
                if cursor.fetchone():
                    return None, (jsonify({
                        "error": "Ya tienes otra cita en ese nuevo horario. Elige un bloque distinto.",
                        "conflictType": "paciente",
                    }), 409)

                cursor.execute(
                    """
                    UPDATE Cita
                    SET FechaHoraCita = %s,
                        Estado = 'Confirmada',
                        recordatorio_24h_enviado = FALSE,
                        recordatorio_1h_enviado = FALSE
                    WHERE IdCita = %s AND DNIPaciente = %s
                    """,
                    (nueva_fecha_local, id_cita, dni_paciente),
                )
                return fecha_actual, None

        fecha_actual, resp_err = ejecutar_con_reintento_transaccional(_tx_reprogramar)
        if resp_err is not None:
            return resp_err

        especialistas_service.invalidar_citas_usuario(session['user_id'])
        # RF-62: Aviso por correo al reprogramar la cita
        notificaciones_service.enviar_aviso_reprogramacion_async(id_cita, fecha_actual)
        # RF-84: Auditoría de reprogramación de cita
        auditoria_service.registrar_evento(
            tipo_evento="CITA_REPROGRAMADA",
            id_usuario=session.get("user_id"),
            rol_usuario=session.get("rol", "Paciente"),
            entidad="Cita",
            entidad_id=id_cita,
            detalle={"fechaAnterior": fecha_actual.isoformat() if fecha_actual else "", "fechaNueva": nueva_fecha_local.isoformat()},
            ip_origen=_ip_cliente(),
        )

        return jsonify({
            "mensaje": "Cita reprogramada correctamente",
            "idCita": id_cita,
            "fechaHora": nueva_fecha_local.isoformat(),
        }), 200

    except PoolTimeoutError:
        raise
    except psycopg2.IntegrityError:
        return jsonify({
            "error": "Ese horario acaba de ser ocupado por otra reserva. Elige otro bloque.",
            "conflictType": "doctor",
        }), 409
    except Exception:
        print("ERROR EN PUT /api/citas/reprogramar:")
        print(traceback.format_exc())
        return jsonify({"error": "Error interno del servidor"}), 500


# ===========================================================
# CANCELAR CITA (RF-51 - libera automáticamente el horario)
# ===========================================================

@app.route("/api/citas/<int:id_cita>/cancelar", methods=["POST"])
def cancelar_cita(id_cita):
    try:
        if 'user_id' not in session:
            return jsonify({"error": "No has iniciado sesión"}), 401

        datos_cancel = request.get_json(silent=True) or {}
        motivo_cancel = (datos_cancel.get("motivo") or "").strip()

        # RNF-14: Preparar esquema fuera de la transacción atómica de cancelación
        with get_connection() as conn_prep:
            with conn_prep.cursor() as cur_prep:
                especialistas_service._repo._asegurar_esquema_citas(conn_prep, cur_prep)

        def _tx_cancelar():
            with transaccion_atomica(get_connection) as (conn, cursor):
                cursor.execute("SELECT DNIPaciente FROM Paciente WHERE IdUsuario = %s", (session['user_id'],))
                pac_row = cursor.fetchone()
                if not pac_row:
                    return jsonify({"error": "Perfil no encontrado"}), 404
                dni_paciente = pac_row[0]

                cursor.execute(
                    """
                    SELECT IdCita, Estado
                    FROM Cita
                    WHERE IdCita = %s AND DNIPaciente = %s
                    FOR UPDATE
                    """,
                    (id_cita, dni_paciente),
                )
                cita_row = cursor.fetchone()
                if not cita_row:
                    return jsonify({"error": "Cita no encontrada"}), 404

                estado_actual = (cita_row[1] or "Programada").strip()
                if estado_actual == "Cancelada":
                    return jsonify({"error": "Esta cita ya fue cancelada"}), 400
                if estado_actual == "Realizada":
                    return jsonify({"error": "No puedes cancelar una cita que ya fue realizada"}), 400

                cursor.execute(
                    "UPDATE Cita SET Estado = 'Cancelada' WHERE IdCita = %s AND DNIPaciente = %s",
                    (id_cita, dni_paciente),
                )
            return None

        resp_err = ejecutar_con_reintento_transaccional(_tx_cancelar)
        if resp_err is not None:
            return resp_err

        especialistas_service.invalidar_citas_usuario(session['user_id'])
        # RF-62: Aviso por correo al cancelar la cita
        notificaciones_service.enviar_aviso_cancelacion_async(id_cita, motivo_cancel)
        # RF-84: Auditoría de cancelación de cita
        auditoria_service.registrar_evento(
            tipo_evento="CITA_CANCELADA",
            id_usuario=session.get("user_id"),
            rol_usuario=session.get("rol", "Paciente"),
            entidad="Cita",
            entidad_id=id_cita,
            detalle={"motivo": motivo_cancel},
            ip_origen=_ip_cliente(),
        )

        return jsonify({
            "mensaje": "Cita cancelada correctamente. El horario quedó liberado.",
            "idCita": id_cita,
            "estado": "Cancelada",
        }), 200

    except PoolTimeoutError:
        raise
    except Exception:
        print("ERROR EN POST /api/citas/cancelar:")
        print(traceback.format_exc())
        return jsonify({"error": "Error interno del servidor"}), 500


# ===========================================================
# NOTIFICACIONES Y RECORDATORIOS (RF-60, RF-61, RF-63, RF-64)
# ===========================================================

@app.route("/api/notificaciones/preferencias", methods=["GET"])
def obtener_preferencias_notificaciones():
    try:
        if 'user_id' not in session:
            return jsonify({"error": "No hay sesión activa"}), 401
        prefs = notificaciones_service.obtener_preferencias(session['user_id'])
        return jsonify(prefs), 200
    except PoolTimeoutError:
        raise
    except Exception:
        print("ERROR EN GET /api/notificaciones/preferencias:")
        print(traceback.format_exc())
        return jsonify({"error": "Error interno del servidor"}), 500


@app.route("/api/notificaciones/preferencias", methods=["POST"])
def guardar_preferencias_notificaciones():
    try:
        if 'user_id' not in session:
            return jsonify({"error": "No has iniciado sesión"}), 401

        datos = request.get_json() or {}
        prefs = notificaciones_service.actualizar_preferencias(
            user_id=session['user_id'],
            notif_citas=bool(datos.get("notifCitas", True)),
            notif_diario=bool(datos.get("notifDiario", True)),
            notif_consejos=bool(datos.get("notifConsejos", True)),
        )
        return jsonify({
            "mensaje": "Preferencias de notificaciones guardadas",
            "preferencias": prefs,
        }), 200
    except PoolTimeoutError:
        raise
    except Exception:
        print("ERROR EN POST /api/notificaciones/preferencias:")
        print(traceback.format_exc())
        return jsonify({"error": "Error interno del servidor"}), 500


@app.route("/api/notificaciones/procesar-recordatorios", methods=["POST"])
def procesar_recordatorios_api():
    try:
        cron_secret = (os.getenv("CRON_SECRET") or "").strip()
        header_secret = (request.headers.get("X-Cron-Secret") or request.args.get("secret") or "").strip()
        autorizado_cron = bool(cron_secret and header_secret == cron_secret)
        if 'user_id' not in session and not autorizado_cron:
            return jsonify({"error": "No autorizado"}), 401

        resultado = notificaciones_service.procesar_recordatorios_pendientes()
        return jsonify({"mensaje": "Barrido de recordatorios completado", **resultado}), 200
    except PoolTimeoutError:
        raise
    except Exception:
        print("ERROR EN POST /api/notificaciones/procesar-recordatorios:")
        print(traceback.format_exc())
        return jsonify({"error": "Error interno del servidor"}), 500


# ===========================================================
# PRIVACIDAD: CONSENTIMIENTO PARA COMPARTIR DIARIO (RF-85)
# ===========================================================

@app.route("/api/privacidad/consentimiento", methods=["GET"])
def obtener_consentimiento_privacidad():
    try:
        if 'user_id' not in session:
            return jsonify({"error": "No hay sesión activa"}), 401
        data = auditoria_service.obtener_consentimiento(session['user_id'])
        return jsonify(data), 200
    except PoolTimeoutError:
        raise
    except Exception:
        print("ERROR EN GET /api/privacidad/consentimiento:")
        print(traceback.format_exc())
        return jsonify({"error": "Error interno del servidor"}), 500


@app.route("/api/privacidad/consentimiento", methods=["POST"])
def actualizar_consentimiento_privacidad():
    try:
        if 'user_id' not in session:
            return jsonify({"error": "No has iniciado sesión"}), 401

        datos = request.get_json() or {}
        if "compartirDiario" not in datos:
            return jsonify({"error": "Debes indicar el estado del consentimiento (compartirDiario)"}), 400

        compartir = bool(datos.get("compartirDiario"))
        ip_origen = request.headers.get("X-Forwarded-For", request.remote_addr or "")
        resultado = auditoria_service.actualizar_consentimiento(
            user_id=session['user_id'],
            compartir_diario=compartir,
            ip_origen=ip_origen.split(",")[0].strip(),
        )
        try:
            doctor_repo.actualizar_consentimiento_diario_usuario(session['user_id'], compartir)
        except Exception:
            pass
        mensaje = (
            "Has autorizado compartir tu Diario de síntomas con tus especialistas."
            if compartir else
            "Has revocado el acceso de tus especialistas a tu Diario de síntomas."
        )
        return jsonify({"mensaje": mensaje, **resultado}), 200
    except PoolTimeoutError:
        raise
    except Exception:
        print("ERROR EN POST /api/privacidad/consentimiento:")
        print(traceback.format_exc())
        return jsonify({"error": "Error interno del servidor"}), 500


# ===========================================================
# DESCARGAR ARCHIVO .ICS (RF-55)
# ===========================================================

@app.route("/api/citas/<int:id_cita>/ics", methods=["GET"])
def descargar_cita_ics(id_cita):
    try:
        if 'user_id' not in session:
            return jsonify({"error": "No has iniciado sesión"}), 401

        citas = especialistas_service.obtener_citas_usuario(session['user_id'])
        cita = next((c for c in citas if int(c.get("idCita", -1)) == id_cita), None)
        if not cita:
            return jsonify({"error": "Cita no encontrada"}), 404

        fecha_dt, err = normalizar_fecha_hora_peru(cita.get("fechaHora"))
        if err or not fecha_dt:
            return jsonify({"error": "Fecha de cita inválida"}), 400

        ics_content = generar_contenido_ics(
            id_cita=id_cita,
            codigo_reserva=cita.get("codigoReserva") or f"NP-{id_cita:04d}",
            doctor=cita.get("doctor") or "Especialista NeuroPausa",
            especialidad=cita.get("especialidad") or "Especialista",
            modalidad=cita.get("modalidad") or "Presencial",
            fecha_hora=fecha_dt,
            sede=cita.get("sede") or "",
            direccion_sede=cita.get("direccionSede") or "",
            enlace_virtual=cita.get("enlaceVirtual") or "",
        )
        from flask import Response
        filename = f"cita-neuropausa-{cita.get('codigoReserva', id_cita)}.ics"
        return Response(
            ics_content,
            mimetype="text/calendar; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )
    except Exception:
        print("ERROR EN GET /api/citas/ics:")
        print(traceback.format_exc())
        return jsonify({"error": "Error interno del servidor"}), 500


# ===========================================================
# VALORACIÓN / RESEÑA PRIVADA DE CITA REALIZADA (RF-58)
# ===========================================================

@app.route("/api/citas/<int:id_cita>/resena", methods=["POST"])
def guardar_resena_cita(id_cita):
    try:
        if 'user_id' not in session:
            return jsonify({"error": "No has iniciado sesión"}), 401

        datos = request.get_json() or {}
        try:
            calificacion = int(datos.get("calificacion"))
        except (TypeError, ValueError):
            return jsonify({"error": "Selecciona una calificación entre 1 y 5 estrellas"}), 400

        if calificacion < 1 or calificacion > 5:
            return jsonify({"error": "La calificación debe estar entre 1 y 5 estrellas"}), 400

        resena = (datos.get("resena") or "").strip()
        if len(resena) > 500:
            return jsonify({"error": "La reseña privada no puede superar los 500 caracteres"}), 400

        with get_connection() as conn:
            with conn.cursor() as cursor:
                especialistas_service._repo._asegurar_esquema_citas(conn, cursor)
                cursor.execute("SELECT DNIPaciente FROM Paciente WHERE IdUsuario = %s", (session['user_id'],))
                pac_row = cursor.fetchone()
                if not pac_row:
                    return jsonify({"error": "Perfil no encontrado"}), 404
                dni_paciente = pac_row[0]

                cursor.execute(
                    "SELECT IdCita, Estado, FechaHoraCita FROM Cita WHERE IdCita = %s AND DNIPaciente = %s",
                    (id_cita, dni_paciente),
                )
                cita_row = cursor.fetchone()
                if not cita_row:
                    return jsonify({"error": "Cita no encontrada"}), 404

                estado_actual = (cita_row[1] or "").strip()
                fecha_cita = cita_row[2]
                ahora = ahora_peru()
                finalizada = estado_actual == "Realizada" or (
                    estado_actual in ("Programada", "Confirmada")
                    and fecha_cita is not None
                    and (fecha_cita + datetime.timedelta(minutes=30)) <= ahora
                )
                if not finalizada:
                    return jsonify({"error": "Solo puedes valorar citas marcadas como Realizadas"}), 400

                cursor.execute(
                    """
                    UPDATE Cita
                    SET Estado = 'Realizada', Calificacion = %s, ResenaPrivada = %s
                    WHERE IdCita = %s AND DNIPaciente = %s
                    """,
                    (calificacion, resena, id_cita, dni_paciente),
                )
            conn.commit()
        especialistas_service.invalidar_citas_usuario(session['user_id'])

        return jsonify({
            "mensaje": "Gracias por compartir tu valoración privada.",
            "idCita": id_cita,
            "calificacion": calificacion,
            "resenaPrivada": resena,
        }), 200

    except PoolTimeoutError:
        raise
    except Exception:
        print("ERROR EN POST /api/citas/resena:")
        print(traceback.format_exc())
        return jsonify({"error": "Error interno del servidor"}), 500

# ===========================================================
# RESUMEN PARA EL DASHBOARD (Inicio: RF-11, RF-12, RF-13, RF-15, RF-16)
# ===========================================================

@app.route("/api/resumen-inicio", methods=["GET"])
def resumen_inicio():
    try:
        if 'user_id' not in session:
            return jsonify({"error": "No hay sesión activa"}), 401

        with get_connection() as conn:
            with conn.cursor() as cursor:
                cursor.execute("SELECT DNIPaciente FROM Paciente WHERE IdUsuario = %s", (session['user_id'],))
                p = cursor.fetchone()

                if not p:
                    return jsonify({
                        "racha": 0,
                        "registroHoy": False,
                        "totalRegistrosDiario": 0,
                        "sintomaFrecuente": "Sin registros aún",
                        "sintomaPeriodo": None,
                        "sintomaFrecuenteSemana": None,
                        "sintomaFrecuenteMes": None,
                        "proximoChequeo": None,
                        "proximasCitas": [],
                    }), 200

                dni_paciente = p[0]

                # RF-11: Racha actual de días consecutivos activos
                cursor.execute(
                    """SELECT DISTINCT FechaRegistro::date AS Fecha
                    FROM DiarioSintoma WHERE DNIPaciente = %s
                    ORDER BY Fecha DESC""",
                    (dni_paciente,)
                )
                fechas = [f[0] for f in cursor.fetchall()]
                racha, registro_hoy = _calcular_racha_actual(fechas)

                cursor.execute(
                    "SELECT COUNT(*) FROM DiarioSintoma WHERE DNIPaciente = %s",
                    (dni_paciente,)
                )
                total_registros_diario = int(cursor.fetchone()[0] or 0)

                # RF-12: Síntoma más frecuente de la semana (últimos 7 días)
                cursor.execute(
                    """
                    SELECT c.NombreSintoma, COUNT(DISTINCT dd.IdDiario) AS Cantidad
                    FROM DetalleDiarioSintoma dd
                    JOIN CatlogoSintoma c ON c.IdCatSintoma = dd.IdCatSintoma
                    JOIN DiarioSintoma d ON d.IdDiario = dd.IdDiario
                    WHERE d.DNIPaciente = %s
                      AND d.FechaRegistro::date >= ((NOW() AT TIME ZONE 'America/Lima')::date - INTERVAL '6 days')
                    GROUP BY c.NombreSintoma
                    ORDER BY Cantidad DESC, c.NombreSintoma ASC
                    LIMIT 1
                    """,
                    (dni_paciente,)
                )
                fila_semana = cursor.fetchone()
                sintoma_semana = (
                    {"nombre": fila_semana[0], "cantidad": int(fila_semana[1])}
                    if fila_semana else None
                )

                # RF-12: Síntoma más frecuente del mes (últimos 30 días)
                cursor.execute(
                    """
                    SELECT c.NombreSintoma, COUNT(DISTINCT dd.IdDiario) AS Cantidad
                    FROM DetalleDiarioSintoma dd
                    JOIN CatlogoSintoma c ON c.IdCatSintoma = dd.IdCatSintoma
                    JOIN DiarioSintoma d ON d.IdDiario = dd.IdDiario
                    WHERE d.DNIPaciente = %s
                      AND d.FechaRegistro::date >= ((NOW() AT TIME ZONE 'America/Lima')::date - INTERVAL '29 days')
                    GROUP BY c.NombreSintoma
                    ORDER BY Cantidad DESC, c.NombreSintoma ASC
                    LIMIT 1
                    """,
                    (dni_paciente,)
                )
                fila_mes = cursor.fetchone()
                sintoma_mes = (
                    {"nombre": fila_mes[0], "cantidad": int(fila_mes[1])}
                    if fila_mes else None
                )

                if sintoma_semana:
                    sintoma_frecuente = sintoma_semana["nombre"]
                    sintoma_periodo = "semana"
                elif sintoma_mes:
                    sintoma_frecuente = sintoma_mes["nombre"]
                    sintoma_periodo = "mes"
                else:
                    sintoma_frecuente = "Sin registros aún"
                    sintoma_periodo = None

                # RF-13 & RF-15: Próximas citas futuras confirmadas ordenadas estrictamente por cercanía (ASC)
                cursor.execute(
                    """
                    SELECT
                        c.FechaHoraCita,
                        c.TipoCita,
                        COALESCE(c.Estado, 'Programada') AS Estado,
                        d.Nombre,
                        d.Apellidos,
                        (
                            SELECT STRING_AGG(e.Nombre, ', ')
                            FROM DoctorEspecialidad de
                            JOIN EspecialidadMedica e ON e.IdEspecialidad = de.IdEspecialidad
                            WHERE de.DNIDoctor = d.DNIDoctor
                        ) AS Especialidad,
                        s.NombreSede,
                        s.Direccion
                    FROM Cita c
                    JOIN Doctor d ON d.DNIDoctor = c.DNIDoctor
                    LEFT JOIN Sede s ON s.IdSede = c.IdSede
                    WHERE c.DNIPaciente = %s
                      AND c.FechaHoraCita >= (NOW() AT TIME ZONE 'America/Lima')
                      AND COALESCE(c.Estado, 'Programada') NOT IN ('Cancelada', 'Completada')
                    ORDER BY c.FechaHoraCita ASC
                    LIMIT 3
                    """,
                    (dni_paciente,)
                )
                filas_citas = cursor.fetchall()
                nombres_masculinos = {
                    "jorge", "ricardo", "carlos", "luis", "miguel", "diego",
                    "andrés", "andres", "josé", "jose", "fernando", "daniel", "alejandro",
                }
                proximas_citas = []
                for fc in filas_citas:
                    if not fc[0]:
                        continue
                    prefijo = "Dr." if (fc[3] or "").strip().lower() in nombres_masculinos else "Dra."
                    modalidad_raw = (fc[1] or "Presencial").strip()
                    modalidad = "Virtual" if modalidad_raw.lower() == "virtual" else "Presencial"
                    proximas_citas.append({
                        "fechaHora": fc[0].isoformat(),
                        "modalidad": modalidad,
                        "estado": fc[2] or "Programada",
                        "doctor": f"{prefijo} {fc[3] or ''} {fc[4] or ''}".strip(),
                        "especialidad": fc[5] or "Especialista",
                        "sede": fc[6] or "",
                        "direccionSede": fc[7] or "",
                    })

                proximo_chequeo = proximas_citas[0] if proximas_citas else None

        return jsonify({
            "racha": racha,
            "registroHoy": registro_hoy,
            "totalRegistrosDiario": total_registros_diario,
            "sintomaFrecuente": sintoma_frecuente,
            "sintomaPeriodo": sintoma_periodo,
            "sintomaFrecuenteSemana": sintoma_semana,
            "sintomaFrecuenteMes": sintoma_mes,
            "proximoChequeo": proximo_chequeo,
            "proximasCitas": proximas_citas,
        }), 200

    except PoolTimeoutError:
        raise
    except Exception:
        print("ERROR EN /api/resumen-inicio:")
        print(traceback.format_exc())
        return jsonify({"error": "Error interno del servidor"}), 500






    
# ===========================================================
# PASARELA DE PAGOS - STRIPE CHECKOUT Y SUSCRIPCIONES EN BD
# ===========================================================

_SUSCRIPCION_TABLA_LISTA = False

DURACION_PLANES_DIAS = {
    "mensual": 30,
    "anual": 365,
}


def _asegurar_tabla_suscripciones(conn, cursor):
    global _SUSCRIPCION_TABLA_LISTA
    if _SUSCRIPCION_TABLA_LISTA:
        return
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS SuscripcionUsuario (
            IdUsuario INTEGER PRIMARY KEY REFERENCES Usuario(IdUsuario) ON DELETE CASCADE,
            Plan VARCHAR(20) NOT NULL DEFAULT 'free',
            Estado VARCHAR(20) NOT NULL DEFAULT 'activa',
            FechaInicio TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            FechaFin TIMESTAMPTZ,
            StripeSubscriptionId TEXT,
            StripeSessionId TEXT,
            ActualizadoEn TIMESTAMPTZ NOT NULL DEFAULT NOW()
        )
    """)
    conn.commit()
    _SUSCRIPCION_TABLA_LISTA = True


def guardar_suscripcion_usuario(id_usuario, plan, stripe_subscription_id=None, stripe_session_id=None):
    dias = DURACION_PLANES_DIAS.get(plan, 30)
    ahora = datetime.datetime.now(datetime.timezone.utc)
    fecha_fin = ahora + datetime.timedelta(days=dias)

    with get_connection() as conn:
        with conn.cursor() as cursor:
            _asegurar_tabla_suscripciones(conn, cursor)
            cursor.execute(
                """
                INSERT INTO SuscripcionUsuario
                    (IdUsuario, Plan, Estado, FechaInicio, FechaFin, StripeSubscriptionId, StripeSessionId, ActualizadoEn)
                VALUES (%s, %s, 'activa', %s, %s, %s, %s, %s)
                ON CONFLICT (IdUsuario) DO UPDATE SET
                    Plan = EXCLUDED.Plan,
                    Estado = 'activa',
                    FechaInicio = EXCLUDED.FechaInicio,
                    FechaFin = EXCLUDED.FechaFin,
                    StripeSubscriptionId = COALESCE(EXCLUDED.StripeSubscriptionId, SuscripcionUsuario.StripeSubscriptionId),
                    StripeSessionId = COALESCE(EXCLUDED.StripeSessionId, SuscripcionUsuario.StripeSessionId),
                    ActualizadoEn = EXCLUDED.ActualizadoEn
                """,
                (id_usuario, plan, ahora, fecha_fin, stripe_subscription_id, stripe_session_id, ahora)
            )
        conn.commit()

    return {
        "plan": plan,
        "estado": "activa",
        "fechaInicio": ahora.isoformat(),
        "fechaFin": fecha_fin.isoformat(),
        "diasRestantes": dias,
    }


stripe_payment_repo = StripePaymentRepository(lambda: get_connection())
stripe_payment_service = StripePaymentService(
    repository=stripe_payment_repo,
    guardar_suscripcion_fn=guardar_suscripcion_usuario,
)


def obtener_suscripcion_usuario(id_usuario):
    with get_connection() as conn:
        with conn.cursor() as cursor:
            _asegurar_tabla_suscripciones(conn, cursor)
            cursor.execute(
                """
                SELECT Plan, Estado, FechaInicio, FechaFin, StripeSubscriptionId
                FROM SuscripcionUsuario
                WHERE IdUsuario = %s
                """,
                (id_usuario,)
            )
            fila = cursor.fetchone()

            if not fila:
                return {
                    "plan": "free",
                    "estado": "free",
                    "fechaInicio": None,
                    "fechaFin": None,
                    "diasRestantes": 0,
                    "stripeSubscriptionId": None,
                }

            plan, estado, fecha_inicio, fecha_fin, sub_id = fila
            ahora = datetime.datetime.now(datetime.timezone.utc)

            if plan in DURACION_PLANES_DIAS and estado == "activa":
                if fecha_fin is not None:
                    if fecha_fin.tzinfo is None:
                        fecha_fin = fecha_fin.replace(tzinfo=datetime.timezone.utc)
                    if fecha_fin <= ahora:
                        cursor.execute(
                            """
                            UPDATE SuscripcionUsuario
                            SET Plan = 'free', Estado = 'expirada', ActualizadoEn = NOW()
                            WHERE IdUsuario = %s
                            """,
                            (id_usuario,)
                        )
                        conn.commit()
                        return {
                            "plan": "free",
                            "estado": "expirada",
                            "fechaInicio": fecha_inicio.isoformat() if fecha_inicio else None,
                            "fechaFin": fecha_fin.isoformat(),
                            "diasRestantes": 0,
                            "stripeSubscriptionId": None,
                        }
                    segundos_restantes = (fecha_fin - ahora).total_seconds()
                    dias_restantes = max(1, int((segundos_restantes + 86399) // 86400))
                else:
                    dias_restantes = DURACION_PLANES_DIAS[plan]

                return {
                    "plan": plan,
                    "estado": "activa",
                    "fechaInicio": fecha_inicio.isoformat() if fecha_inicio else None,
                    "fechaFin": fecha_fin.isoformat() if fecha_fin else None,
                    "diasRestantes": dias_restantes,
                    "stripeSubscriptionId": sub_id,
                }

            return {
                "plan": "free",
                "estado": estado or "free",
                "fechaInicio": None,
                "fechaFin": None,
                "diasRestantes": 0,
                "stripeSubscriptionId": None,
            }


def cancelar_suscripcion_usuario(id_usuario):
    sub_id = None
    with get_connection() as conn:
        with conn.cursor() as cursor:
            _asegurar_tabla_suscripciones(conn, cursor)
            cursor.execute(
                "SELECT StripeSubscriptionId FROM SuscripcionUsuario WHERE IdUsuario = %s",
                (id_usuario,)
            )
            fila = cursor.fetchone()
            if fila:
                sub_id = fila[0]
            cursor.execute(
                """
                UPDATE SuscripcionUsuario
                SET Plan = 'free', Estado = 'cancelada', FechaFin = NOW(),
                    StripeSubscriptionId = NULL, ActualizadoEn = NOW()
                WHERE IdUsuario = %s
                """,
                (id_usuario,)
            )
        conn.commit()
    return sub_id

@app.route("/api/crear-sesion-pago", methods=["POST"])
def crear_sesion_pago():
    try:
        if 'user_id' not in session:
            return jsonify({"error": "Debes iniciar sesión para suscribirte."}), 401

        try:
            import stripe
        except ImportError:
            return jsonify({"error": "El paquete 'stripe' aún no está instalado en el servidor."}), 503

        stripe_secret = os.getenv("STRIPE_SECRET_KEY")
        if not stripe_secret:
            return jsonify({
                "error": "Stripe aún no está configurado. Agrega STRIPE_SECRET_KEY en backend/.env para activar los pagos."
            }), 503

        stripe.api_key = stripe_secret
        datos = request.get_json() or {}
        plan = datos.get("plan", "mensual")

        planes_config = {
            "mensual": {
                "nombre": "NeuroPausa Premium (Mensual)",
                "descripcion": "Sugerencias de IA personalizadas, plan semanal y próximo chequeo inteligente",
                "monto_centimos": 990,
                "intervalo": "month",
                "price_id": os.getenv("STRIPE_PRICE_MENSUAL")
            },
            "anual": {
                "nombre": "NeuroPausa Premium (Anual)",
                "descripcion": "Todo lo del plan Premium con facturación anual (ahorra 2 meses)",
                "monto_centimos": 9990,
                "intervalo": "year",
                "price_id": os.getenv("STRIPE_PRICE_ANUAL")
            }
        }

        if plan not in planes_config:
            return jsonify({"error": "Plan no válido"}), 400

        cfg = planes_config[plan]
        dashboard_url = construir_dashboard_url(request.headers.get("Origin"), is_production=IS_PRODUCTION)

        if cfg["price_id"]:
            line_item = {"price": cfg["price_id"], "quantity": 1}
        else:
            line_item = {
                "price_data": {
                    "currency": "pen",
                    "unit_amount": cfg["monto_centimos"],
                    "recurring": {"interval": cfg["intervalo"]},
                    "product_data": {
                        "name": cfg["nombre"],
                        "description": cfg["descripcion"],
                    },
                },
                "quantity": 1,
            }

        checkout_session = stripe.checkout.Session.create(
            mode="subscription",
            line_items=[line_item],
            success_url=f"{dashboard_url}?pago=exito&session_id={{CHECKOUT_SESSION_ID}}",
            cancel_url=f"{dashboard_url}?pago=cancelado",
            metadata={"user_id": str(session["user_id"]), "plan": plan},
        )

        return_token = secrets.token_urlsafe(32)
        return_token_hash = StripePaymentRepository.hash_return_token(return_token)

        # Persistir checkout pendiente + hash de returnToken (un solo uso, nunca en URL)
        try:
            stripe_payment_repo.registrar_pago_pendiente(
                session["user_id"],
                checkout_session.id,
                plan,
                return_token_hash=return_token_hash,
            )
        except Exception:
            print("WARN: No se pudo registrar PagoPendienteStripe (continuando con checkout):")
            print(traceback.format_exc())

        return jsonify({
            "id": checkout_session.id,
            "url": checkout_session.url,
            "returnToken": return_token,
        }), 200

    except Exception as e:
        print("ERROR EN /api/crear-sesion-pago:")
        print(traceback.format_exc())
        return jsonify({"error": "No se pudo iniciar la sesión de pago en este momento."}), 500


@app.route("/api/confirmar-pago-retorno", methods=["POST"])
@limiter.limit("20 per minute")
def confirmar_pago_retorno():
    """
    Confirma el retorno desde Stripe Checkout incluso si el navegador perdió la
    cookie de sesión durante la redirección cross-site.
    - Si hay sesión activa: valida pertenencia directa (IDOR) y actualiza la sesión.
    - Si no hay cookie: valida contra PagoPendienteStripe emitido por este servidor
      y contra la API de Stripe, activa la suscripción en BD y devuelve requiereLogin=True
      sin exponer datos personales.
    """
    try:
        datos = request.get_json(silent=True) or {}
        session_id = (datos.get("sessionId") or datos.get("session_id") or "").strip()
        return_token = (datos.get("returnToken") or "").strip()
        if not session_id:
            return jsonify({"error": "Falta el parámetro sessionId"}), 400

        autenticado = "user_id" in session
        expected_uid = session["user_id"] if autenticado else None

        res, err_msg, code = stripe_payment_service.reconciliar_pago_por_session_id(
            session_id,
            expected_user_id=expected_uid,
            require_pending_record_if_unauth=not autenticado,
        )
        if err_msg:
            return jsonify({"error": err_msg}), code

        sesion_restaurada = False
        if not autenticado and res.get("pagado") and return_token:
            # Restaurar sesión solo si presenta el returnToken criptográfico de un solo uso
            # emitido exclusivamente al navegador que inició este checkout.
            try:
                if stripe_payment_repo.consumir_return_token(session_id, return_token):
                    owner_uid = int(res["ownerUserId"])
                    with get_connection() as conn:
                        with conn.cursor() as cursor:
                            cursor.execute(
                                """
                                SELECT u.IdUsuario, u.Nombre, u.Etapa,
                                       COALESCE(r.NombreRol, 'Paciente') AS NombreRol,
                                       COALESCE(u.Activo, TRUE) AS Activo
                                FROM Usuario u
                                LEFT JOIN Rol r ON r.IdRol = u.IdRol
                                WHERE u.IdUsuario = %s
                                """,
                                (owner_uid,),
                            )
                            u_row = cursor.fetchone()
                    if u_row and u_row[4]:
                        rol_norm = normalizar_rol(u_row[3])
                        session.clear()
                        session.permanent = True
                        session["user_id"] = u_row[0]
                        session["nombre"] = u_row[1]
                        session["etapa"] = u_row[2]
                        session["rol"] = rol_norm
                        session["session_jti"] = secrets.token_urlsafe(16)
                        session["session_iat"] = time.time()
                        session["plan_activo"] = res["plan"]
                        if res.get("stripeSubscriptionId"):
                            session["stripe_subscription_id"] = res["stripeSubscriptionId"]
                        session.modified = True
                        autenticado = True
                        sesion_restaurada = True
            except Exception:
                print("WARN al restaurar sesión con returnToken en /api/confirmar-pago-retorno:")
                print(traceback.format_exc())

        if autenticado and res.get("pagado"):
            session["plan_activo"] = res["plan"]
            if res.get("stripeSubscriptionId"):
                session["stripe_subscription_id"] = res["stripeSubscriptionId"]
            session.modified = True

        return jsonify({
            "pagado": bool(res.get("pagado")),
            "plan": res.get("plan") if res.get("pagado") else "free",
            "fechaInicio": res.get("fechaInicio") if autenticado else None,
            "fechaFin": res.get("fechaFin") if autenticado else None,
            "diasRestantes": res.get("diasRestantes", 0) if autenticado else 0,
            "estado": res.get("estado"),
            "requiereLogin": not autenticado,
            "sesionRestaurada": sesion_restaurada,
        }), 200
    except Exception:
        print("ERROR EN /api/confirmar-pago-retorno:")
        print(traceback.format_exc())
        return jsonify({"error": "No se pudo confirmar el retorno del pago en este momento."}), 500


@app.route("/api/verificar-pago", methods=["GET"])
def verificar_pago():
    try:
        if 'user_id' not in session:
            return jsonify({"error": "No hay sesión activa"}), 401

        session_id = (request.args.get("session_id") or "").strip()
        if not session_id:
            return jsonify({"error": "Falta el parámetro session_id"}), 400

        res, err_msg, code = stripe_payment_service.reconciliar_pago_por_session_id(
            session_id,
            expected_user_id=session["user_id"],
            require_pending_record_if_unauth=False,
        )
        if err_msg:
            return jsonify({"error": err_msg}), code

        pagado = bool(res.get("pagado"))
        if pagado:
            session["plan_activo"] = res["plan"]
            if res.get("stripeSubscriptionId"):
                session["stripe_subscription_id"] = res["stripeSubscriptionId"]
            session.modified = True
            info_suscripcion = res
        else:
            info_suscripcion = obtener_suscripcion_usuario(session["user_id"])

        return jsonify({
            "pagado": pagado,
            "plan": info_suscripcion["plan"],
            "fechaInicio": info_suscripcion.get("fechaInicio"),
            "fechaFin": info_suscripcion.get("fechaFin"),
            "diasRestantes": info_suscripcion.get("diasRestantes", 0),
            "estado": res.get("estado")
        }), 200
    except Exception:
        print("ERROR EN /api/verificar-pago:")
        print(traceback.format_exc())
        return jsonify({"error": "No se pudo verificar el pago en este momento."}), 500


@app.route("/api/estado-suscripcion", methods=["GET"])
def estado_suscripcion():
    if 'user_id' not in session:
        return jsonify({"error": "No hay sesión activa"}), 401
    try:
        info = obtener_suscripcion_usuario(session["user_id"])
        # Si figura como free, autoreconciliar cualquier checkout pendiente ya pagado en Stripe
        if info["plan"] == "free" and (os.getenv("STRIPE_SECRET_KEY") or "").strip():
            try:
                reconciliado = stripe_payment_service.reconciliar_pagos_pendientes_usuario(session["user_id"])
                if reconciliado and reconciliado.get("pagado"):
                    info = obtener_suscripcion_usuario(session["user_id"])
            except Exception:
                print("WARN al autoreconciliar pagos pendientes en /api/estado-suscripcion:")
                print(traceback.format_exc())

        session["plan_activo"] = info["plan"]
        if info.get("stripeSubscriptionId"):
            session["stripe_subscription_id"] = info["stripeSubscriptionId"]
        else:
            session.pop("stripe_subscription_id", None)
        session.modified = True

        return jsonify({
            "plan": info["plan"],
            "estado": info["estado"],
            "fechaInicio": info["fechaInicio"],
            "fechaFin": info["fechaFin"],
            "diasRestantes": info["diasRestantes"],
            "stripeConfigurado": bool(os.getenv("STRIPE_SECRET_KEY"))
        }), 200
    except Exception:
        print("ERROR EN /api/estado-suscripcion:")
        print(traceback.format_exc())
        return jsonify({"error": "No se pudo consultar el estado de la suscripción"}), 500


@app.route("/api/cancelar-suscripcion", methods=["POST"])
def cancelar_suscripcion():
    try:
        if 'user_id' not in session:
            return jsonify({"error": "Debes iniciar sesión para gestionar tu plan."}), 401

        sub_id = cancelar_suscripcion_usuario(session["user_id"]) or session.get("stripe_subscription_id")
        stripe_secret = os.getenv("STRIPE_SECRET_KEY")

        if sub_id and stripe_secret:
            try:
                import stripe
                stripe.api_key = stripe_secret
                stripe.Subscription.cancel(sub_id)
            except Exception as stripe_err:
                print("WARN al cancelar suscripción en Stripe:", str(stripe_err))

        session["plan_activo"] = "free"
        session.pop("stripe_subscription_id", None)
        session.modified = True

        return jsonify({
            "cancelado": True,
            "plan": "free",
            "mensaje": "Tu suscripción Premium ha sido cancelada. Has vuelto al plan Free."
        }), 200
    except Exception:
        print("ERROR EN /api/cancelar-suscripcion:")
        print(traceback.format_exc())
        return jsonify({"error": "No se pudo cancelar el plan en este momento."}), 500


@app.route("/api/stripe-webhook", methods=["POST"])
def stripe_webhook():
    payload = request.get_data(as_text=True)
    sig_header = (request.headers.get("Stripe-Signature") or "").strip()
    webhook_secret = (os.getenv("STRIPE_WEBHOOK_SECRET") or "").strip()

    # Seguridad crítica: NUNCA aceptar eventos de Stripe sin secreto configurado y firma válida
    if not webhook_secret:
        print("ERROR SEGURIDAD /api/stripe-webhook: STRIPE_WEBHOOK_SECRET no configurado.")
        return jsonify({"error": "Webhook no configurado."}), 503
    if not sig_header:
        return jsonify({"error": "Firma Stripe-Signature ausente."}), 400

    try:
        import stripe
        event = stripe.Webhook.construct_event(payload, sig_header, webhook_secret)

        if event.get("type") == "checkout.session.completed":
            data_obj = (event.get("data") or {}).get("object") or {}
            metadata = data_obj.get("metadata") or {}
            user_id_str = metadata.get("user_id")
            plan = metadata.get("plan", "mensual")
            if user_id_str and str(user_id_str).isdigit():
                guardar_suscripcion_usuario(
                    int(user_id_str),
                    plan,
                    stripe_subscription_id=data_obj.get("subscription"),
                    stripe_session_id=data_obj.get("id"),
                )
                try:
                    stripe_payment_repo.marcar_pago_confirmado(data_obj.get("id"))
                except Exception:
                    pass
            print(f"[Stripe Webhook] Pago completado para user_id={user_id_str} plan={plan}")

        return jsonify({"recibido": True}), 200
    except Exception as e:
        print("ERROR EN /api/stripe-webhook:", str(e))
        return jsonify({"error": "Firma o evento de webhook inválido."}), 400


# ===========================================================
# MÓDULO 9: ROL DOCTOR / ESPECIALISTA (RF-73..RF-79)
# ===========================================================

def requiere_rol_doctor(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        if "user_id" not in session:
            return jsonify({"error": "No has iniciado sesión"}), 401
        if normalizar_rol(session.get("rol")) != "Doctor":
            return jsonify({
                "error": "Acceso denegado: este recurso es exclusivo para el rol Doctor/Especialista."
            }), 403
        dni_doctor = (session.get("dni_doctor") or "").strip()
        if not dni_doctor:
            perfil_doc = doctor_repo.obtener_perfil_doctor_por_usuario(session["user_id"])
            if not perfil_doc:
                return jsonify({"error": "Perfil médico no vinculado a tu cuenta."}), 403
            dni_doctor = perfil_doc["dniDoctor"]
            session["dni_doctor"] = dni_doctor
        return fn(*args, **kwargs)
    return wrapper


@app.route("/api/doctor/perfil", methods=["GET"])
@requiere_rol_doctor
def doctor_perfil():
    try:
        perfil = doctor_repo.obtener_perfil_doctor_por_usuario(session["user_id"])
        if not perfil:
            return jsonify({"error": "Perfil de especialista no encontrado"}), 404
        return jsonify({**perfil, "rol": "Doctor"}), 200
    except PoolTimeoutError:
        raise
    except Exception:
        print("ERROR EN GET /api/doctor/perfil:")
        print(traceback.format_exc())
        return jsonify({"error": "Error interno del servidor"}), 500


@app.route("/api/doctor/agenda", methods=["GET"])
@requiere_rol_doctor
def doctor_agenda():
    """RF-74: Agenda diaria o semanal ordenada cronológicamente."""
    try:
        vista = (request.args.get("vista") or "diaria").strip().lower()
        if vista not in ("diaria", "semanal"):
            return jsonify({"error": "Parámetro vista inválido (usa diaria o semanal)"}), 400

        fecha_str = (request.args.get("fecha") or "").strip()
        fecha_base = None
        if fecha_str:
            try:
                fecha_base = datetime.date.fromisoformat(fecha_str)
            except ValueError:
                return jsonify({"error": "Formato de fecha inválido (usa YYYY-MM-DD)"}), 400

        estado = (request.args.get("estado") or "").strip() or None
        agenda = doctor_repo.obtener_agenda(
            dni_doctor=session["dni_doctor"],
            vista=vista,
            fecha_base=fecha_base,
            estado_filtro=estado,
        )
        return jsonify(agenda), 200
    except PoolTimeoutError:
        raise
    except Exception:
        print("ERROR EN GET /api/doctor/agenda:")
        print(traceback.format_exc())
        return jsonify({"error": "Error interno del servidor"}), 500


@app.route("/api/doctor/disponibilidad", methods=["GET"])
@requiere_rol_doctor
def doctor_obtener_disponibilidad():
    """RF-75: Devuelve horarios semanales configurados, bloqueos y sedes."""
    try:
        data = doctor_repo.obtener_disponibilidad_y_bloqueos(session["dni_doctor"])
        return jsonify(data), 200
    except PoolTimeoutError:
        raise
    except Exception:
        print("ERROR EN GET /api/doctor/disponibilidad:")
        print(traceback.format_exc())
        return jsonify({"error": "Error interno del servidor"}), 500


@app.route("/api/doctor/disponibilidad", methods=["PUT"])
@requiere_rol_doctor
def doctor_guardar_disponibilidad():
    """RF-75: Guarda los días y horarios de atención por sede y modalidad."""
    try:
        datos = request.get_json() or {}
        horarios_raw = datos.get("horarios", [])
        horarios_val, err = validar_horarios_disponibilidad(horarios_raw)
        if err:
            return jsonify({"error": err}), 400

        guardados = doctor_repo.guardar_disponibilidad(session["dni_doctor"], horarios_val)
        return jsonify({
            "mensaje": "Horarios de atención actualizados correctamente.",
            "horarios": guardados,
        }), 200
    except PoolTimeoutError:
        raise
    except Exception:
        print("ERROR EN PUT /api/doctor/disponibilidad:")
        print(traceback.format_exc())
        return jsonify({"error": "Error interno del servidor"}), 500


@app.route("/api/doctor/bloqueos", methods=["POST"])
@requiere_rol_doctor
def doctor_crear_bloqueo():
    """RF-75: Bloquea días de descanso o vacaciones para que las pacientes no agenden."""
    try:
        datos = request.get_json() or {}
        bloqueo_val, err = validar_bloqueo_doctor(datos)
        if err:
            return jsonify({"error": err}), 400

        creado = doctor_repo.crear_bloqueo(session["dni_doctor"], bloqueo_val)
        return jsonify({
            "mensaje": "Bloqueo registrado correctamente.",
            "bloqueo": creado,
        }), 201
    except PoolTimeoutError:
        raise
    except Exception:
        print("ERROR EN POST /api/doctor/bloqueos:")
        print(traceback.format_exc())
        return jsonify({"error": "Error interno del servidor"}), 500


@app.route("/api/doctor/bloqueos/<int:id_bloqueo>", methods=["DELETE"])
@requiere_rol_doctor
def doctor_eliminar_bloqueo(id_bloqueo):
    """RF-75: Elimina un bloqueo de descanso o vacaciones del doctor autenticado."""
    try:
        eliminado = doctor_repo.eliminar_bloqueo(session["dni_doctor"], id_bloqueo)
        if not eliminado:
            return jsonify({"error": "Bloqueo no encontrado."}), 404
        return jsonify({"mensaje": "Bloqueo eliminado correctamente.", "idBloqueo": id_bloqueo}), 200
    except PoolTimeoutError:
        raise
    except Exception:
        print("ERROR EN DELETE /api/doctor/bloqueos:")
        print(traceback.format_exc())
        return jsonify({"error": "Error interno del servidor"}), 500


@app.route("/api/doctor/citas/<int:id_cita>/seguimiento", methods=["PUT"])
@requiere_rol_doctor
def doctor_seguimiento_cita(id_cita):
    """RF-76: Marca una cita como Realizada o No asistió y guarda notas clínicas breves."""
    try:
        datos = request.get_json() or {}
        seg_val, err = validar_seguimiento_cita(datos.get("estado"), datos.get("notasClinicas"))
        if err:
            return jsonify({"error": err}), 400

        resultado, err_db, status_code = doctor_repo.actualizar_seguimiento_cita(
            dni_doctor=session["dni_doctor"],
            id_cita=id_cita,
            estado=seg_val["estado"],
            notas_clinicas=seg_val["notasClinicas"],
        )
        if err_db:
            return jsonify({"error": err_db}), status_code

        if resultado and resultado.get("idUsuarioPaciente"):
            especialistas_service.invalidar_citas_usuario(resultado["idUsuarioPaciente"])

        return jsonify({
            "mensaje": f"Cita marcada como {resultado['estado']} correctamente.",
            "idCita": resultado["idCita"],
            "estado": resultado["estado"],
            "notasClinicas": resultado["notasClinicas"],
        }), 200
    except PoolTimeoutError:
        raise
    except Exception:
        print("ERROR EN PUT /api/doctor/citas/seguimiento:")
        print(traceback.format_exc())
        return jsonify({"error": "Error interno del servidor"}), 500


@app.route("/api/doctor/citas/<int:id_cita>/enlace-virtual", methods=["PUT"])
@requiere_rol_doctor
def doctor_actualizar_enlace_virtual(id_cita):
    """RF-79: Agrega o actualiza el enlace de videollamada (Google Meet / Zoom) de una cita virtual confirmada."""
    try:
        datos = request.get_json() or {}
        url_ok, enlace_limpio, err_url = validar_enlace_videollamada(datos.get("enlaceVirtual"))
        if not url_ok:
            return jsonify({"error": err_url}), 400

        resultado, err_db, status_code = doctor_repo.actualizar_enlace_virtual(
            dni_doctor=session["dni_doctor"],
            id_cita=id_cita,
            enlace_virtual=enlace_limpio,
        )
        if err_db:
            return jsonify({"error": err_db}), status_code

        if resultado and resultado.get("idUsuarioPaciente"):
            especialistas_service.invalidar_citas_usuario(resultado["idUsuarioPaciente"])

        return jsonify({
            "mensaje": "Enlace de videollamada actualizado correctamente.",
            "idCita": resultado["idCita"],
            "enlaceVirtual": resultado["enlaceVirtual"],
        }), 200
    except PoolTimeoutError:
        raise
    except Exception:
        print("ERROR EN PUT /api/doctor/citas/enlace-virtual:")
        print(traceback.format_exc())
        return jsonify({"error": "Error interno del servidor"}), 500


@app.route("/api/doctor/pacientes", methods=["GET"])
@requiere_rol_doctor
def doctor_listar_pacientes():
    """RF-77: Lista las pacientes con citas con este doctor y su estado de consentimiento."""
    try:
        pacientes = doctor_repo.obtener_pacientes_doctor(session["dni_doctor"])
        return jsonify({"pacientes": pacientes}), 200
    except PoolTimeoutError:
        raise
    except Exception:
        print("ERROR EN GET /api/doctor/pacientes:")
        print(traceback.format_exc())
        return jsonify({"error": "Error interno del servidor"}), 500


@app.route("/api/doctor/pacientes/<dni_paciente>/historial-diario", methods=["GET"])
@requiere_rol_doctor
def doctor_historial_diario_paciente(dni_paciente):
    """RF-77: Historial resumido de síntomas del Diario (solo con cita activa y consentimiento)."""
    try:
        dias_raw = request.args.get("dias", "30")
        try:
            dias = int(dias_raw)
        except ValueError:
            dias = 30

        historial, err, status_code = doctor_repo.obtener_historial_diario_paciente(
            dni_doctor=session["dni_doctor"],
            dni_paciente=(dni_paciente or "").strip(),
            dias=dias,
        )
        if err:
            return jsonify({"error": err}), status_code
        return jsonify(historial), 200
    except PoolTimeoutError:
        raise
    except Exception:
        print("ERROR EN GET /api/doctor/pacientes/historial-diario:")
        print(traceback.format_exc())
        return jsonify({"error": "Error interno del servidor"}), 500


@app.route("/api/privacidad/consentimiento-medico", methods=["GET", "POST"])
def privacidad_consentimiento_medico():
    """RF-77: Permite a la paciente consultar o actualizar su consentimiento para compartir su Diario con su especialista."""
    try:
        if "user_id" not in session:
            return jsonify({"error": "No has iniciado sesión"}), 401

        if request.method == "GET":
            valor = doctor_repo.obtener_consentimiento_diario_usuario(session["user_id"])
            return jsonify({"compartirDiarioDoctor": valor}), 200

        datos = request.get_json() or {}
        valor = bool(datos.get("compartirDiarioDoctor", False))
        guardado = doctor_repo.actualizar_consentimiento_diario_usuario(session["user_id"], valor)
        return jsonify({
            "mensaje": "Preferencia de privacidad médica guardada correctamente.",
            "compartirDiarioDoctor": guardado,
        }), 200
    except PoolTimeoutError:
        raise
    except Exception:
        print("ERROR EN /api/privacidad/consentimiento-medico:")
        print(traceback.format_exc())
        return jsonify({"error": "Error interno del servidor"}), 500


@app.route("/api/privacidad/consentimiento-salud", methods=["GET", "POST"])
def privacidad_consentimiento_salud():
    """RNF-12: Consulta y registro de consentimiento explícito para tratamiento de datos sensibles de salud."""
    try:
        if "user_id" not in session:
            return jsonify({"error": "No has iniciado sesión"}), 401

        with get_connection() as conn:
            with conn.cursor() as cursor:
                _asegurar_esquema_perfil(conn, cursor)
                if request.method == "GET":
                    cursor.execute(
                        "SELECT COALESCE(ConsentimientoSalud, TRUE), FechaConsentimientoSalud FROM Usuario WHERE IdUsuario = %s",
                        (session["user_id"],),
                    )
                    fila = cursor.fetchone()
                    if not fila:
                        return jsonify({"error": "Usuario no encontrado"}), 404
                    fecha_c = fila[1]
                    return jsonify({
                        "consentimientoSalud": bool(fila[0]),
                        "fechaConsentimiento": fecha_c.isoformat() if fecha_c else None,
                    }), 200

                datos = request.get_json() or {}
                aceptado = bool(datos.get("consentimientoSalud", False))
                ahora = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
                cursor.execute(
                    """UPDATE Usuario
                       SET ConsentimientoSalud = %s, FechaConsentimientoSalud = %s
                       WHERE IdUsuario = %s""",
                    (aceptado, ahora, session["user_id"]),
                )
            conn.commit()

        return jsonify({
            "mensaje": "Consentimiento de datos de salud actualizado correctamente.",
            "consentimientoSalud": aceptado,
            "fechaConsentimiento": ahora.isoformat(),
        }), 200
    except PoolTimeoutError:
        raise
    except Exception:
        print("ERROR EN /api/privacidad/consentimiento-salud:")
        print(traceback.format_exc())
        return jsonify({"error": "Error interno del servidor"}), 500


# ===========================================================
# MÓDULO 10: PANEL DE ADMINISTRADOR (RF-80, RF-81, RF-84)
# ===========================================================

def _requiere_rol_admin():
    if "user_id" not in session:
        return jsonify({"error": "No hay sesión activa"}), 401
    if normalizar_rol(session.get("rol")) != "Admin":
        return jsonify({"error": "Acceso restringido a administradores"}), 403
    return None


def _ip_cliente():
    # ProxyFix (x_for=1) ya resuelve de forma segura request.remote_addr detrás de Render
    return (request.remote_addr or "").strip()


@app.route("/api/admin/especialidades", methods=["GET"])
def admin_listar_especialidades():
    err = _requiere_rol_admin()
    if err:
        return err
    return jsonify(admin_service.listar_especialidades()), 200


@app.route("/api/admin/especialistas", methods=["GET"])
def admin_listar_especialistas():
    err = _requiere_rol_admin()
    if err:
        return err
    try:
        return jsonify(admin_service.listar_especialistas()), 200
    except PoolTimeoutError:
        raise
    except Exception:
        print("ERROR EN GET /api/admin/especialistas:")
        print(traceback.format_exc())
        return jsonify({"error": "Error interno del servidor"}), 500


@app.route("/api/admin/especialistas", methods=["POST"])
def admin_crear_especialista():
    err = _requiere_rol_admin()
    if err:
        return err
    try:
        datos = request.get_json() or {}
        res, err_msg, code = admin_service.crear_especialista(datos)
        if err_msg:
            return jsonify({"error": err_msg}), code

        especialistas_service._cache_catalogo.invalidate(especialistas_service.CATALOGO_KEY)
        auditoria_service.registrar_evento(
            tipo_evento="ESPECIALISTA_CREADO",
            id_usuario=session.get("user_id"),
            rol_usuario="Admin",
            entidad="Doctor",
            entidad_id=res["dni"],
            detalle={"nombre": res["nombre"], "correo": res["correo"]},
            ip_origen=_ip_cliente(),
        )
        return jsonify({"mensaje": "Especialista creado correctamente", "especialista": res}), code
    except PoolTimeoutError:
        raise
    except Exception:
        print("ERROR EN POST /api/admin/especialistas:")
        print(traceback.format_exc())
        return jsonify({"error": "Error interno del servidor"}), 500


@app.route("/api/admin/especialistas/<dni>", methods=["PUT"])
def admin_editar_especialista(dni):
    err = _requiere_rol_admin()
    if err:
        return err
    try:
        datos = request.get_json() or {}
        res, err_msg, code = admin_service.editar_especialista(dni, datos)
        if err_msg:
            return jsonify({"error": err_msg}), code

        especialistas_service._cache_catalogo.invalidate(especialistas_service.CATALOGO_KEY)
        auditoria_service.registrar_evento(
            tipo_evento="ESPECIALISTA_EDITADO",
            id_usuario=session.get("user_id"),
            rol_usuario="Admin",
            entidad="Doctor",
            entidad_id=dni,
            detalle={"nombre": res["nombre"]},
            ip_origen=_ip_cliente(),
        )
        return jsonify({"mensaje": "Especialista actualizado correctamente", "especialista": res}), code
    except PoolTimeoutError:
        raise
    except Exception:
        print("ERROR EN PUT /api/admin/especialistas:")
        print(traceback.format_exc())
        return jsonify({"error": "Error interno del servidor"}), 500


@app.route("/api/admin/especialistas/<dni>/estado", methods=["PATCH"])
def admin_estado_especialista(dni):
    err = _requiere_rol_admin()
    if err:
        return err
    try:
        datos = request.get_json() or {}
        activo = bool(datos.get("activo", True))
        res, err_msg, code = admin_service.cambiar_estado_especialista(dni, activo)
        if err_msg:
            return jsonify({"error": err_msg}), code

        especialistas_service._cache_catalogo.invalidate(especialistas_service.CATALOGO_KEY)
        auditoria_service.registrar_evento(
            tipo_evento="ESPECIALISTA_ESTADO",
            id_usuario=session.get("user_id"),
            rol_usuario="Admin",
            entidad="Doctor",
            entidad_id=dni,
            detalle={"activo": activo, "nombre": res["nombre"]},
            ip_origen=_ip_cliente(),
        )
        return jsonify({"mensaje": "Estado actualizado", "especialista": res}), code
    except PoolTimeoutError:
        raise
    except Exception:
        print("ERROR EN PATCH /api/admin/especialistas/estado:")
        print(traceback.format_exc())
        return jsonify({"error": "Error interno del servidor"}), 500


@app.route("/api/admin/sedes", methods=["GET"])
def admin_listar_sedes():
    err = _requiere_rol_admin()
    if err:
        return err
    try:
        return jsonify(admin_service.listar_sedes()), 200
    except PoolTimeoutError:
        raise
    except Exception:
        print("ERROR EN GET /api/admin/sedes:")
        print(traceback.format_exc())
        return jsonify({"error": "Error interno del servidor"}), 500


@app.route("/api/admin/sedes", methods=["POST"])
def admin_crear_sede():
    err = _requiere_rol_admin()
    if err:
        return err
    try:
        datos = request.get_json() or {}
        res, err_msg, code = admin_service.crear_sede(datos)
        if err_msg:
            return jsonify({"error": err_msg}), code

        especialistas_service._cache_catalogo.invalidate(especialistas_service.CATALOGO_KEY)
        auditoria_service.registrar_evento(
            tipo_evento="SEDE_CREADA",
            id_usuario=session.get("user_id"),
            rol_usuario="Admin",
            entidad="Sede",
            entidad_id=res["id"],
            detalle=res,
            ip_origen=_ip_cliente(),
        )
        return jsonify({"mensaje": "Sede creada correctamente", "sede": res}), code
    except PoolTimeoutError:
        raise
    except Exception:
        print("ERROR EN POST /api/admin/sedes:")
        print(traceback.format_exc())
        return jsonify({"error": "Error interno del servidor"}), 500


@app.route("/api/admin/sedes/<int:id_sede>", methods=["PUT"])
def admin_editar_sede(id_sede):
    err = _requiere_rol_admin()
    if err:
        return err
    try:
        datos = request.get_json() or {}
        res, err_msg, code = admin_service.editar_sede(id_sede, datos)
        if err_msg:
            return jsonify({"error": err_msg}), code

        especialistas_service._cache_catalogo.invalidate(especialistas_service.CATALOGO_KEY)
        auditoria_service.registrar_evento(
            tipo_evento="SEDE_EDITADA",
            id_usuario=session.get("user_id"),
            rol_usuario="Admin",
            entidad="Sede",
            entidad_id=id_sede,
            detalle=res,
            ip_origen=_ip_cliente(),
        )
        return jsonify({"mensaje": "Sede actualizada correctamente", "sede": res}), code
    except PoolTimeoutError:
        raise
    except Exception:
        print("ERROR EN PUT /api/admin/sedes:")
        print(traceback.format_exc())
        return jsonify({"error": "Error interno del servidor"}), 500


@app.route("/api/admin/sedes/<int:id_sede>/estado", methods=["PATCH"])
def admin_estado_sede(id_sede):
    err = _requiere_rol_admin()
    if err:
        return err
    try:
        datos = request.get_json() or {}
        activo = bool(datos.get("activo", True))
        res, err_msg, code = admin_service.cambiar_estado_sede(id_sede, activo)
        if err_msg:
            return jsonify({"error": err_msg}), code

        especialistas_service._cache_catalogo.invalidate(especialistas_service.CATALOGO_KEY)
        auditoria_service.registrar_evento(
            tipo_evento="SEDE_ESTADO",
            id_usuario=session.get("user_id"),
            rol_usuario="Admin",
            entidad="Sede",
            entidad_id=id_sede,
            detalle=res,
            ip_origen=_ip_cliente(),
        )
        return jsonify({"mensaje": "Estado de sede actualizado", "sede": res}), code
    except PoolTimeoutError:
        raise
    except Exception:
        print("ERROR EN PATCH /api/admin/sedes/estado:")
        print(traceback.format_exc())
        return jsonify({"error": "Error interno del servidor"}), 500


@app.route("/api/admin/usuarios/<int:id_usuario>/rol", methods=["PUT"])
def admin_cambiar_rol_usuario(id_usuario):
    err = _requiere_rol_admin()
    if err:
        return err
    try:
        datos = request.get_json() or {}
        res, err_msg, code = admin_service.cambiar_rol_usuario(id_usuario, datos.get("rol"))
        if err_msg:
            return jsonify({"error": err_msg}), code

        session_revocation_store.revoke_all_for_user(id_usuario)
        auditoria_service.registrar_evento(
            tipo_evento="CAMBIO_ROL",
            id_usuario=session.get("user_id"),
            rol_usuario="Admin",
            entidad="Usuario",
            entidad_id=id_usuario,
            detalle=res,
            ip_origen=_ip_cliente(),
        )
        return jsonify({"mensaje": "Rol actualizado correctamente", "cambio": res}), code
    except PoolTimeoutError:
        raise
    except Exception:
        print("ERROR EN PUT /api/admin/usuarios/rol:")
        print(traceback.format_exc())
        return jsonify({"error": "Error interno del servidor"}), 500


@app.route("/api/admin/metricas", methods=["GET"])
def admin_metricas_globales():
    """RF-82: Métricas globales estrictamente anonimizadas de uso."""
    err = _requiere_rol_admin()
    if err:
        return err
    try:
        return jsonify(admin_service.obtener_metricas_anonimizadas()), 200
    except PoolTimeoutError:
        raise
    except Exception:
        print("ERROR EN GET /api/admin/metricas:")
        print(traceback.format_exc())
        return jsonify({"error": "Error interno del servidor"}), 500


@app.route("/api/admin/auditoria-correos", methods=["GET"])
def admin_auditoria_correos():
    """RF-83: Auditoría de envíos/errores Brevo y estado de recordatorios programados."""
    err = _requiere_rol_admin()
    if err:
        return err
    try:
        limite = request.args.get("limit", "50")
        return jsonify(auditoria_service.obtener_auditoria_correos(limite=int(limite))), 200
    except PoolTimeoutError:
        raise
    except Exception:
        print("ERROR EN GET /api/admin/auditoria-correos:")
        print(traceback.format_exc())
        return jsonify({"error": "Error interno del servidor"}), 500


@app.route("/api/admin/auditoria-eventos", methods=["GET"])
def admin_auditoria_eventos():
    """RF-84: Consulta de eventos críticos registrados (citas, roles, cuentas, gestión)."""
    err = _requiere_rol_admin()
    if err:
        return err
    try:
        tipo = request.args.get("tipoEvento")
        limite = request.args.get("limit", "80")
        eventos = auditoria_service.listar_eventos(tipo_evento=tipo, limite=int(limite))
        return jsonify({"eventos": eventos}), 200
    except PoolTimeoutError:
        raise
    except Exception:
        print("ERROR EN GET /api/admin/auditoria-eventos:")
        print(traceback.format_exc())
        return jsonify({"error": "Error interno del servidor"}), 500


@app.route("/api/integridad/estado", methods=["GET"])
def integridad_estado():
    """RNF-13 + RNF-15: Verifica índices únicos y consistencia de zona horaria America/Lima."""
    try:
        cron_secret = (os.getenv("CRON_SECRET") or "").strip()
        header_secret = (request.headers.get("X-Cron-Secret") or request.args.get("secret") or "").strip()
        autorizado_cron = bool(cron_secret and header_secret == cron_secret)
        if "user_id" not in session and not autorizado_cron:
            return jsonify({"error": "No autorizado"}), 401

        integridad_service.asegurar_indices()
        estado = integridad_service.verificar_indices()
        return jsonify(estado), 200
    except PoolTimeoutError:
        raise
    except Exception:
        print("ERROR EN GET /api/integridad/estado:")
        print(traceback.format_exc())
        return jsonify({"error": "Error interno del servidor"}), 500


@app.errorhandler(429)
def handle_rate_limit_exceeded(err):
    return jsonify({
        "error": "Demasiadas solicitudes seguidas. Espera unos segundos e intenta nuevamente."
    }), 429


@app.errorhandler(PoolTimeoutError)
def handle_pool_timeout(err):
    resp = jsonify({"error": str(err)})
    resp.headers["Retry-After"] = "3"
    return resp, 503


@app.route("/health", methods=["GET", "HEAD"])
@app.route("/ping", methods=["GET", "HEAD"])
@limiter.exempt
def health_check():
    """
    RNF-02 + RNF-03: Verificación real de salud con Supabase (SELECT 1;).
    - Devuelve 200 OK si la base de datos responde correctamente (para UptimeRobot cada 5 min).
    - Devuelve 503 Service Unavailable si Supabase no está disponible (nunca 500).
    - Exento de rate limiting para soportar >= 50 peticiones concurrentes.
    """
    inicio = time.perf_counter()
    db_ok = False
    try:
        with get_connection() as conn:
            with conn.cursor() as cursor:
                cursor.execute("SELECT 1;")
                fila = cursor.fetchone()
                db_ok = bool(fila and fila[0] == 1)
    except Exception as e:
        print("WARN EN /health (Supabase):", str(e))

    latency_ms = round((time.perf_counter() - inicio) * 1000.0, 2)
    status_code = 200 if db_ok else 503
    resp = jsonify({
        "status": "ok" if db_ok else "degraded",
        "database": "ok" if db_ok else "error",
        "latencyMs": latency_ms,
        "timestamp": datetime.datetime.now(datetime.timezone.utc).isoformat(),
    })
    resp.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    return resp, status_code


@app.route("/")
def home():
    return "Backend funcionando"


def _validar_servidor_desarrollo():
    """RNF-04: Impide levantar el servidor de desarrollo de Flask (Werkzeug) en producción."""
    if IS_PRODUCTION:
        raise RuntimeError(
            "RNF-04: No se permite ejecutar el servidor de desarrollo de Flask (Werkzeug) en producción. "
            "Usa Gunicorn: gunicorn -c backend/gunicorn.conf.py wsgi:app"
        )


if __name__ == "__main__":
    _validar_servidor_desarrollo()
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port)