import datetime
import hashlib
import hmac
import os
import threading
from typing import Any, Callable, Dict, List, Optional, Tuple


DURACION_PLANES_DIAS: Dict[str, int] = {
    "mensual": 30,
    "anual": 365,
}

PLANES_STRIPE_VALIDOS = frozenset(DURACION_PLANES_DIAS.keys())


def normalizar_plan_stripe(plan: Optional[str]) -> str:
    limpio = str(plan or "").strip().lower()
    return limpio if limpio in PLANES_STRIPE_VALIDOS else "mensual"


def extraer_metadata_checkout(checkout_session: Any) -> Dict[str, Any]:
    meta = getattr(checkout_session, "metadata", None)
    if meta is None and isinstance(checkout_session, dict):
        meta = checkout_session.get("metadata")
    if meta is None:
        return {}
    if hasattr(meta, "to_dict"):
        try:
            return dict(meta.to_dict() or {})
        except Exception:
            return {}
    if isinstance(meta, dict):
        return dict(meta)
    return {}


def checkout_esta_pagado(checkout_session: Any) -> bool:
    if isinstance(checkout_session, dict):
        payment_status = checkout_session.get("payment_status")
        status = checkout_session.get("status")
    else:
        payment_status = getattr(checkout_session, "payment_status", None)
        status = getattr(checkout_session, "status", None)
    return payment_status == "paid" or status == "complete"


def extraer_subscription_id(checkout_session: Any) -> Optional[str]:
    if isinstance(checkout_session, dict):
        val = checkout_session.get("subscription")
    else:
        val = getattr(checkout_session, "subscription", None)
    if isinstance(val, dict):
        return val.get("id")
    return str(val) if val else None


