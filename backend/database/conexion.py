import os
import threading
import psycopg2
from psycopg2 import pool
from dotenv import load_dotenv

# Carga las variables del archivo .env
load_dotenv(os.path.join(os.path.dirname(__file__), '..', '.env'))


class _PooledConnection:
    """
    Proxy sobre una conexión de psycopg2 que al llamar .close()
    la devuelve al pool en lugar de cerrar el socket TCP/SSL.
    Mantiene 100% compatibilidad con el resto del backend.
    """

    def __init__(self, raw_conn, db_pool):
        self._conn = raw_conn
        self._pool = db_pool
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
    Patrón Singleton + Object Pool (ThreadedConnectionPool).
    Reutiliza conexiones abiertas hacia PostgreSQL/Supabase evitando
    el costo de handshake TCP + TLS en cada petición HTTP.
    """

    _instance = None
    _lock = threading.Lock()

    def __new__(cls):
        if cls._instance is None:
            with cls._lock:
                if cls._instance is None:
                    cls._instance = super().__new__(cls)
                    cls._instance._pool = None
        return cls._instance

    def _init_pool(self):
        if self._pool is None:
            with self._lock:
                if self._pool is None:
                    database_url = os.getenv("DATABASE_URL")
                    if not database_url:
                        raise ValueError("No se encontró DATABASE_URL en el archivo .env")
                    self._pool = pool.ThreadedConnectionPool(
                        minconn=1,
                        maxconn=10,
                        dsn=database_url,
                        connect_timeout=10,
                        keepalives=1,
                        keepalives_idle=30,
                        keepalives_interval=10,
                        keepalives_count=5,
                    )

    def acquire(self):
        self._init_pool()
        raw_conn = self._pool.getconn()
        # Verificar si la conexión sigue viva; si el servidor la cerró, reemplazarla
        if raw_conn.closed:
            self._pool.putconn(raw_conn, close=True)
            raw_conn = self._pool.getconn()
        return _PooledConnection(raw_conn, self._pool)

def get_connection():
    database_url = os.getenv("DATABASE_URL")
    if not database_url:
        raise ValueError("No se encontró DATABASE_URL en el archivo .env")
    return psycopg2.connect(database_url)
