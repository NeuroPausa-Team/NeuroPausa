from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import os
import sys
import threading
import time
import unittest
from unittest.mock import patch

os.environ["RATE_LIMIT_ENABLED"] = "false"

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ROOT_DIR = os.path.dirname(BACKEND_DIR)
sys.path.insert(0, BACKEND_DIR)

import psycopg2
import app as backend_app
from database.conexion import _PooledConnection, PoolTimeoutError


class _FakeSelect1Cursor:
    def __init__(self, should_fail=False, delay=0.005):
        self.should_fail = should_fail
        self.delay = delay
        self.executed_sql = []

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def execute(self, sql, params=None):
        self.executed_sql.append(sql.strip())
        if self.delay:
            time.sleep(self.delay)
        if self.should_fail:
            raise psycopg2.OperationalError("Supabase connection refused")

    def fetchone(self):
        return (1,)


class _FakeRawPoolConn:
    def __init__(self, idx, should_fail=False, delay=0.005):
        self.idx = idx
        self.should_fail = should_fail
        self.delay = delay
        self.closed = 0
        self.info = type("Info", (), {"transaction_status": psycopg2.extensions.TRANSACTION_STATUS_IDLE})()
        self.last_cursor = None

    def cursor(self):
        self.last_cursor = _FakeSelect1Cursor(should_fail=self.should_fail, delay=self.delay)
        return self.last_cursor

    def rollback(self):
        pass


class _BoundedFakePool:
    def __init__(self, maxconn=5, should_fail=False, delay=0.005):
        self.maxconn = maxconn
        self._lock = threading.Lock()
        self._available = [_FakeRawPoolConn(i, should_fail=should_fail, delay=delay) for i in range(maxconn)]
        self._sem = threading.BoundedSemaphore(maxconn)
        self.max_in_use = 0
        self.executed_select1 = 0

    def getconn(self):
        with self._lock:
            if not self._available:
                raise RuntimeError("Pool exhausted!")
            conn = self._available.pop()
            in_use = self.maxconn - len(self._available)
            if in_use > self.max_in_use:
                self.max_in_use = in_use
            return conn

    def putconn(self, conn, close=False):
        with self._lock:
            if conn.last_cursor and "SELECT 1;" in conn.last_cursor.executed_sql:
                self.executed_select1 += 1
            self._available.append(conn)

    def acquire(self):
        if not self._sem.acquire(timeout=10.0):
            raise PoolTimeoutError("timeout")
        try:
            raw = self.getconn()
            return _PooledConnection(raw, self, self._sem)
        except Exception:
            self._sem.release()
            raise


class RNFRendimientoDisponibilidadTests(unittest.TestCase):
    def setUp(self):
        backend_app.app.config["TESTING"] = True
        self.client = backend_app.app.test_client()

    def test_rnf01_latencia_menor_1500ms_y_header_response_time(self):
        pool = _BoundedFakePool(maxconn=5, delay=0.002)
        with patch.object(backend_app, "get_connection", side_effect=pool.acquire):
            inicio = time.perf_counter()
            res = self.client.get("/health")
            elapsed = time.perf_counter() - inicio

        self.assertEqual(res.status_code, 200)
        self.assertLess(elapsed, 1.5)
        self.assertIn("X-Response-Time-Ms", res.headers)
        self.assertLess(float(res.headers["X-Response-Time-Ms"]), 1500.0)

    def test_rnf02_health_verifica_select_1_y_responde_200_o_503(self):
        # Caso 1: Supabase OK -> 200 OK (GET y HEAD)
        pool_ok = _BoundedFakePool(maxconn=3, should_fail=False, delay=0.0)
        with patch.object(backend_app, "get_connection", side_effect=pool_ok.acquire):
            res_get = self.client.get("/health")
            res_head = self.client.head("/health")

        self.assertEqual(res_get.status_code, 200)
        self.assertEqual(res_head.status_code, 200)
        data = res_get.get_json()
        self.assertEqual(data["status"], "ok")
        self.assertEqual(data["database"], "ok")
        self.assertIn("latencyMs", data)
        self.assertIn("no-store", res_get.headers.get("Cache-Control", ""))
        self.assertEqual(pool_ok.executed_select1, 2)

        # Caso 2: Supabase caído -> 503 Service Unavailable (nunca 500 ni falso 200)
        pool_err = _BoundedFakePool(maxconn=3, should_fail=True, delay=0.0)
        with patch.object(backend_app, "get_connection", side_effect=pool_err.acquire):
            res_err = self.client.get("/health")

        self.assertEqual(res_err.status_code, 503)
        self.assertEqual(res_err.get_json()["database"], "error")

    def test_rnf03_60_peticiones_concurrentes_en_health_sin_500_ni_agotar_pool(self):
        total = 60  # >= 50 peticiones concurrentes requeridas
        maxconn = 5  # Presupuesto por worker para Supabase Transaction Pooler (puerto 6543)
        pool = _BoundedFakePool(maxconn=maxconn, should_fail=False, delay=0.005)

        def hit_health(_):
            c = backend_app.app.test_client()
            resp = c.get("/health")
            return resp.status_code

        with patch.object(backend_app, "get_connection", side_effect=pool.acquire):
            inicio = time.perf_counter()
            with ThreadPoolExecutor(max_workers=total) as ex:
                statuses = list(ex.map(hit_health, range(total)))
            duracion = time.perf_counter() - inicio

        conteo = Counter(statuses)
        self.assertEqual(conteo[200], total, f"Respuestas inesperadas en /health: {conteo}")
        self.assertEqual(conteo[500], 0)
        self.assertLessEqual(pool.max_in_use, maxconn)
        self.assertEqual(len(pool._available), maxconn)  # 0 fugas de conexiones
        self.assertLess(duracion, 5.0)

    def test_rnf04_produccion_gunicorn_wsgi_y_bloqueo_werkzeug(self):
        # 1. wsgi.py expone app WSGI válida
        import wsgi
        self.assertIs(wsgi.app, backend_app.app)

        # 2. gunicorn.conf.py configurado con gthread y preload_app=False
        import importlib.util
        spec = importlib.util.spec_from_file_location("gunicorn_conf", os.path.join(BACKEND_DIR, "gunicorn.conf.py"))
        gconf = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(gconf)
        self.assertEqual(gconf.worker_class, "gthread")
        self.assertFalse(gconf.preload_app)
        self.assertGreaterEqual(gconf.workers, 1)
        self.assertGreaterEqual(gconf.threads, 2)

        # 3. render.yaml y Procfile ejecutan gunicorn (nunca werkzeug / app.py)
        with open(os.path.join(ROOT_DIR, "render.yaml"), "r", encoding="utf-8") as f:
            render_txt = f.read()
        self.assertIn("gunicorn -c gunicorn.conf.py wsgi:app", render_txt)
        self.assertIn("healthCheckPath: /health", render_txt)

        with open(os.path.join(BACKEND_DIR, "Procfile"), "r", encoding="utf-8") as f:
            proc_txt = f.read()
        self.assertIn("gunicorn -c gunicorn.conf.py wsgi:app", proc_txt)

        # 4. _validar_servidor_desarrollo bloquea Werkzeug cuando IS_PRODUCTION=True
        with patch.object(backend_app, "IS_PRODUCTION", True):
            with self.assertRaises(RuntimeError):
                backend_app._validar_servidor_desarrollo()


if __name__ == "__main__":
    unittest.main(verbosity=2)
