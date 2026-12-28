"""
Prueba de concurrencia (100 usuarios/peticiones simultáneas) para NeuroPausa.

Modos de uso:
  1. Prueba local aislada (sin tocar Supabase ni enviar correos reales):
       python backend/test_concurrencia.py
  2. Prueba HTTP contra un servidor levantado (ej. Gunicorn o Render staging):
       python backend/test_concurrencia.py --url http://127.0.0.1:5000 --requests 100
"""

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
import os
import sys
import threading
import time
import urllib.request
import urllib.error

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import psycopg2
from database.conexion import DatabasePool, _PooledConnection, PoolTimeoutError


# ===========================================================
# 1. PRUEBA DEL POOL CON SEMÁFORO (100 HILOS, MAXCONN=5)
# ===========================================================

class _FakeRawConn:
    def __init__(self, idx):
        self.idx = idx
        self.closed = 0
        self.info = type("Info", (), {"transaction_status": psycopg2.extensions.TRANSACTION_STATUS_IDLE})()

    def rollback(self):
        pass


class _FakePsycopgPool:
    def __init__(self, maxconn):
        self._lock = threading.Lock()
        self._available = [_FakeRawConn(i) for i in range(maxconn)]

    def getconn(self):
        with self._lock:
            if not self._available:
                raise RuntimeError("PoolError: connection pool exhausted")
            return self._available.pop()

    def putconn(self, conn, close=False):
        with self._lock:
            self._available.append(conn)


def test_pool_100_hilos():
    maxconn = 5
    total_requests = 100
    fake_pool = _FakePsycopgPool(maxconn=maxconn)
    semaphore = threading.BoundedSemaphore(maxconn)

    def acquire():
        if not semaphore.acquire(timeout=10.0):
            raise PoolTimeoutError("timeout")
        try:
            raw = fake_pool.getconn()
            return _PooledConnection(raw, fake_pool, semaphore)
        except Exception:
            semaphore.release()
            raise

    errores = []

    def worker(i):
        try:
            with acquire() as conn:
                time.sleep(0.01)  # Simula latencia de consulta SQL (10 ms)
                if i % 10 == 0:
                    raise ValueError("Error simulado en consulta")
        except ValueError:
            # Esperado: la conexión debe haberse devuelto al pool igual
            pass
        except Exception as e:
            errores.append(e)

    inicio = time.perf_counter()
    with ThreadPoolExecutor(max_workers=total_requests) as ex:
        futs = [ex.submit(worker, i) for i in range(total_requests)]
        for f in as_completed(futs):
            f.result()
    duracion = time.perf_counter() - inicio

    assert not errores, f"Fallaron {len(errores)} peticiones en el pool: {errores[:3]}"
    assert len(fake_pool._available) == maxconn, (
        f"Fuga de conexiones detectada: disponibles={len(fake_pool._available)}/{maxconn}"
    )
    print(f"[OK] Pool con semaforo: {total_requests} hilos simultaneos sobre maxconn={maxconn} en {duracion:.2f}s (0 fugas, 0 PoolError)")


# ===========================================================
# 2. PRUEBA DE 100 REGISTROS CONCURRENTES EN FLASK
# ===========================================================

