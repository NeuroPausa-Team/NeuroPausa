import hashlib
import hmac
import json
import os
import secrets
import threading
import time
import urllib.parse
import urllib.request
from collections import defaultdict, deque
from typing import Any, Callable, Deque, Dict, Optional, Tuple


# ===========================================================
# DETECCIÓN DE ESCÁNERES, FUZZERS Y RUTAS TRAMPA (ANTI-BOTS / IA)
# ===========================================================

SCANNER_USER_AGENTS = (
    "sqlmap",
    "nikto",
    "nmap",
    "masscan",
    "wpscan",
    "dirbuster",
    "gobuster",
    "ffuf",
    "nuclei",
    "acunetix",
    "nessus",
    "openvas",
    "hydra",
    "medusa",
    "zgrab",
    "havij",
    "commix",
    "xsstrike",
    "dalfox",
    "wfuzz",
    "feroxbuster",
    "dirb/",
    "burpsuite",
    "arachni",
    "netsparker",
    "w3af",
)

MALICIOUS_PROBE_PREFIXES = (
    "/.env",
    "/.git",
    "/.svn",
    "/.hg",
    "/.aws",
    "/wp-admin",
    "/wp-login",
    "/wp-content",
    "/wp-includes",
    "/xmlrpc.php",
    "/phpmyadmin",
    "/pma",
    "/adminer",
    "/cgi-bin",
    "/actuator",
    "/vendor/phpunit",
    "/boaform",
    "/etc/passwd",
    "/server-status",
)

MALICIOUS_PROBE_SUBSTRINGS = (
    "../",
    "..\\",
    "%2e%2e",
    "/etc/passwd",
    "union select",
    "<script",
    "javascript:",
    "wlwmanifest.xml",
)


def is_scanner_user_agent(user_agent: Optional[str]) -> bool:
    ua = (user_agent or "").strip().lower()
    if not ua:
        return False
    return any(sig in ua for sig in SCANNER_USER_AGENTS)


def is_malicious_probe_path(path: Optional[str], query_string: Optional[str] = "") -> bool:
    p = (path or "").strip().lower()
    q = (query_string or "").strip().lower()
    if any(p.startswith(prefix) for prefix in MALICIOUS_PROBE_PREFIXES):
        return True
    combined = f"{p}?{q}" if q else p
    return any(sub in combined for sub in MALICIOUS_PROBE_SUBSTRINGS)


# ===========================================================
# REPUTACIÓN DE IP Y AUTO-BANEO PROGRESIVO POR STRIKES
# ===========================================================

