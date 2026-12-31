import re
import threading
import time
from collections import defaultdict, deque
from functools import wraps
from typing import Callable, Deque, Dict, Iterable, Optional, Tuple
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from flask import jsonify, request
from werkzeug.security import generate_password_hash


# ===========================================================
# RNF-05: Hashing seguro de contraseñas (scrypt explícito)
# ===========================================================

HASH_METHOD_SEGURA = "scrypt"
PREFIJOS_HASH_SEGUROS = ("scrypt:", "pbkdf2:sha256:", "$2a$", "$2b$", "$2y$")


def hash_password_seguro(password: str) -> str:
    """Genera un hash criptográfico fuerte con scrypt (nunca texto plano)."""
    if not isinstance(password, str) or not password:
        raise ValueError("La contraseña no puede estar vacía")
    return generate_password_hash(password, method=HASH_METHOD_SEGURA)


def es_hash_seguro(password_hash: Optional[str]) -> bool:
    """Verifica que un valor almacenado corresponda a un hash seguro y no a texto plano."""
    if not isinstance(password_hash, str):
        return False
    return password_hash.startswith(PREFIJOS_HASH_SEGUROS) and len(password_hash) >= 40


# ===========================================================
# RNF-06: Garantía de TLS / HTTPS para conexiones a Supabase
# ===========================================================

HOSTS_LOCALES = {"localhost", "127.0.0.1", "::1"}


def asegurar_ssl_database_url(database_url: str) -> str:
    """
    Fuerza sslmode=require en cadenas de conexión PostgreSQL/Supabase remotas
    para garantizar transporte cifrado TLS (RNF-06).
    """
    url = (database_url or "").strip()
    if not url:
        return url

    parsed = urlparse(url)
    host = (parsed.hostname or "").strip().lower()
    if not host or host in HOSTS_LOCALES:
        return url

    query_params = dict(parse_qsl(parsed.query, keep_blank_values=True))
    sslmode_actual = (query_params.get("sslmode") or "").strip().lower()
    if sslmode_actual not in {"require", "verify-ca", "verify-full"}:
        query_params["sslmode"] = "require"
        nueva_query = urlencode(query_params)
        return urlunparse(parsed._replace(query=nueva_query))
    return url


# ===========================================================
# RNF-08: Control estricto de CORS y validación de Origin
# ===========================================================

PROD_ALLOWED_ORIGINS: Tuple[str, ...] = (
    "https://neuropausa-team.github.io",
)

DEV_ALLOWED_ORIGINS: Tuple[str, ...] = (
    "http://127.0.0.1:5501",
    "http://localhost:5501",
    "http://127.0.0.1:5500",
    "http://localhost:5500",
    "http://127.0.0.1:8000",
    "http://localhost:8000",
)

ALLOWED_ORIGINS: Tuple[str, ...] = PROD_ALLOWED_ORIGINS + DEV_ALLOWED_ORIGINS

PROD_ALLOWED_ORIGINS_SET = frozenset(PROD_ALLOWED_ORIGINS)
ALLOWED_ORIGINS_SET = frozenset(ALLOWED_ORIGINS)

DEFAULT_PROD_ORIGIN = "https://neuropausa-team.github.io"
DEFAULT_DEV_ORIGIN = "http://127.0.0.1:5501"
GITHUB_PAGES_SUBPATH = "/NeuroPausa"


def get_allowed_origins(is_production: bool = False) -> Tuple[str, ...]:
    """En producción solo permite el dominio oficial (sin localhost/127.0.0.1)."""
    return PROD_ALLOWED_ORIGINS if is_production else ALLOWED_ORIGINS


def es_origen_permitido(origin: Optional[str], is_production: bool = False) -> bool:
    if not origin:
        return False
    limpio = origin.strip().rstrip("/")
    permitidos = PROD_ALLOWED_ORIGINS_SET if is_production else ALLOWED_ORIGINS_SET
    return limpio in permitidos


def obtener_origen_permitido(origin: Optional[str], is_production: bool = False) -> str:
    """
    Devuelve el Origin si pertenece a la lista blanca estricta;
    de lo contrario devuelve el origen seguro por defecto (evita Open Redirect).
    """
    if es_origen_permitido(origin, is_production=is_production):
        return origin.strip().rstrip("/")
    return DEFAULT_PROD_ORIGIN if is_production else DEFAULT_DEV_ORIGIN


