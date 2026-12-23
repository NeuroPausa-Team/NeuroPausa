from typing import Any, Dict, List, Optional
from services.salud_service import TTLCache


NOMBRES_MASCULINOS = {
    "jorge", "ricardo", "carlos", "luis", "miguel", "diego",
    "andrés", "andres", "josé", "jose", "fernando", "daniel", "alejandro",
}


def _formatear_nombre_doctor(nombre: str, apellidos: str) -> str:
    prefijo = "Dr." if (nombre or "").strip().lower() in NOMBRES_MASCULINOS else "Dra."
    return f"{prefijo} {nombre} {apellidos}".strip()


# ===========================================================
# PATRÓN REPOSITORY: Acceso optimizado con CTE único para catálogo
# ===========================================================

class EspecialistasRepository:
    """
    Consolida las 3 consultas de catálogo (especialidades, doctores, sedes)
    en una sola consulta SQL con CTEs + json_agg (1 solo viaje a Supabase).
    """

    def __init__(self, connection_factory):
        self._get_connection = connection_factory

