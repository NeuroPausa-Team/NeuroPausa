import hashlib
import hmac
import re
import secrets
import threading
import time
from typing import Any, Dict, Optional, Set, Tuple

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
    RF-05 + Seguridad crítica:
    - Control de un solo uso y expiración (15 min) para códigos/enlaces de recuperación.
    - Almacena el hash con sal/HMAC del código de 6 dígitos EXCLUSIVAMENTE en el servidor
      (nunca se expone code_hash en el token enviado al cliente, evitando crackeo offline).
    - Limita los intentos fallidos de verificación por token (por defecto 5); al superarlos,
      invalida inmediatamente el código para frenar fuerza bruta online.
    - Al emitir un nuevo código para un correo, invalida inmediatamente el anterior.
    """

    def __init__(self, ttl_seconds: int = 900, max_verify_attempts: int = 5, clock=time.monotonic):
        self.ttl_seconds = max(1, int(ttl_seconds))
        self.max_verify_attempts = max(1, int(max_verify_attempts))
        self._clock = clock
        self._lock = threading.Lock()
        # correo -> {"jti": str, "expires_at": float, "code_hmac": Optional[str], "salt": Optional[str], "failed_attempts": int}
        self._active_by_email: Dict[str, Dict[str, Any]] = {}
        # jtis ya consumidos -> expires_at
        self._used_jtis: Dict[str, float] = {}

    @staticmethod
    def _hash_code(codigo: str, salt: str, secret_key: str) -> str:
        key_bytes = (secret_key or "neuropausa-recovery-secret").encode("utf-8")
        msg_bytes = f"{salt}:{codigo}".encode("utf-8")
        return hmac.new(key_bytes, msg_bytes, hashlib.sha256).hexdigest()

    def _prune(self, now: float) -> None:
        expired_emails = [k for k, rec in self._active_by_email.items() if rec["expires_at"] <= now]
        for k in expired_emails:
            self._active_by_email.pop(k, None)

        expired_jtis = [j for j, exp in self._used_jtis.items() if exp <= now]
        for j in expired_jtis:
            self._used_jtis.pop(j, None)

    def issue(self, correo: str, codigo: Optional[str] = None, secret_key: str = "") -> str:
        key = normalizar_correo(correo)
        now = self._clock()
        jti = secrets.token_urlsafe(16)
        salt = secrets.token_hex(16) if codigo is not None else None
        code_hmac = self._hash_code(str(codigo).strip(), salt, secret_key) if codigo is not None and salt else None

        with self._lock:
            self._prune(now)
            prev = self._active_by_email.get(key)
            if prev:
                # Invalida inmediatamente el código anterior de esta usuaria
                self._used_jtis[prev["jti"]] = prev["expires_at"]
            self._active_by_email[key] = {
                "jti": jti,
                "expires_at": now + self.ttl_seconds,
                "code_hmac": code_hmac,
                "salt": salt,
                "failed_attempts": 0,
            }
        return jti

    def is_valid(self, correo: str, jti: Optional[str]) -> Tuple[bool, Optional[str]]:
        if not jti:
            return False, "Token de recuperación inválido. Solicita un nuevo código."

        key = normalizar_correo(correo)
        now = self._clock()
        with self._lock:
            self._prune(now)
            if jti in self._used_jtis:
                return False, "Este código ya fue utilizado o reemplazado por uno nuevo."
            active = self._active_by_email.get(key)
            if active is None:
                return False, "El código ha expirado o no es válido. Solicita uno nuevo."
            if active["expires_at"] <= now:
                self._active_by_email.pop(key, None)
                return False, "El código ha expirado. Solicita uno nuevo."
            if active["jti"] != jti:
                return False, "Este código fue reemplazado por una solicitud más reciente."
        return True, None

    def verify_code(self, correo: str, jti: Optional[str], codigo: str, secret_key: str = "") -> Tuple[bool, Optional[str]]:
        """
        Valida el código de 6 dígitos en el servidor usando comparación en tiempo constante.
        Tras max_verify_attempts intentos incorrectos, revoca el código inmediatamente.
        """
        if not jti:
            return False, "Token de recuperación inválido. Solicita un nuevo código."

        key = normalizar_correo(correo)
        now = self._clock()
        with self._lock:
            self._prune(now)
            if jti in self._used_jtis:
                return False, "Este código ya fue utilizado o reemplazado por uno nuevo."
            active = self._active_by_email.get(key)
            if active is None:
                return False, "El código ha expirado o no es válido. Solicita uno nuevo."
            if active["expires_at"] <= now:
                self._active_by_email.pop(key, None)
                return False, "El código ha expirado. Solicita uno nuevo."
            if active["jti"] != jti:
                return False, "Este código fue reemplazado por una solicitud más reciente."

            expected_hmac = active.get("code_hmac")
            salt = active.get("salt")
            if not expected_hmac or not salt:
                return False, "El código no pudo verificarse. Solicita uno nuevo."

            candidate_hmac = self._hash_code(str(codigo).strip(), salt, secret_key)
            if hmac.compare_digest(candidate_hmac, expected_hmac):
                return True, None

            active["failed_attempts"] = int(active.get("failed_attempts", 0)) + 1
            if active["failed_attempts"] >= self.max_verify_attempts:
                self._used_jtis[jti] = active["expires_at"]
                self._active_by_email.pop(key, None)
                return False, "Demasiados intentos incorrectos. Por seguridad, este código fue invalidado. Solicita uno nuevo."

            return False, "El código de verificación es incorrecto"

    def mark_used(self, correo: str, jti: Optional[str]) -> None:
        key = normalizar_correo(correo)
        now = self._clock()
        with self._lock:
            self._prune(now)
            if jti:
                self._used_jtis[jti] = now + self.ttl_seconds
            active = self._active_by_email.get(key)
            if active and (not jti or active["jti"] == jti):
                self._active_by_email.pop(key, None)

    def clear_all(self) -> None:
        with self._lock:
            self._active_by_email.clear()
            self._used_jtis.clear()


class SessionRevocationStore:
    """
    Revocación de sesiones en servidor para cookies firmadas de Flask:
    - Al cerrar sesión (/api/logout), el session_jti queda revocado inmediatamente.
    - Al cambiar contraseña, cambiar rol o desactivar usuario, todas las sesiones
      emitidas antes de ese instante quedan invalidadas.
    """

    def __init__(self, ttl_seconds: int = 43200, clock=time.time):
        self.ttl_seconds = max(300, int(ttl_seconds))
        self._clock = clock
        self._lock = threading.Lock()
        self._revoked_jtis: Dict[str, float] = {}
        self._user_revoked_before: Dict[int, float] = {}

    def _prune(self, now: float) -> None:
        expired = [j for j, exp in self._revoked_jtis.items() if exp <= now]
        for j in expired:
            self._revoked_jtis.pop(j, None)

    def revoke_session(self, session_jti: Optional[str]) -> None:
        if not session_jti:
            return
        now = self._clock()
        with self._lock:
            self._prune(now)
            self._revoked_jtis[str(session_jti)] = now + self.ttl_seconds

    def revoke_all_for_user(self, user_id: Optional[int]) -> None:
        if user_id is None:
            return
        now = self._clock()
        with self._lock:
            self._user_revoked_before[int(user_id)] = now

    def is_revoked(self, user_id: Optional[int], session_jti: Optional[str], issued_at: Optional[float]) -> bool:
        now = self._clock()
        with self._lock:
            self._prune(now)
            if session_jti and str(session_jti) in self._revoked_jtis:
                return True
            if user_id is not None:
                cutoff = self._user_revoked_before.get(int(user_id))
                if cutoff is not None:
                    # Si la sesión fue emitida antes de la revocación (o no trae issued_at), rechazar
                    if issued_at is None or float(issued_at) < cutoff:
                        return True
        return False

    def clear_all(self) -> None:
        with self._lock:
            self._revoked_jtis.clear()
            self._user_revoked_before.clear()