class IPReputationGuard:
    """
    Registra strikes por comportamiento malicioso (escáneres, honeypot,
    sondeo de rutas sensibles, intentos PoW inválidos) y aplica bloqueo
    temporal automático de IP.
    """

    def __init__(
        self,
        max_strikes: int = 6,
        strike_window_seconds: int = 600,
        ban_seconds: int = 900,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.max_strikes = max(1, int(max_strikes))
        self.strike_window_seconds = max(10, int(strike_window_seconds))
        self.ban_seconds = max(30, int(ban_seconds))
        self._clock = clock
        self._lock = threading.Lock()
        self._strikes: Dict[str, Deque[float]] = defaultdict(deque)
        self._banned_until: Dict[str, float] = {}

    def check_banned(self, ip: str) -> Tuple[bool, int]:
        key = (ip or "").strip()
        if not key:
            return False, 0
        now = self._clock()
        with self._lock:
            until = self._banned_until.get(key, 0.0)
            if until > now:
                return True, int(until - now) + 1
            if until > 0.0:
                self._banned_until.pop(key, None)
            return False, 0

    def record_strike(self, ip: str, weight: int = 1) -> Tuple[bool, int]:
        key = (ip or "").strip()
        if not key:
            return False, 0
        now = self._clock()
        cutoff = now - self.strike_window_seconds
        with self._lock:
            q = self._strikes[key]
            while q and q[0] <= cutoff:
                q.popleft()
            for _ in range(max(1, int(weight))):
                q.append(now)
            if len(q) >= self.max_strikes:
                self._banned_until[key] = now + self.ban_seconds
                q.clear()
                return True, self.ban_seconds
            return False, 0

    def clear_all(self) -> None:
        with self._lock:
            self._strikes.clear()
            self._banned_until.clear()


# ===========================================================
# ANTI-BOT: CHALLENGE FIRMADO + POW LIGERO + HONEYPOT + TURNSTILE
# ===========================================================

def _has_leading_zero_bits(digest_bytes: bytes, bits: int) -> bool:
    if bits <= 0:
        return True
    full_bytes = bits // 8
    rem_bits = bits % 8
    for i in range(full_bytes):
        if digest_bytes[i] != 0:
            return False
    if rem_bits > 0:
        mask = (0xFF << (8 - rem_bits)) & 0xFF
        if (digest_bytes[full_bytes] & mask) != 0:
            return False
    return True


def solve_pow_nonce(nonce: str, difficulty_bits: int = 12, max_iters: int = 500000) -> Optional[str]:
    """Helper útil para pruebas automatizadas legítimas."""
    for i in range(max_iters):
        candidate = str(i)
        digest = hashlib.sha256(f"{nonce}:{candidate}".encode("utf-8")).digest()
        if _has_leading_zero_bits(digest, difficulty_bits):
            return candidate
    return None


class AntiBotGuard:
    """
    Motor anti-bots multicapa (sin fricción para usuarias humanas):
    1. Honeypot invisible (si un bot rellena campos ocultos -> rechazo inmediato).
    2. Challenge firmado HMAC con expiración y uso único (evita replay).
    3. Proof-of-Work SHA-256 ligero (12 bits ~= 4096 hashes, ~15ms en navegador;
       encarece masivamente ataques automatizados/IA sin molestar a humanas).
    4. Tiempo mínimo de llenado humano (bloquea envíos instantáneos < 800ms).
    5. Verificación opcional de Cloudflare Turnstile si TURNSTILE_SECRET_KEY está definida.
    """

    def __init__(
        self,
        secret_key_provider: Callable[[], str],
        ttl_seconds: int = 900,
        default_difficulty: int = 12,
        default_min_delay_ms: int = 800,
        clock: Callable[[], float] = time.time,
    ):
        self._secret_key_provider = secret_key_provider
        self.ttl_seconds = max(60, int(ttl_seconds))
        self.default_difficulty = max(8, min(20, int(default_difficulty)))
        self.default_min_delay_ms = max(0, int(default_min_delay_ms))
        self._clock = clock
        self._lock = threading.Lock()
        self._used_nonces: Dict[str, float] = {}

    def _sign(self, payload_str: str) -> str:
        secret = (self._secret_key_provider() or "fallback-antibot-secret").encode("utf-8")
        return hmac.new(secret, payload_str.encode("utf-8"), hashlib.sha256).hexdigest()

    def _prune_nonces(self, now: float) -> None:
        expired = [n for n, exp in self._used_nonces.items() if exp <= now]
        for n in expired:
            self._used_nonces.pop(n, None)

    def issue_challenge(
        self,
        difficulty: Optional[int] = None,
        min_delay_ms: Optional[int] = None,
    ) -> Dict[str, Any]:
        diff = self.default_difficulty if difficulty is None else max(8, min(20, int(difficulty)))
        delay = self.default_min_delay_ms if min_delay_ms is None else max(0, int(min_delay_ms))
        now_ms = int(self._clock() * 1000)
        nonce = secrets.token_hex(16)
        payload_str = f"{nonce}.{now_ms}.{diff}.{delay}"
        sig = self._sign(payload_str)
        token = f"{payload_str}.{sig}"
        return {
            "challengeToken": token,
            "nonce": nonce,
            "difficulty": diff,
            "minDelayMs": delay,
            "expiresIn": self.ttl_seconds,
            "turnstileSiteKey": (os.getenv("TURNSTILE_SITE_KEY") or "").strip() or None,
        }

    def verify_turnstile(self, token: str, remote_ip: Optional[str] = None) -> Tuple[bool, Optional[str]]:
        secret = (os.getenv("TURNSTILE_SECRET_KEY") or "").strip()
        if not secret:
            return True, None
        if not token:
            return False, "Completa la verificación de seguridad anti-bots."
        try:
            body = urllib.parse.urlencode(
                {
                    "secret": secret,
                    "response": token,
                    **({"remoteip": remote_ip} if remote_ip else {}),
                }
            ).encode("utf-8")
            req = urllib.request.Request(
                "https://challenges.cloudflare.com/turnstile/v0/siteverify",
                data=body,
                headers={"Content-Type": "application/x-www-form-urlencoded"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=5) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            if data.get("success"):
                return True, None
            return False, "La verificación anti-bots (Turnstile) falló. Recarga e intenta nuevamente."
        except Exception:
            return False, "No se pudo validar la verificación anti-bots en este momento."

    def validate_submission(
        self,
        datos: Optional[Dict[str, Any]],
        enforce: bool = True,
        min_delay_ms_override: Optional[int] = None,
        remote_ip: Optional[str] = None,
    ) -> Tuple[bool, Optional[str], int]:
        """
        Retorna (valido, mensaje_error, codigo_http).
        - El honeypot se valida SIEMPRE (incluso cuando enforce=False), porque un humano nunca lo llena.
        - Challenge + PoW + tiempo mínimo + Turnstile se exigen cuando enforce=True.
        """
        if not isinstance(datos, dict):
            return (True, None, 200) if not enforce else (False, "Solicitud inválida.", 400)

        ab = datos.get("_antibot") if isinstance(datos.get("_antibot"), dict) else {}

        # 1. Honeypot (siempre activo)
        hp_values = (
            ab.get("hp"),
            datos.get("website"),
            datos.get("hp_field"),
            datos.get("company_url"),
        )
        if any(str(v or "").strip() != "" for v in hp_values):
            return False, "Solicitud rechazada por verificación de seguridad.", 403

        if not enforce:
            return True, None, 200

        # 2. Cloudflare Turnstile (si está configurado en entorno)
        if (os.getenv("TURNSTILE_SECRET_KEY") or "").strip():
            ts_token = str(ab.get("turnstileToken") or datos.get("cfTurnstileToken") or "").strip()
            ok_ts, err_ts = self.verify_turnstile(ts_token, remote_ip=remote_ip)
            if not ok_ts:
                return False, err_ts, 403

        # 3. Challenge firmado + expiración + uso único
        challenge_token = str(ab.get("challengeToken") or "").strip()
        pow_nonce = str(ab.get("powNonce") if ab.get("powNonce") is not None else "").strip()
        if not challenge_token or not pow_nonce:
            return False, "Verificación de seguridad requerida. Recarga la página e intenta nuevamente.", 403

        parts = challenge_token.split(".")
        if len(parts) != 5:
            return False, "Token de verificación anti-bots inválido.", 403

        nonce, issued_ms_str, diff_str, delay_str, sig = parts
        payload_str = f"{nonce}.{issued_ms_str}.{diff_str}.{delay_str}"
        expected_sig = self._sign(payload_str)
        if not hmac.compare_digest(sig, expected_sig):
            return False, "Firma de verificación anti-bots inválida.", 403

        try:
            issued_ms = int(issued_ms_str)
            difficulty = int(diff_str)
            min_delay_ms = int(delay_str) if min_delay_ms_override is None else int(min_delay_ms_override)
        except ValueError:
            return False, "Token de verificación anti-bots malformado.", 403

        now_sec = self._clock()
        now_ms = int(now_sec * 1000)
        elapsed_ms = now_ms - issued_ms

        if elapsed_ms < 0 or elapsed_ms > self.ttl_seconds * 1000:
            return False, "La verificación de seguridad expiró. Recarga la página e intenta nuevamente.", 403

        if min_delay_ms > 0 and elapsed_ms < min_delay_ms:
            return False, "Envío demasiado rápido detectado. Espera un segundo e intenta nuevamente.", 429

        # 4. Proof-of-Work SHA-256
        if len(pow_nonce) > 64:
            return False, "Prueba de seguridad inválida.", 403
        digest = hashlib.sha256(f"{nonce}:{pow_nonce}".encode("utf-8")).digest()
        if not _has_leading_zero_bits(digest, difficulty):
            return False, "Verificación de seguridad anti-bots no superada.", 403

        # 5. Evitar replay del mismo challenge
        with self._lock:
            self._prune_nonces(now_sec)
            if nonce in self._used_nonces:
                return False, "Este token de seguridad ya fue utilizado. Intenta nuevamente.", 403
            self._used_nonces[nonce] = now_sec + self.ttl_seconds

        return True, None, 200

    def clear_all(self) -> None:
        with self._lock:
            self._used_nonces.clear()