class StripePaymentRepository:
    """
    Persiste sesiones de Stripe Checkout pendientes en PostgreSQL para garantizar
    reconciliación confiable incluso si el navegador pierde la cookie de sesión
    al regresar desde checkout.stripe.com o si aún no hay webhook configurado.
    """

    def __init__(self, connection_factory: Callable[[], Any]):
        self._get_connection = connection_factory
        self._esquema_listo = False
        self._lock = threading.Lock()

    def reset_schema_flag(self) -> None:
        with self._lock:
            self._esquema_listo = False

    def asegurar_esquema(self, conn=None, cursor=None) -> None:
        if self._esquema_listo:
            return
        with self._lock:
            if self._esquema_listo:
                return
            own_conn = conn is None
            if own_conn:
                conn = self._get_connection()
                cursor = conn.cursor()
            try:
                cursor.execute(
                    """
                    CREATE TABLE IF NOT EXISTS PagoPendienteStripe (
                        StripeSessionId TEXT PRIMARY KEY,
                        IdUsuario INTEGER NOT NULL REFERENCES Usuario(IdUsuario) ON DELETE CASCADE,
                        Plan VARCHAR(20) NOT NULL DEFAULT 'mensual',
                        Estado VARCHAR(20) NOT NULL DEFAULT 'pendiente',
                        ReturnTokenHash TEXT,
                        ReturnTokenUsado BOOLEAN NOT NULL DEFAULT FALSE,
                        CreadoEn TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                        ConfirmadoEn TIMESTAMPTZ
                    )
                    """
                )
                cursor.execute(
                    "ALTER TABLE PagoPendienteStripe ADD COLUMN IF NOT EXISTS ReturnTokenHash TEXT"
                )
                cursor.execute(
                    "ALTER TABLE PagoPendienteStripe ADD COLUMN IF NOT EXISTS ReturnTokenUsado BOOLEAN NOT NULL DEFAULT FALSE"
                )
                cursor.execute(
                    """
                    CREATE INDEX IF NOT EXISTS idx_pago_pendiente_stripe_usuario
                    ON PagoPendienteStripe (IdUsuario, Estado, CreadoEn DESC)
                    """
                )
                conn.commit()
                self._esquema_listo = True
            finally:
                if own_conn:
                    cursor.close()
                    conn.close()

    @staticmethod
    def hash_return_token(return_token: str) -> str:
        return hashlib.sha256(str(return_token).encode("utf-8")).hexdigest()

    def registrar_pago_pendiente(
        self,
        id_usuario: int,
        stripe_session_id: str,
        plan: str,
        return_token_hash: Optional[str] = None,
    ) -> None:
        if not stripe_session_id:
            return
        plan_norm = normalizar_plan_stripe(plan)
        with self._get_connection() as conn:
            with conn.cursor() as cursor:
                self.asegurar_esquema(conn, cursor)
                cursor.execute(
                    """
                    INSERT INTO PagoPendienteStripe
                        (StripeSessionId, IdUsuario, Plan, Estado, ReturnTokenHash, ReturnTokenUsado, CreadoEn)
                    VALUES (%s, %s, %s, 'pendiente', %s, FALSE, NOW())
                    ON CONFLICT (StripeSessionId) DO UPDATE SET
                        Plan = EXCLUDED.Plan,
                        ReturnTokenHash = COALESCE(EXCLUDED.ReturnTokenHash, PagoPendienteStripe.ReturnTokenHash)
                    """,
                    (stripe_session_id, int(id_usuario), plan_norm, return_token_hash),
                )
            conn.commit()

    def consumir_return_token(self, stripe_session_id: str, return_token: Optional[str]) -> bool:
        """
        Verifica y consume de forma atómica (un solo uso, máx. 30 min) el returnToken
        emitido al iniciar el checkout para restaurar la sesión de forma segura si el
        navegador perdió la cookie cross-site al volver desde Stripe.
        """
        sid = (stripe_session_id or "").strip()
        tok = (return_token or "").strip()
        if not sid or len(tok) < 20:
            return False
        candidate_hash = self.hash_return_token(tok)
        with self._get_connection() as conn:
            with conn.cursor() as cursor:
                self.asegurar_esquema(conn, cursor)
                cursor.execute(
                    """
                    SELECT ReturnTokenHash, COALESCE(ReturnTokenUsado, FALSE)
                    FROM PagoPendienteStripe
                    WHERE StripeSessionId = %s
                      AND CreadoEn >= (NOW() - INTERVAL '30 minutes')
                    """,
                    (sid,),
                )
                fila = cursor.fetchone()
                if not fila:
                    return False
                stored_hash, ya_usado = fila[0], bool(fila[1])
                if ya_usado or not stored_hash:
                    return False
                if not hmac.compare_digest(str(stored_hash), candidate_hash):
                    return False
                cursor.execute(
                    """
                    UPDATE PagoPendienteStripe
                    SET ReturnTokenUsado = TRUE
                    WHERE StripeSessionId = %s AND COALESCE(ReturnTokenUsado, FALSE) = FALSE
                    """,
                    (sid,),
                )
            conn.commit()
        return True

    def obtener_pago_pendiente_por_session(self, stripe_session_id: str) -> Optional[Dict[str, Any]]:
        if not stripe_session_id:
            return None
        with self._get_connection() as conn:
            with conn.cursor() as cursor:
                self.asegurar_esquema(conn, cursor)
                cursor.execute(
                    """
                    SELECT StripeSessionId, IdUsuario, Plan, Estado, CreadoEn, ConfirmadoEn
                    FROM PagoPendienteStripe
                    WHERE StripeSessionId = %s
                    """,
                    (stripe_session_id,),
                )
                fila = cursor.fetchone()
                if not fila:
                    return None
                return {
                    "stripeSessionId": fila[0],
                    "idUsuario": int(fila[1]),
                    "plan": normalizar_plan_stripe(fila[2]),
                    "estado": fila[3],
                    "creadoEn": fila[4],
                    "confirmadoEn": fila[5],
                }

    def obtener_pagos_pendientes_usuario(self, id_usuario: int, limite: int = 5) -> List[Dict[str, Any]]:
        with self._get_connection() as conn:
            with conn.cursor() as cursor:
                self.asegurar_esquema(conn, cursor)
                cursor.execute(
                    """
                    SELECT StripeSessionId, IdUsuario, Plan, Estado, CreadoEn
                    FROM PagoPendienteStripe
                    WHERE IdUsuario = %s
                      AND Estado = 'pendiente'
                      AND CreadoEn >= (NOW() - INTERVAL '48 hours')
                    ORDER BY CreadoEn DESC
                    LIMIT %s
                    """,
                    (int(id_usuario), max(1, int(limite))),
                )
                filas = cursor.fetchall() or []
                return [
                    {
                        "stripeSessionId": f[0],
                        "idUsuario": int(f[1]),
                        "plan": normalizar_plan_stripe(f[2]),
                        "estado": f[3],
                        "creadoEn": f[4],
                    }
                    for f in filas
                ]

    def marcar_pago_confirmado(self, stripe_session_id: str) -> None:
        if not stripe_session_id:
            return
        with self._get_connection() as conn:
            with conn.cursor() as cursor:
                self.asegurar_esquema(conn, cursor)
                cursor.execute(
                    """
                    UPDATE PagoPendienteStripe
                    SET Estado = 'confirmado', ConfirmadoEn = NOW()
                    WHERE StripeSessionId = %s
                    """,
                    (stripe_session_id,),
                )
            conn.commit()

    def marcar_pago_expirado(self, stripe_session_id: str) -> None:
        if not stripe_session_id:
            return
        with self._get_connection() as conn:
            with conn.cursor() as cursor:
                self.asegurar_esquema(conn, cursor)
                cursor.execute(
                    """
                    UPDATE PagoPendienteStripe
                    SET Estado = 'expirado'
                    WHERE StripeSessionId = %s AND Estado = 'pendiente'
                    """,
                    (stripe_session_id,),
                )
            conn.commit()


