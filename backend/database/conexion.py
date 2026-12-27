import os
import sys
import threading
import psycopg2
from psycopg2 import pool
from dotenv import load_dotenv

# Carga las variables del archivo .env
load_dotenv(os.path.join(os.path.dirname(__file__), '..', '.env'))

_BACKEND_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
if _BACKEND_DIR not in sys.path:
    sys.path.insert(0, _BACKEND_DIR)

from services.security_privacy_service import asegurar_ssl_database_url


class PoolTimeoutError(TimeoutError):
    """Se lanza cuando todas las conexiones del pool están ocupadas y vence el timeout."""


class _PooledConnection:
    """
    Proxy sobre una conexión de psycopg2 que al llamar .close()
    la devuelve al pool en lugar de cerrar el socket TCP/SSL.
    Mantiene 100% compatibilidad con el resto del backend.
    """

    def __init__(self, raw_conn, db_pool, semaphore):
        self._conn = raw_conn
        self._pool = db_pool
        self._semaphore = semaphore
        self._released = False

    def __getattr__(self, name):
        return getattr(self._conn, name)

    def close(self):
        if self._released:
            return
        self._released = True
        try:
            if self._conn.closed:
                self._pool.putconn(self._conn, close=True)
            else:
                # Limpiar cualquier transacción pendiente antes de devolverla
                if self._conn.info.transaction_status != psycopg2.extensions.TRANSACTION_STATUS_IDLE:
                    self._conn.rollback()
                self._pool.putconn(self._conn)
        except Exception:
            try:
                self._pool.putconn(self._conn, close=True)
            except Exception:
                pass
        finally:
            self._semaphore.release()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        if exc_type:
            try:
                self._conn.rollback()
            except Exception:
                pass
        self.close()


class DatabasePool:
    """
    Patrón Singleton + Object Pool (ThreadedConnectionPool) con semáforo de cola.
    - Reutiliza conexiones abiertas hacia PostgreSQL/Supabase.
    - Cuando todas las conexiones están ocupadas, espera ordenadamente hasta
      DB_POOL_TIMEOUT segundos en lugar de fallar inmediatamente con PoolError.
    """

    _instance = None
    _lock = threading.Lock()

    def __new__(cls):
        if cls._instance is None:
            with cls._lock:
                if cls._instance is None:
                    cls._instance = super().__new__(cls)
                    cls._instance._pool = None
                    cls._instance._semaphore = None
                    cls._instance._pool_timeout = 15.0
        return cls._instance

    def _init_pool(self):
        if self._pool is None:
            with self._lock:
                if self._pool is None:
                    database_url = os.getenv("DATABASE_URL")
                    if not database_url:
                        raise ValueError("No se encontró DATABASE_URL en el archivo .env")
                    # RNF-06: Garantizar cifrado TLS en conexiones remotas a Supabase/PostgreSQL
                    database_url_tls = asegurar_ssl_database_url(database_url)
                    # Límite seguro por worker para el Transaction Pooler de Supabase (puerto 6543)
                    # Con 2 workers Gunicorn x 5 conexiones = máx. 10 conexiones simultáneas al pooler.
                    minconn = max(1, int(os.getenv("DB_POOL_MIN", "1")))
                    maxconn = max(minconn, int(os.getenv("DB_POOL_MAX", "5")))
                    # RNF-15: Consistencia de zona horaria America/Lima (UTC-5) en todas las conexiones
                    db_timezone = (os.getenv("DB_TIMEZONE") or "America/Lima").strip()
                    self._pool_timeout = float(os.getenv("DB_POOL_TIMEOUT", "15"))
                    self._semaphore = threading.BoundedSemaphore(maxconn)
                    self._pool = pool.ThreadedConnectionPool(
                        minconn=minconn,
                        maxconn=maxconn,
                        dsn=database_url_tls,
                        connect_timeout=int(os.getenv("DB_CONNECT_TIMEOUT", "8")),
                        options=f"-c timezone={db_timezone}",
                        keepalives=1,
                        keepalives_idle=30,
                        keepalives_interval=10,
                        keepalives_count=5,
                    )

    def acquire(self):
        self._init_pool()
        acquired = self._semaphore.acquire(timeout=self._pool_timeout)
        if not acquired:
            raise PoolTimeoutError(
                "El servidor está atendiendo muchas solicitudes. Intenta nuevamente en unos segundos."
            )
        try:
            raw_conn = self._pool.getconn()
            # Verificar si la conexión sigue viva; si el servidor la cerró, reemplazarla
            if raw_conn.closed:
                self._pool.putconn(raw_conn, close=True)
                raw_conn = self._pool.getconn()
            return _PooledConnection(raw_conn, self._pool, self._semaphore)
        except Exception:
            self._semaphore.release()
            raise


    def reset(self):
        """Cierra y reinicia el pool (útil tras fork o en pruebas aisladas)."""
        with self._lock:
            if self._pool is not None:
                try:
                    self._pool.closeall()
                except Exception:
                    pass
                self._pool = None
                self._semaphore = None


_db_pool = DatabasePool()


def get_connection():
    return _db_pool.acquire()
