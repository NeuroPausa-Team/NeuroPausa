import datetime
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
                        CreadoEn TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                        ConfirmadoEn TIMESTAMPTZ
                    )
                    """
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

    def registrar_pago_pendiente(self, id_usuario: int, stripe_session_id: str, plan: str) -> None:
        if not stripe_session_id:
            return
        plan_norm = normalizar_plan_stripe(plan)
        with self._get_connection() as conn:
            with conn.cursor() as cursor:
                self.asegurar_esquema(conn, cursor)
                cursor.execute(
                    """
                    INSERT INTO PagoPendienteStripe (StripeSessionId, IdUsuario, Plan, Estado, CreadoEn)
                    VALUES (%s, %s, %s, 'pendiente', NOW())
                    ON CONFLICT (StripeSessionId) DO UPDATE SET
                        Plan = EXCLUDED.Plan
                    """,
                    (stripe_session_id, int(id_usuario), plan_norm),
                )
            conn.commit()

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
