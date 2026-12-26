import os

# Configuración de Gunicorn optimizada para concurrencia en Render / contenedores
bind = f"0.0.0.0:{os.getenv('PORT', '5000')}"

# 2 workers x 4 threads = 8 peticiones ejecutándose en paralelo (seguro en 512 MB RAM)
# Ajustable con WEB_CONCURRENCY y GUNICORN_THREADS según el plan del servidor
workers = int(os.getenv("WEB_CONCURRENCY", "2"))
threads = int(os.getenv("GUNICORN_THREADS", "4"))
worker_class = "gthread"

# Cola de conexiones pendientes en el socket del SO para absorber picos de 100+ usuarios
backlog = 2048

timeout = int(os.getenv("GUNICORN_TIMEOUT", "60"))
keepalive = 5

# Reciclaje periódico de workers para prevenir fugas de memoria a largo plazo
max_requests = 1000
max_requests_jitter = 100

accesslog = "-"
errorlog = "-"
loglevel = os.getenv("LOG_LEVEL", "info")
