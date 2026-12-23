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

def get_connection():
    database_url = os.getenv("DATABASE_URL")
    if not database_url:
        raise ValueError("No se encontró DATABASE_URL en el archivo .env")
    return psycopg2.connect(database_url)
