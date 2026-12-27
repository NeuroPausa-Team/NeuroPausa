import os

# RNF-01, RNF-03, RNF-04: Configuración WSGI de producción con Gunicorn para Render
bind = f"0.0.0.0:{os.getenv('PORT', '5000')}"

# 2 workers x 4 threads = 8 peticiones en paralelo por instancia (seguro en 512 MB RAM)
# Combinado con DB_POOL_MAX=5 por worker -> máx. 10 conexiones hacia Supabase Pooler (puerto 6543)
workers = int(os.getenv("WEB_CONCURRENCY", "2"))
threads = int(os.getenv("GUNICORN_THREADS", "4"))
worker_class = "gthread"

# Nunca precargar la app antes de fork para no compartir sockets SSL de psycopg2 entre workers
preload_app = False

# Cola de conexiones pendientes en el socket del SO para absorber picos de 50-100+ peticiones
backlog = 2048

timeout = int(os.getenv("GUNICORN_TIMEOUT", "60"))
graceful_timeout = int(os.getenv("GUNICORN_GRACEFUL_TIMEOUT", "30"))
keepalive = 5

# En contenedores Linux (Render), usar memoria compartida para heartbeats evita bloqueos de I/O
if os.path.isdir("/dev/shm"):
    worker_tmp_dir = "/dev/shm"

# Confiar en headers X-Forwarded-* del reverse proxy de Render
forwarded_allow_ips = "*"

# Reciclaje periódico de workers para prevenir fugas de memoria a largo plazo
max_requests = 1000
max_requests_jitter = 100

accesslog = "-"
errorlog = "-"
loglevel = os.getenv("LOG_LEVEL", "info")