class StripePaymentService:
    """
    Servicio de verificación y reconciliación de pagos con Stripe.
    - Protege contra IDOR validando pertenencia del checkout.
    - Permite confirmar un pago en el retorno aunque el navegador haya perdido
      la cookie de sesión, siempre que el session_id exista en PagoPendienteStripe
      y coincida con metadata.user_id en Stripe.
    - Reconcilia automáticamente pagos pendientes al consultar /api/estado-suscripcion
      o al iniciar sesión en /api/login.
    """

    def __init__(
        self,
        repository: StripePaymentRepository,
        guardar_suscripcion_fn: Callable[..., Dict[str, Any]],
        stripe_secret_provider: Optional[Callable[[], str]] = None,
    ):
        self._repo = repository
        self._guardar_suscripcion = guardar_suscripcion_fn
        self._stripe_secret_provider = stripe_secret_provider or (lambda: (os.getenv("STRIPE_SECRET_KEY") or "").strip())

    def _cargar_stripe(self, stripe_module: Any = None):
        secret = self._stripe_secret_provider()
        if not secret:
            return None, "Pasarela de pagos no disponible temporalmente", 503
        if stripe_module is None:
            import stripe as stripe_module
        stripe_module.api_key = secret
        return stripe_module, None, 200

    def reconciliar_pago_por_session_id(
        self,
        session_id: str,
        expected_user_id: Optional[int] = None,
        require_pending_record_if_unauth: bool = True,
        stripe_module: Any = None,
    ) -> Tuple[Optional[Dict[str, Any]], Optional[str], int]:
        sid = (session_id or "").strip()
        if not sid:
            return None, "Falta el parámetro session_id", 400

        stripe_mod, err, code = self._cargar_stripe(stripe_module=stripe_module)
        if err:
            return None, err, code

        pending = None
        try:
            pending = self._repo.obtener_pago_pendiente_por_session(sid)
        except Exception:
            pending = None

        # Si el usuario no tiene cookie activa, SOLO aceptar session_id previamente emitido por este servidor
        if expected_user_id is None and require_pending_record_if_unauth and not pending:
            return None, "Sesión de pago no reconocida o expirada.", 403

        checkout_session = stripe_mod.checkout.Session.retrieve(sid)
        metadata = extraer_metadata_checkout(checkout_session)
        meta_user_str = str(metadata.get("user_id") or "").strip()

        if not meta_user_str.isdigit():
            return None, "La sesión de pago no contiene un usuario válido.", 403
        owner_user_id = int(meta_user_str)

        if expected_user_id is not None and owner_user_id != int(expected_user_id):
            return None, "Esta sesión de pago no pertenece a tu cuenta.", 403

        if pending is not None and pending["idUsuario"] != owner_user_id:
            return None, "Inconsistencia de titularidad en la sesión de pago.", 403

        plan = normalizar_plan_stripe(metadata.get("plan") or (pending["plan"] if pending else "mensual"))
        pagado = checkout_esta_pagado(checkout_session)
        sub_id = extraer_subscription_id(checkout_session)
        payment_status = (
            checkout_session.get("payment_status")
            if isinstance(checkout_session, dict)
            else getattr(checkout_session, "payment_status", None)
        )

        info_suscripcion = None
        if pagado:
            info_suscripcion = self._guardar_suscripcion(
                owner_user_id,
                plan,
                stripe_subscription_id=sub_id,
                stripe_session_id=sid,
            )
            try:
                self._repo.marcar_pago_confirmado(sid)
            except Exception:
                pass
        else:
            status_val = (
                checkout_session.get("status")
                if isinstance(checkout_session, dict)
                else getattr(checkout_session, "status", None)
            )
            if status_val == "expired":
                try:
                    self._repo.marcar_pago_expirado(sid)
                except Exception:
                    pass

        return (
            {
                "pagado": pagado,
                "ownerUserId": owner_user_id,
                "plan": info_suscripcion["plan"] if info_suscripcion else "free",
                "fechaInicio": info_suscripcion.get("fechaInicio") if info_suscripcion else None,
                "fechaFin": info_suscripcion.get("fechaFin") if info_suscripcion else None,
                "diasRestantes": info_suscripcion.get("diasRestantes", 0) if info_suscripcion else 0,
                "stripeSubscriptionId": sub_id,
                "estado": payment_status,
            },
            None,
            200,
        )

    def reconciliar_pagos_pendientes_usuario(
        self,
        id_usuario: int,
        stripe_module: Any = None,
    ) -> Optional[Dict[str, Any]]:
        """
        Revisa los últimos checkouts pendientes de la usuaria en Stripe.
        Si encuentra uno pagado, activa inmediatamente su suscripción en BD.
        """
        if not self._stripe_secret_provider():
            return None

        try:
            pendientes = self._repo.obtener_pagos_pendientes_usuario(int(id_usuario), limite=5)
        except Exception:
            return None

        if not pendientes:
            return None

        for p in pendientes:
            sid = p["stripeSessionId"]
            try:
                res, err, _ = self.reconciliar_pago_por_session_id(
                    sid,
                    expected_user_id=int(id_usuario),
                    require_pending_record_if_unauth=False,
                    stripe_module=stripe_module,
                )
                if not err and res and res.get("pagado"):
                    return res
            except Exception:
                continue
        return None

