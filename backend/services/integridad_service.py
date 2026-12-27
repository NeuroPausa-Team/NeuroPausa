"""
Módulo de Integridad de Datos, Concurrencia y Consistencia de Zona Horaria
- RNF-13: Índices únicos en PostgreSQL/Supabase (idx_usuario_correo_lower, idx_cita_doctor_fecha_activa)
- RNF-14: Transacciones atómicas con bloqueo transaccional y rollback garantizado
- RNF-15: Consistencia estricta de zona horaria America/Lima (UTC-5)
"""

from contextlib import contextmanager
import datetime
import hashlib
import threading
import time
from typing import Any, Callable, Dict, Iterator, Optional, Tuple
import psycopg2


# ===========================================================
# RNF-15: CONSISTENCIA DE ZONA HORARIA (America/Lima, UTC-5)
# ===========================================================

NOMBRE_TZ_LIMA = "America/Lima"
TZ_LIMA = datetime.timezone(datetime.timedelta(hours=-5), name=NOMBRE_TZ_LIMA)


def ahora_lima_aware() -> datetime.datetime:
    """Retorna la fecha y hora actual de Perú (America/Lima, UTC-5) con tzinfo."""
    return datetime.datetime.now(TZ_LIMA)


def ahora_lima() -> datetime.datetime:
    """
    Retorna la fecha y hora actual de Perú (America/Lima, UTC-5) sin tzinfo,
    consistente con columnas TIMESTAMP WITHOUT TIME ZONE en PostgreSQL.
    """
    return ahora_lima_aware().replace(tzinfo=None)


def hoy_lima() -> datetime.date:
    """Retorna la fecha calendario actual en Perú (America/Lima, UTC-5)."""
    return ahora_lima_aware().date()


def normalizar_datetime_lima(valor: Any) -> Tuple[Optional[datetime.datetime], Optional[str]]:
    """
    Convierte un string ISO-8601 o datetime (UTC, con offset o naive) a
    datetime naive en hora local de Perú (America/Lima, UTC-5).
    """
    if isinstance(valor, datetime.datetime):
        dt_val = valor
    elif isinstance(valor, str) and valor.strip():
        texto = valor.strip()
        if texto.endswith("Z") or texto.endswith("z"):
            texto = texto[:-1] + "+00:00"
        try:
            dt_val = datetime.datetime.fromisoformat(texto)
        except ValueError:
            return None, "Formato de fecha y hora inválido"
    else:
        return None, "Formato de fecha y hora inválido"

    if dt_val.tzinfo is not None:
        dt_local = dt_val.astimezone(TZ_LIMA).replace(tzinfo=None)
    else:
        dt_local = dt_val

    return dt_local.replace(microsecond=0), None


def a_iso_lima(dt_val: Optional[datetime.datetime]) -> str:
    """Formatea un datetime naive o aware como ISO-8601 explícito en -05:00."""
    if not dt_val:
        return ""
    if dt_val.tzinfo is None:
        aware = dt_val.replace(tzinfo=TZ_LIMA)
    else:
        aware = dt_val.astimezone(TZ_LIMA)
    return aware.isoformat(timespec="seconds")


# ===========================================================
# RNF-13: ÍNDICES ÚNICOS DE INTEGRIDAD EN SUPABASE / POSTGRESQL
# ===========================================================

INDICE_USUARIO_CORREO = "idx_usuario_correo_lower"
INDICE_CITA_DOCTOR_ACTIVA = "idx_cita_doctor_fecha_activa"
INDICE_CITA_PACIENTE_ACTIVA = "idx_cita_paciente_fecha_activa"

DDL_INDICES_INTEGRIDAD: Tuple[str, ...] = (
    f"""
    CREATE UNIQUE INDEX IF NOT EXISTS {INDICE_USUARIO_CORREO}
    ON Usuario (LOWER(Correo))
    """,
    f"""
    CREATE UNIQUE INDEX IF NOT EXISTS {INDICE_CITA_DOCTOR_ACTIVA}
    ON Cita (DNIDoctor, FechaHoraCita)
    WHERE COALESCE(Estado, 'Programada') <> 'Cancelada'
    """,
    f"""
    CREATE UNIQUE INDEX IF NOT EXISTS {INDICE_CITA_PACIENTE_ACTIVA}
    ON Cita (DNIPaciente, FechaHoraCita)
    WHERE COALESCE(Estado, 'Programada') <> 'Cancelada'
    """,
)


def clasificar_error_integridad(exc: Exception) -> Tuple[str, str]:
    """
    Traduce errores de unicidad (PostgreSQL 23505 / IntegrityError)
    a un código de conflicto y mensaje amigable para la usuaria.
    """
    msg = str(exc or "").lower()
    if INDICE_USUARIO_CORREO in msg or "correo" in msg:
        return "correo", "Este correo ya está registrado"
    if "dnipaciente" in msg and "cita" not in msg:
        return "dni", "Este DNI ya está registrado"
    if INDICE_CITA_PACIENTE_ACTIVA in msg or "paciente" in msg:
        return "paciente", "Ya tienes otra cita confirmada en esa misma fecha y hora."
    if INDICE_CITA_DOCTOR_ACTIVA in msg or "doctor" in msg or "cita" in msg:
        return "doctor", "Este horario acaba de ser ocupado por otra reserva. Por favor elige otro bloque."
    return "duplicado", "Conflicto de integridad: el registro ya existe."


