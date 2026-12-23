from abc import ABC, abstractmethod
import datetime
import threading
import time
from typing import Any, Dict, List, Optional


# ===========================================================
# PATRÓN STRATEGY: Evaluación clínica de métricas de salud
# ===========================================================

class EvaluadorSaludStrategy(ABC):
    @abstractmethod
    def evaluar_sueno(self, promedios_diarios: List[float]) -> str:
        pass

    @abstractmethod
    def evaluar_energia(self, dias_registrados: int) -> str:
        pass


class EvaluadorSaludEstandar(EvaluadorSaludStrategy):
    """Estrategia estándar basada en promedios semanales y consistencia."""

    def evaluar_sueno(self, promedios_diarios: List[float]) -> str:
        if not promedios_diarios:
            return "Sin datos"
        promedio = sum(promedios_diarios) / len(promedios_diarios)
        if promedio < 2:
            return "Baja"
        if promedio < 4:
            return "Media"
        return "Alta"

    def evaluar_energia(self, dias_registrados: int) -> str:
        if dias_registrados == 0:
            return "Sin datos"
        return "Estable" if dias_registrados >= 4 else "Variable"


# ===========================================================
# PATRÓN REPOSITORY: Acceso a datos optimizado (1 solo query CTE)
# ===========================================================

class SaludRepository:
    """
    Consolida las 4 consultas previas de indicadores de salud en
    una sola consulta SQL usando CTEs (WITH ...), reduciendo de
    4 round-trips de red a 1 único viaje hacia Supabase.
    """

    def __init__(self, connection_factory):
        self._get_connection = connection_factory

    def obtener_datos_semanales(self, user_id: int) -> Optional[Dict[str, Any]]:
        conn = self._get_connection()
        try:
            cursor = conn.cursor()
            cursor.execute(
                """
                WITH paciente_actual AS (
                    SELECT DNIPaciente
                    FROM Paciente
                    WHERE IdUsuario = %s
                    LIMIT 1
                ),
                diarios_semana AS (
                    SELECT d.IdDiario, d.FechaRegistro::date AS Fecha, d.CalidadSueno
                    FROM DiarioSintoma d
                    JOIN paciente_actual p ON p.DNIPaciente = d.DNIPaciente
                    WHERE d.FechaRegistro >= CURRENT_DATE - INTERVAL '6 days'
                ),
                promedios_dia AS (
                    SELECT Fecha, AVG(CAST(CalidadSueno AS FLOAT)) AS Promedio
                    FROM diarios_semana
                    GROUP BY Fecha
                ),
                conteo_sintomas AS (
                    SELECT c.NombreSintoma AS nombre, COUNT(DISTINCT dd.IdDiario) AS cantidad
                    FROM DetalleDiarioSintoma dd
                    JOIN CatlogoSintoma c ON c.IdCatSintoma = dd.IdCatSintoma
                    JOIN diarios_semana ds ON ds.IdDiario = dd.IdDiario
                    GROUP BY c.NombreSintoma
                    ORDER BY cantidad DESC, c.NombreSintoma ASC
                )
                SELECT
                    (SELECT DNIPaciente FROM paciente_actual) AS dni,
                    (SELECT COUNT(DISTINCT IdDiario) FROM diarios_semana) AS total_registros,
                    COALESCE(
                        (SELECT json_agg(json_build_object('fecha', Fecha, 'promedio', Promedio))
                         FROM promedios_dia),
                        '[]'::json
                    ) AS dias_json,
                    COALESCE(
                        (SELECT json_agg(json_build_object('nombre', nombre, 'cantidad', cantidad))
                         FROM conteo_sintomas),
                        '[]'::json
                    ) AS sintomas_json
                """,
                (user_id,),
            )
            fila = cursor.fetchone()
            if not fila or not fila[0]:
                return None

            return {
                "dni": fila[0],
                "total_registros": int(fila[1] or 0),
                "dias": fila[2] or [],
                "sintomas": fila[3] or [],
            }
        finally:
            conn.close()


# ===========================================================
# PATRÓN CACHE-ASIDE (TTL Cache en memoria O(1))
# ===========================================================

