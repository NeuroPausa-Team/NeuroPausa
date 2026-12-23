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

    def obtener_catalogo_completo(self) -> Dict[str, List[Dict[str, Any]]]:
        conn = self._get_connection()
        try:
            cursor = conn.cursor()
            cursor.execute(
                """
                WITH especialidades_cte AS (
                    SELECT IdEspecialidad AS id, Nombre AS nombre
                    FROM EspecialidadMedica
                    ORDER BY Nombre ASC
                ),
                doctores_cte AS (
                    SELECT
                        d.DNIDoctor AS dni,
                        d.Nombre AS nombre_raw,
                        d.Apellidos AS apellidos_raw,
                        de.IdEspecialidad AS id_especialidad,
                        e.Nombre AS especialidad,
                        d.CentroAfiliado AS centro_afiliado
                    FROM Doctor d
                    JOIN DoctorEspecialidad de ON de.DNIDoctor = d.DNIDoctor
                    JOIN EspecialidadMedica e ON e.IdEspecialidad = de.IdEspecialidad
                    ORDER BY d.Nombre ASC, d.Apellidos ASC
                ),
                sedes_cte AS (
                    SELECT IdSede AS id, NombreSede AS nombre, Direccion AS direccion
                    FROM Sede
                    ORDER BY NombreSede ASC
                )
                SELECT
                    COALESCE((SELECT json_agg(row_to_json(especialidades_cte)) FROM especialidades_cte), '[]'::json),
                    COALESCE((SELECT json_agg(row_to_json(doctores_cte)) FROM doctores_cte), '[]'::json),
                    COALESCE((SELECT json_agg(row_to_json(sedes_cte)) FROM sedes_cte), '[]'::json)
                """
            )
            fila = cursor.fetchone()
            especialidades = fila[0] or []
            doctores_raw = fila[1] or []
            sedes = fila[2] or []

            doctores = [
                {
                    "dni": d["dni"],
                    "nombre": _formatear_nombre_doctor(d.get("nombre_raw", ""), d.get("apellidos_raw", "")),
                    "idEspecialidad": d.get("id_especialidad"),
                    "especialidad": d.get("especialidad", ""),
                    "centroAfiliado": d.get("centro_afiliado"),
                }
                for d in doctores_raw
            ]
