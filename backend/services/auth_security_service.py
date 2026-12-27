import re
import secrets
import threading
import time
from typing import Dict, Optional, Set, Tuple

EMAIL_REGEX = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

ETAPAS_CANONICAS = {
    "premenopausia": "Premenopausia",
    "perimenopausia": "Perimenopausia",
    "menopausia": "Menopausia",
    "postmenopausia": "Postmenopausia",
    "posmenopausia": "Postmenopausia",
    "no estoy segura": "No estoy segura",
}


def normalizar_correo(correo: Optional[str]) -> str:
    return (correo or "").strip().lower()


def validar_correo(correo: str) -> bool:
    return bool(correo and EMAIL_REGEX.match(correo))


def validar_dni(dni: Optional[str]) -> Tuple[bool, str]:
    dni_limpio = (dni or "").strip()
    if len(dni_limpio) != 8 or not dni_limpio.isdigit():
        return False, "El DNI debe tener exactamente 8 dígitos numéricos"
    return True, dni_limpio


def normalizar_etapa(etapa: Optional[str]) -> Optional[str]:
    clave = (etapa or "").strip().lower()
    return ETAPAS_CANONICAS.get(clave)


def validar_password(password: Optional[str]) -> Tuple[bool, Optional[str]]:
    pwd = password or ""
    if len(pwd) < 8 or not any(c.isupper() for c in pwd) or not any(c.isdigit() for c in pwd):
        return False, "La contraseña debe tener al menos 8 caracteres, una mayúscula y un número"
    return True, None


class LoginAttemptTracker:
    """
    RF-09: Bloqueo temporal de intentos de inicio de sesión tras N contraseñas
    incorrectas consecutivas por cuenta (correo normalizado).
    """

    def __init__(self, max_attempts: int = 5, lockout_seconds: int = 900, clock=time.monotonic):
        self.max_attempts = max(1, int(max_attempts))
        self.lockout_seconds = max(1, int(lockout_seconds))
        self._clock = clock
        self._lock = threading.Lock()
        # correo -> {"failures": int, "locked_until": float}
        self._state: Dict[str, Dict[str, float]] = {}

    def check_locked(self, correo: str) -> Tuple[bool, int]:
        key = normalizar_correo(correo)
        if not key:
            return False, 0

        now = self._clock()
        with self._lock:
            entry = self._state.get(key)
            if not entry:
                return False, 0
            locked_until = entry.get("locked_until", 0.0)
            if locked_until > now:
                remaining = int(locked_until - now) + 1
                return True, remaining
            if locked_until > 0.0 and locked_until <= now:
                # El bloqueo expiró: reiniciar contador
                self._state.pop(key, None)
            return False, 0

    def record_failure(self, correo: str) -> Tuple[bool, int, int]:
        """
        Registra un intento fallido consecutivo.
        Retorna (is_locked, failure_count, remaining_lockout_seconds).
        """
        key = normalizar_correo(correo)
        if not key:
            return False, 0, 0

        now = self._clock()
        with self._lock:
            entry = self._state.get(key)
            if entry and entry.get("locked_until", 0.0) > now:
                remaining = int(entry["locked_until"] - now) + 1
                return True, int(entry["failures"]), remaining

            if not entry or (entry.get("locked_until", 0.0) > 0.0 and entry["locked_until"] <= now):
                entry = {"failures": 0, "locked_until": 0.0}
                self._state[key] = entry

            entry["failures"] = int(entry["failures"]) + 1
            if entry["failures"] >= self.max_attempts:
                entry["locked_until"] = now + self.lockout_seconds
                return True, int(entry["failures"]), self.lockout_seconds

            return False, int(entry["failures"]), 0

    def reset(self, correo: str) -> None:
        key = normalizar_correo(correo)
        if not key:
            return
        with self._lock:
            self._state.pop(key, None)

    def clear_all(self) -> None:
        with self._lock:
            self._state.clear()


class RecoveryTokenStore:
    """
    RF-05: Control de un solo uso y expiración (15 min) para códigos/enlaces de recuperación.
    - Al emitir un nuevo código para un correo, invalida inmediatamente el anterior.
    - Al consumir un código, queda invalidado inmediatamente.
    """

    def __init__(self, ttl_seconds: int = 900, clock=time.monotonic):
        self.ttl_seconds = max(1, int(ttl_seconds))
        self._clock = clock
        self._lock = threading.Lock()
        # correo -> (jti, expires_at)
        self._active_by_email: Dict[str, Tuple[str, float]] = {}
        # jtis ya consumidos -> expires_at
        self._used_jtis: Dict[str, float] = {}

    def _prune(self, now: float) -> None:
        expired_emails = [k for k, (_, exp) in self._active_by_email.items() if exp <= now]
        for k in expired_emails:
            self._active_by_email.pop(k, None)

        expired_jtis = [j for j, exp in self._used_jtis.items() if exp <= now]
        for j in expired_jtis:
            self._used_jtis.pop(j, None)

    def issue(self, correo: str) -> str:
        key = normalizar_correo(correo)
        now = self._clock()
        jti = secrets.token_urlsafe(16)
        with self._lock:
            self._prune(now)
            prev = self._active_by_email.get(key)
            if prev:
                # Invalida inmediatamente el código anterior de esta usuaria
                self._used_jtis[prev[0]] = prev[1]
            self._active_by_email[key] = (jti, now + self.ttl_seconds)
        return jti

    def is_valid(self, correo: str, jti: Optional[str]) -> Tuple[bool, Optional[str]]:
        if not jti:
            return True, None  # Compatibilidad con tokens antiguos sin jti (validados por pwd_sig y max_age)

        key = normalizar_correo(correo)
        now = self._clock()
        with self._lock:
            self._prune(now)
            if jti in self._used_jtis:
                return False, "Este código ya fue utilizado o reemplazado por uno nuevo."
            active = self._active_by_email.get(key)
            if active is not None:
                active_jti, exp = active
                if exp <= now:
                    return False, "El código ha expirado. Solicita uno nuevo."
                if active_jti != jti:
                    return False, "Este código fue reemplazado por una solicitud más reciente."
        return True, None

    def mark_used(self, correo: str, jti: Optional[str]) -> None:
        key = normalizar_correo(correo)
        now = self._clock()
        with self._lock:
            self._prune(now)
            if jti:
                self._used_jtis[jti] = now + self.ttl_seconds
            active = self._active_by_email.get(key)
            if active and (not jti or active[0] == jti):
                self._active_by_email.pop(key, None)

    def clear_all(self) -> None:
        with self._lock:
            self._active_by_email.clear()
            self._used_jtis.clear()
