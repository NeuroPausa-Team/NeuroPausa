"""
Registro centralizado de servicios por dominio de NeuroPausa (RNF-21).

Los 7 dominios principales (Auth, Diario, Salud, Especialistas, Citas,
Notificaciones y Perfil) y los dominios de soporte están aislados en módulos
independientes para facilitar cambios sin romper otras vistas.

Este módulo evita importaciones eager con efectos secundarios (DB/Flask).
"""

CORE_DOMAINS = (
    "auth",
    "diario",
    "salud",
    "especialistas",
    "citas",
    "notificaciones",
    "perfil",
)

DOMAIN_SERVICES = {
    # 7 dominios principales requeridos por RNF-21
    "auth": "services.auth_security_service",
    "diario": "services.diario_service",
    "salud": "services.salud_service",
    "especialistas": "services.especialistas_service",
    "citas": "services.citas_rules_service",
    "notificaciones": "services.notificaciones_service",
    "perfil": "services.perfil_service",
    # Dominios de soporte y transversales
    "doctor": "services.doctor_service",
    "admin": "services.admin_service",
    "auditoria": "services.auditoria_service",
    "integridad": "services.integridad_service",
    "security_privacy": "services.security_privacy_service",
}

__all__ = ["CORE_DOMAINS", "DOMAIN_SERVICES"]
