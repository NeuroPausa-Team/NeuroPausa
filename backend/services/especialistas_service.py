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

            return {
                "especialidades": especialidades,
                "doctores": doctores,
                "sedes": sedes,
            }
        finally:
            conn.close()

    def obtener_citas_usuario(self, user_id: int) -> List[Dict[str, Any]]:
        conn = self._get_connection()
        try:
            cursor = conn.cursor()
            cursor.execute(
                """
                SELECT
                    c.FechaHoraCita,
                    c.TipoCita,
                    c.Estado,
                    d.Nombre,
                    d.Apellidos,
                    (
                        SELECT STRING_AGG(e.Nombre, ', ')
                        FROM DoctorEspecialidad de
                        JOIN EspecialidadMedica e ON e.IdEspecialidad = de.IdEspecialidad
                        WHERE de.DNIDoctor = d.DNIDoctor
                    ) AS Especialidad,
                    s.NombreSede,
                    s.Direccion
                FROM Cita c
                JOIN Paciente p ON p.DNIPaciente = c.DNIPaciente
                JOIN Doctor d ON d.DNIDoctor = c.DNIDoctor
                LEFT JOIN Sede s ON s.IdSede = c.IdSede
                WHERE p.IdUsuario = %s
                ORDER BY c.FechaHoraCita DESC
                """,
                (user_id,),
            )
            filas = cursor.fetchall()
            citas = []
            for f in filas:
                fecha_dt = f[0]
                citas.append({
                    "fechaHora": fecha_dt.isoformat() if fecha_dt else "",
                    "modalidad": f[1] or "Presencial",
                    "estado": f[2] or "Programada",
                    "doctor": _formatear_nombre_doctor(f[3] or "", f[4] or ""),
                    "especialidad": f[5] or "Especialista",
                    "sede": f[6] or "",
                    "direccionSede": f[7] or "",
                })
            return citas
        finally:
            conn.close()


# ===========================================================
# PATRÓN FACADE + CACHE-ASIDE (TTL diferenciado: catálogo vs citas)
# ===========================================================

class EspecialistasService:
    """
    Fachada con caché en dos niveles:
    - Catálogo global (especialidades, doctores, sedes): TTL 5 min
    - Citas por usuario: TTL 60 s con invalidación inmediata al agendar
    """

    CATALOGO_KEY = "catalogo_especialistas"

    def __init__(
        self,
        repository: EspecialistasRepository,
        cache_catalogo: Optional[TTLCache] = None,
        cache_citas: Optional[TTLCache] = None,
    ):
        self._repo = repository
        self._cache_catalogo = cache_catalogo or TTLCache(ttl_seconds=300)
        self._cache_citas = cache_citas or TTLCache(ttl_seconds=60)

    def obtener_catalogo(self) -> Dict[str, List[Dict[str, Any]]]:
        cached = self._cache_catalogo.get(self.CATALOGO_KEY)
        if cached is not None:
            return cached
        catalogo = self._repo.obtener_catalogo_completo()
        self._cache_catalogo.set(self.CATALOGO_KEY, catalogo)
        return catalogo

    def obtener_especialidades(self) -> List[Dict[str, Any]]:
        return self.obtener_catalogo()["especialidades"]

    def obtener_doctores(self, id_especialidad: Optional[str] = None) -> List[Dict[str, Any]]:
        doctores = self.obtener_catalogo()["doctores"]
        if not id_especialidad:
            return doctores
        return [d for d in doctores if str(d.get("idEspecialidad")) == str(id_especialidad)]

    def obtener_sedes(self) -> List[Dict[str, Any]]:
        return self.obtener_catalogo()["sedes"]

    def obtener_citas_usuario(self, user_id: int) -> List[Dict[str, Any]]:
        cached = self._cache_citas.get(user_id)
        if cached is not None:
            return cached
        citas = self._repo.obtener_citas_usuario(user_id)
        self._cache_citas.set(user_id, citas)
        return citas

    def invalidar_citas_usuario(self, user_id: int) -> None:
        self._cache_citas.invalidate(user_id)

    def obtener_bootstrap(self, user_id: int) -> Dict[str, Any]:
        """Devuelve todo lo necesario para Especialistas en una sola respuesta."""
        catalogo = self.obtener_catalogo()
        citas = self.obtener_citas_usuario(user_id)
        return {
            "especialidades": catalogo["especialidades"],
            "doctores": catalogo["doctores"],
            "sedes": catalogo["sedes"],
            "citas": citas,
        }