# ===========================================================
# RNF-14: TRANSACCIONES ATÓMICAS Y BLOQUEO ANTI-COLISIÓN
# ===========================================================

def calcular_llave_advisory_lock(clave: str) -> int:
    """Genera un entero firmado de 64 bits determinista para pg_advisory_xact_lock."""
    digest = hashlib.sha256((clave or "").encode("utf-8")).digest()
    val = int.from_bytes(digest[:8], byteorder="big", signed=True)
    return val


def adquirir_bloqueo_horario_xact(cursor, dni_doctor: str, fecha_hora_local: datetime.datetime) -> None:
    """
    RNF-14: Adquiere un bloqueo transaccional (pg_advisory_xact_lock) sobre
    (DNIDoctor, FechaHoraCita) que se libera automáticamente al hacer COMMIT o ROLLBACK.
    Serializa solicitudes simultáneas en el mismo milisegundo antes del INSERT/UPDATE.
    """
    llave = calcular_llave_advisory_lock(f"cita:{dni_doctor}:{fecha_hora_local.isoformat(timespec='minutes')}")
    cursor.execute("SELECT pg_advisory_xact_lock(%s)", (llave,))


PG_RETRYABLE_CODES = {"40001", "40P01"}  # serialization_failure, deadlock_detected


@contextmanager
def transaccion_atomica(
    connection_factory: Callable[[], Any],
    set_timezone: bool = True,
) -> Iterator[Tuple[Any, Any]]:
    """
    RNF-14 + RNF-15: Ejecuta una operación crítica dentro de una única transacción
    atómica en PostgreSQL con zona horaria America/Lima.
    - Si el bloque termina sin excepciones -> COMMIT atómico.
    - Si ocurre cualquier error -> ROLLBACK inmediato (cero estados inconsistentes).
    """
    conn = connection_factory()
    try:
        if hasattr(conn, "autocommit"):
            try:
                conn.autocommit = False
            except Exception:
                pass
        cursor = conn.cursor()
        try:
            if set_timezone:
                cursor.execute("SET LOCAL TIME ZONE 'America/Lima'")
            yield conn, cursor
            conn.commit()
        except Exception:
            try:
                conn.rollback()
            except Exception:
                pass
            raise
        finally:
            try:
                cursor.close()
            except Exception:
                pass
    finally:
        try:
            conn.close()
        except Exception:
            pass


def ejecutar_con_reintento_transaccional(
    fn: Callable[[], Any],
    max_reintentos: int = 3,
    espera_base_seg: float = 0.05,
) -> Any:
    """
    Reintenta automáticamente una transacción ante deadlock (40P01) o
    conflicto de serialización (40001) en PostgreSQL.
    """
    ultimo_error = None
    for intento in range(max(1, int(max_reintentos))):
        try:
            return fn()
        except psycopg2.Error as pg_err:
            code = getattr(pg_err, "pgcode", None)
            if code in PG_RETRYABLE_CODES and intento + 1 < max_reintentos:
                ultimo_error = pg_err
                time.sleep(espera_base_seg * (intento + 1))
                continue
            raise
    if ultimo_error:
        raise ultimo_error


class IntegridadDatosService:
    """
    Gestiona la creación idempotente y verificación de los índices únicos
    requeridos por RNF-13 en PostgreSQL / Supabase.
    """

    def __init__(self, connection_factory: Callable[[], Any]):
        self._get_connection = connection_factory
        self._indices_listos = False
        self._lock = threading.Lock()

    def asegurar_indices(self, conn=None, cursor=None) -> bool:
        if self._indices_listos:
            return True
        with self._lock:
            if self._indices_listos:
                return True
            own_conn = conn is None
            if own_conn:
                conn = self._get_connection()
                cursor = conn.cursor()
            try:
                for ddl in DDL_INDICES_INTEGRIDAD:
                    cursor.execute(ddl)
                if own_conn:
                    conn.commit()
                self._indices_listos = True
                return True
            except Exception:
                if own_conn:
                    try:
                        conn.rollback()
                    except Exception:
                        pass
                return False
            finally:
                if own_conn:
                    try:
                        cursor.close()
                    except Exception:
                        pass
                    try:
                        conn.close()
                    except Exception:
                        pass

    def verificar_indices(self) -> Dict[str, Any]:
        """Consulta pg_indexes para confirmar que los índices únicos RNF-13 existen en BD."""
        requeridos = [INDICE_USUARIO_CORREO, INDICE_CITA_DOCTOR_ACTIVA, INDICE_CITA_PACIENTE_ACTIVA]
        encontrados = set()
        zona_sesion = NOMBRE_TZ_LIMA
        with self._get_connection() as conn:
            with conn.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT indexname
                    FROM pg_indexes
                    WHERE indexname = ANY(%s)
                    """,
                    (requeridos,),
                )
                encontrados = {r[0] for r in cursor.fetchall() if r and r[0]}
                cursor.execute("SHOW TIME ZONE")
                tz_row = cursor.fetchone()
                if tz_row and tz_row[0]:
                    zona_sesion = str(tz_row[0])

        return {
            "indicesRequeridos": requeridos,
            "indicesPresentes": sorted(encontrados),
            "faltantes": [idx for idx in requeridos if idx not in encontrados],
            "integridadCompleta": all(idx in encontrados for idx in requeridos),
            "zonaHorariaBD": zona_sesion,
            "zonaHorariaApp": NOMBRE_TZ_LIMA,
            "ahoraLima": a_iso_lima(ahora_lima()),
        }