class TTLCache:
    """Caché thread-safe en memoria con expiración por tiempo (TTL)."""

    def __init__(self, ttl_seconds: int = 60):
        self._ttl = ttl_seconds
        self._store: Dict[Any, Any] = {}
        self._lock = threading.Lock()

    def get(self, key: Any) -> Optional[Any]:
        with self._lock:
            entry = self._store.get(key)
            if not entry:
                return None
            expires_at, value = entry
            if time.monotonic() > expires_at:
                del self._store[key]
                return None
            return value

    def set(self, key: Any, value: Any) -> None:
        with self._lock:
            self._store[key] = (time.monotonic() + self._ttl, value)

    def invalidate(self, key: Any) -> None:
        with self._lock:
            self._store.pop(key, None)


# ===========================================================
# PATRÓN FACADE / SERVICE: Orquesta Repository + Strategy + Cache
# ===========================================================

class SaludService:
    """
    Fachada de negocio para indicadores de salud:
    - Consulta primero en caché O(1) (Cache-Aside)
    - Si hay miss, ejecuta 1 sola query CTE vía SaludRepository
    - Calcula métricas usando EvaluadorSaludStrategy (Strategy)
    """

    DIAS_SEMANA = ("Lun", "Mar", "Mié", "Jue", "Vie", "Sáb", "Dom")

    def __init__(
        self,
        repository: SaludRepository,
        strategy: Optional[EvaluadorSaludStrategy] = None,
        cache: Optional[TTLCache] = None,
    ):
        self._repo = repository
        self._strategy = strategy or EvaluadorSaludEstandar()
        self._cache = cache or TTLCache(ttl_seconds=60)

    def invalidar_cache(self, user_id: int) -> None:
        self._cache.invalidate(user_id)

    def obtener_indicadores(self, user_id: int) -> Dict[str, Any]:
        cached = self._cache.get(user_id)
        if cached is not None:
            return cached

        datos = self._repo.obtener_datos_semanales(user_id)
        if not datos:
            resultado_vacio = {
                "diasRegistrados": 0,
                "calidadSueno": "Sin datos",
                "energia": "Sin datos",
                "bienestarSemana": self._construir_ventana_7_dias({}),
                "sintomas": [],
            }
            self._cache.set(user_id, resultado_vacio)
            return resultado_vacio

        # Índice hash O(1) por fecha para armar la ventana móvil de 7 días en O(7)
        promedios_por_fecha: Dict[str, float] = {
            str(item["fecha"]): float(item["promedio"])
            for item in datos["dias"]
            if item.get("fecha") is not None and item.get("promedio") is not None
        }

        bienestar_semana = self._construir_ventana_7_dias(promedios_por_fecha)
        dias_registrados = len(promedios_por_fecha)
        valores = list(promedios_por_fecha.values())

        calidad_sueno = self._strategy.evaluar_sueno(valores)
        energia = self._strategy.evaluar_energia(dias_registrados)

        total_registros = datos["total_registros"]
        sintomas = []
        if total_registros > 0:
            for item in datos["sintomas"]:
                porcentaje = round((int(item["cantidad"]) / total_registros) * 100)
                sintomas.append({"nombre": item["nombre"], "porcentaje": porcentaje})

        resultado = {
            "diasRegistrados": dias_registrados,
            "calidadSueno": calidad_sueno,
            "energia": energia,
            "bienestarSemana": bienestar_semana,
            "sintomas": sintomas,
        }
        self._cache.set(user_id, resultado)
        return resultado

    def _construir_ventana_7_dias(self, promedios_por_fecha: Dict[str, float]) -> List[Dict[str, Any]]:
        hoy = datetime.date.today()
        ventana = []
        for i in range(6, -1, -1):
            fecha = hoy - datetime.timedelta(days=i)
            valor = promedios_por_fecha.get(fecha.isoformat(), 0.0)
            ventana.append({
                "dia": self.DIAS_SEMANA[fecha.weekday()],
                "valor": round(valor, 1) if valor else 0,
            })
        return ventana