def construir_dashboard_url(origin: Optional[str], is_production: bool = False) -> str:
    """
    Construye la URL absoluta de retorno al dashboard respetando el subpath
    '/NeuroPausa' cuando el origen corresponde a GitHub Pages.
    """
    safe_origin = obtener_origen_permitido(origin, is_production=is_production)
    prefix = GITHUB_PAGES_SUBPATH if safe_origin == DEFAULT_PROD_ORIGIN else ""
    return f"{safe_origin}{prefix}/frontend/dashboard/presentation/pages/dashboard.html"


def validar_reset_base_url(url_raw: Optional[str]) -> str:
    """Valida que el enlace de recuperación apunte únicamente a un origen permitido."""
    default_url = f"{DEFAULT_PROD_ORIGIN}/NeuroPausa/frontend/auth/presentation/pages/recuperar.html"
    url = (url_raw or "").strip()
    if not url:
        return default_url
    parsed = urlparse(url)
    origin = f"{parsed.scheme}://{parsed.netloc}" if parsed.scheme and parsed.netloc else ""
    if es_origen_permitido(origin) and parsed.path.endswith("/recuperar.html"):
        return f"{origin}{parsed.path}"
    return default_url


# ===========================================================
# RNF-11: Rate Limiter en memoria de respaldo (sliding window)
# ===========================================================

_LIMIT_RE = re.compile(r"^\s*(\d+)\s+per\s+(second|minute|hour|day)s?\s*$", re.IGNORECASE)
_UNIT_SECONDS = {
    "second": 1,
    "minute": 60,
    "hour": 3600,
    "day": 86400,
}


class InMemoryRateLimiter:
    """
    Limitador de tasa por ventana deslizante usado como respaldo cuando
    Flask-Limiter no está instalado en el entorno local, garantizando
    cumplimiento consistente de RNF-11.
    """

    def __init__(self, enabled: bool = True, clock: Callable[[], float] = time.monotonic):
        self.enabled = enabled
        self._clock = clock
        self._lock = threading.Lock()
        self._hits: Dict[str, Deque[float]] = defaultdict(deque)

    def clear_all(self) -> None:
        with self._lock:
            self._hits.clear()

    @staticmethod
    def parse_rule(rule: str) -> Tuple[int, int]:
        m = _LIMIT_RE.match(rule or "")
        if not m:
            return 60, 60
        count = max(1, int(m.group(1)))
        window = _UNIT_SECONDS[m.group(2).lower()]
        return count, window

    def is_allowed(self, bucket_key: str, max_requests: int, window_seconds: int) -> bool:
        if not self.enabled:
            return True
        now = self._clock()
        cutoff = now - window_seconds
        with self._lock:
            q = self._hits[bucket_key]
            while q and q[0] <= cutoff:
                q.popleft()
            if len(q) >= max_requests:
                return False
            q.append(now)
            return True

    def limit(self, rule: str):
        max_req, window_sec = self.parse_rule(rule)

        def decorator(fn):
            @wraps(fn)
            def wrapper(*args, **kwargs):
                if self.enabled:
                    ip = request.remote_addr or "local"
                    key = f"{fn.__name__}:{ip}"
                    if not self.is_allowed(key, max_req, window_sec):
                        return jsonify({
                            "error": "Demasiadas solicitudes seguidas. Espera unos segundos e intenta nuevamente."
                        }), 429
                return fn(*args, **kwargs)
            return wrapper

        return decorator

    def exempt(self, fn):
        return fn


# ===========================================================
# RNF-12: Rutas con datos sensibles de salud (no-store obligatorio)
# ===========================================================

PREFIJOS_DATOS_SENSIBLES: Tuple[str, ...] = (
    "/api/diario",
    "/api/registrar-diario",
    "/api/indicadores-salud",
    "/api/resumen-salud-pdf",
    "/api/perfil-datos",
    "/api/actualizar-perfil",
    "/api/exportar-datos",
    "/api/mis-citas",
    "/api/citas/",
    "/api/resumen-inicio",
    "/api/privacidad/",
    "/api/doctor/",
    "/api/usuario-actual",
)


def es_ruta_datos_sensibles(path: Optional[str]) -> bool:
    p = (path or "").strip()
    return any(p.startswith(prefijo) for prefijo in PREFIJOS_DATOS_SENSIBLES)