def test_100_registros_concurrentes():
    os.environ["RATE_LIMIT_ENABLED"] = "false"
    import app as app_module

    correos_guardados = set()
    db_lock = threading.Lock()
    correos_enviados = []

    class _MockCursor:
        def __init__(self):
            self._result = None

        def execute(self, sql, params=None):
            sql_low = sql.lower()
            if "from usuario where lower(correo)" in sql_low:
                correo = params[0].lower()
                with db_lock:
                    self._result = (1,) if correo in correos_guardados else None
            elif "from rol where nombrerol" in sql_low:
                self._result = (2,)
            elif "insert into usuario" in sql_low:
                correo = params[1].lower()
                # Pequeña pausa para forzar condición de carrera real entre hilos
                time.sleep(0.005)
                with db_lock:
                    if correo in correos_guardados:
                        raise psycopg2.IntegrityError("duplicate key value violates unique constraint")
                    correos_guardados.add(correo)

        def fetchone(self):
            return self._result

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

    class _MockConn:
        def cursor(self):
            return _MockCursor()

        def commit(self):
            pass

        def rollback(self):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

    orig_get_conn = app_module.get_connection
    orig_send_email_async = app_module.enviar_bienvenida_async

    # Simula un envío lento (1.5s) en segundo plano para comprobar que /api/registrar NO se bloquea
    mock_email_executor = ThreadPoolExecutor(max_workers=4, thread_name_prefix="mock-email")

    def fake_send_email_async(correo, nombre):
        def _job():
            time.sleep(1.5)
            correos_enviados.append(correo)
        mock_email_executor.submit(_job)

    app_module.get_connection = lambda: _MockConn()
    app_module.enviar_bienvenida_async = fake_send_email_async

    try:
        # Escenario A: 100 peticiones simultáneas con el MISMO correo (race condition)
        def post_registro(correo):
            client = app_module.app.test_client()
            resp = client.post(
                "/api/registrar",
                json={
                    "nombre": "Ana",
                    "apellidos": "Perez",
                    "correo": correo,
                    "password": "Password123",
                    "confirmPassword": "Password123",
                },
            )
            return resp.status_code

        inicio = time.perf_counter()
        with ThreadPoolExecutor(max_workers=100) as ex:
            statuses_mismo = list(ex.map(post_registro, ["duplicado@neuropausa.test"] * 100))
        duracion_a = time.perf_counter() - inicio
        conteo_a = Counter(statuses_mismo)

        assert conteo_a[201] == 1, f"Debió crearse exactamente 1 usuario, resultado: {conteo_a}"
        assert conteo_a[500] == 0, f"Hubo errores 500 en registros duplicados concurrentes: {conteo_a}"
        assert duracion_a < 10.0, f"El envío de correo bloqueó el endpoint ({duracion_a:.2f}s)"
        print(
            f"[OK] 100 registros simultaneos con mismo correo: {dict(conteo_a)} en {duracion_a:.2f}s (0 errores 500)"
        )

        # Escenario B: 100 usuarios distintos registrándose al mismo tiempo
        correos_unicos = [f"user{i}@neuropausa.test" for i in range(100)]
        inicio = time.perf_counter()
        with ThreadPoolExecutor(max_workers=100) as ex:
            statuses_distintos = list(ex.map(post_registro, correos_unicos))
        duracion_b = time.perf_counter() - inicio
        conteo_b = Counter(statuses_distintos)

        assert conteo_b[201] == 100, f"No se registraron los 100 usuarios: {conteo_b}"
        print(
            f"[OK] 100 usuarios distintos simultaneos: {dict(conteo_b)} en {duracion_b:.2f}s (correos en segundo plano)"
        )
    finally:
        app_module.get_connection = orig_get_conn
        app_module.enviar_bienvenida_async = orig_send_email_async
        mock_email_executor.shutdown(wait=False, cancel_futures=True)


# ===========================================================
# 3. PRUEBA HTTP REAL CONTRA SERVIDOR EN EJECUCIÓN (--url)
# ===========================================================

def test_http_endpoint(base_url, total_requests):
    target = f"{base_url.rstrip('/')}/health"

    def hit(_):
        try:
            with urllib.request.urlopen(target, timeout=15) as r:
                return r.status
        except urllib.error.HTTPError as e:
            return e.code
        except Exception:
            return 0

    inicio = time.perf_counter()
    with ThreadPoolExecutor(max_workers=total_requests) as ex:
        statuses = list(ex.map(hit, range(total_requests)))
    duracion = time.perf_counter() - inicio
    conteo = Counter(statuses)
    print(f"[HTTP] {total_requests} peticiones concurrentes a {target}: {dict(conteo)} en {duracion:.2f}s")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Prueba de concurrencia NeuroPausa")
    parser.add_argument("--url", help="URL base de un servidor en ejecución (ej. http://127.0.0.1:5000)")
    parser.add_argument("--requests", type=int, default=100, help="Número de peticiones simultáneas")
    args = parser.parse_args()

    if args.url:
        test_http_endpoint(args.url, args.requests)
    else:
        test_pool_100_hilos()
        test_100_registros_concurrentes()
