from abc import ABC, abstractmethod
import datetime
import threading
import time
from typing import Any, Dict, List, Optional, Tuple


# ===========================================================
# CONFIGURACIÓN DE RANGOS Y SÍNTOMAS PRIORITARIOS (RF-35, RF-37)
# ===========================================================

RANGOS_VALIDOS: Dict[str, Dict[str, Any]] = {
    "7d": {"dias": 7, "etiqueta": "Últimos 7 días"},
    "30d": {"dias": 30, "etiqueta": "Últimos 30 días"},
    "90d": {"dias": 90, "etiqueta": "Últimos 3 meses"},
}

SINTOMAS_PRIORITARIOS_KEYWORDS = (
    "insomnio",
    "ansiedad",
    "pánico",
    "panico",
    "depresión",
    "depresion",
    "palpitaciones",
    "sofoco",
    "bochorno",
    "migraña",
    "migrana",
)

DIAS_SEMANA_CORTOS = ("Lun", "Mar", "Mié", "Jue", "Vie", "Sáb", "Dom")
MESES_CORTOS = ("Ene", "Feb", "Mar", "Abr", "May", "Jun", "Jul", "Ago", "Sep", "Oct", "Nov", "Dic")


def normalizar_rango(rango: Optional[str]) -> str:
    clave = (rango or "7d").strip().lower()
    return clave if clave in RANGOS_VALIDOS else "7d"


def _hoy_peru() -> datetime.date:
    tz_peru = datetime.timezone(datetime.timedelta(hours=-5))
    return datetime.datetime.now(tz_peru).date()


def _etiqueta_nivel_energia(valor: float) -> str:
    if not valor or valor <= 0:
        return "Sin registro"
    if valor < 2.2:
        return "Difícil"
    if valor < 3.8:
        return "Regular"
    return "Bien"


# ===========================================================
# PATRÓN STRATEGY: Evaluación clínica de métricas de salud (RF-32)
# ===========================================================

class EvaluadorSaludStrategy(ABC):
    @abstractmethod
    def evaluar_sueno(self, promedios_diarios: List[float]) -> str:
        pass

    @abstractmethod
    def evaluar_energia(
        self,
        dias_registrados: int,
        total_dias: int = 7,
        promedios_diarios: Optional[List[float]] = None,
    ) -> str:
        pass


class EvaluadorSaludEstandar(EvaluadorSaludStrategy):
    """Estrategia estándar basada en promedios del periodo y consistencia."""

    def evaluar_sueno(self, promedios_diarios: List[float]) -> str:
        if not promedios_diarios:
            return "Sin datos"
        promedio = sum(promedios_diarios) / len(promedios_diarios)
        if promedio < 2.2:
            return "Baja"
        if promedio < 3.8:
            return "Media"
        return "Alta"

    def evaluar_energia(
        self,
        dias_registrados: int,
        total_dias: int = 7,
        promedios_diarios: Optional[List[float]] = None,
    ) -> str:
        if dias_registrados == 0:
            return "Sin datos"
        valores = promedios_diarios or []
        promedio = (sum(valores) / len(valores)) if valores else 3.0
        ratio = dias_registrados / max(total_dias, 1)

        if promedio < 2.2:
            return "Bajo"
        if promedio >= 3.5 and ratio >= 0.45:
            return "Estable"
        return "Variable"


# ===========================================================
# PATRÓN REPOSITORY: Acceso a datos optimizado con CTEs
# ===========================================================

class SaludRepository:
    """
    Consolida las consultas de indicadores de salud, síntomas severos
    y entradas del diario para exportación PDF minimizando round-trips.
    """

    def __init__(self, connection_factory):
        self._get_connection = connection_factory

    def obtener_datos_periodo(self, user_id: int, dias: int = 7) -> Optional[Dict[str, Any]]:
        dias_offset = max(0, int(dias) - 1)
        dias_alerta_offset = max(dias_offset, 13)
        conn = self._get_connection()
        try:
            with conn.cursor() as cursor:
                cursor.execute(
                    """
                    WITH paciente_actual AS (
                        SELECT DNIPaciente
                        FROM Paciente
                        WHERE IdUsuario = %s
                        LIMIT 1
                    ),
                    fecha_base AS (
                        SELECT (NOW() AT TIME ZONE 'America/Lima')::date AS hoy
                    ),
                    diarios_periodo AS (
                        SELECT d.IdDiario, d.FechaRegistro::date AS Fecha, d.CalidadSueno
                        FROM DiarioSintoma d
                        JOIN paciente_actual p ON p.DNIPaciente = d.DNIPaciente
                        CROSS JOIN fecha_base fb
                        WHERE d.FechaRegistro::date >= fb.hoy - (%s * INTERVAL '1 day')
                    ),
                    sintomas_por_dia AS (
                        SELECT
                            dp.Fecha,
                            STRING_AGG(DISTINCT c.NombreSintoma, ', ' ORDER BY c.NombreSintoma) AS sintomas
                        FROM diarios_periodo dp
                        JOIN DetalleDiarioSintoma dd ON dd.IdDiario = dp.IdDiario
                        JOIN CatlogoSintoma c ON c.IdCatSintoma = dd.IdCatSintoma
                        GROUP BY dp.Fecha
                    ),
                    promedios_dia AS (
                        SELECT
                            dp.Fecha,
                            AVG(CAST(dp.CalidadSueno AS FLOAT)) AS promedio,
                            COUNT(DISTINCT dp.IdDiario) AS registros,
                            COALESCE(sd.sintomas, '') AS sintomas
                        FROM diarios_periodo dp
                        LEFT JOIN sintomas_por_dia sd ON sd.Fecha = dp.Fecha
                        GROUP BY dp.Fecha, sd.sintomas
                    ),
                    conteo_sintomas AS (
                        SELECT
                            c.NombreSintoma AS nombre,
                            COUNT(DISTINCT dd.IdDiario) AS cantidad,
                            ROUND(AVG(CAST(dd.Nivelinternsidad AS NUMERIC)), 1) AS intensidad_promedio
                        FROM DetalleDiarioSintoma dd
                        JOIN CatlogoSintoma c ON c.IdCatSintoma = dd.IdCatSintoma
                        JOIN diarios_periodo dp ON dp.IdDiario = dd.IdDiario
                        GROUP BY c.NombreSintoma
                        ORDER BY cantidad DESC, intensidad_promedio DESC, c.NombreSintoma ASC
                    ),
                    sintomas_severos_recientes AS (
                        SELECT
                            d.FechaRegistro::date AS fecha,
                            c.NombreSintoma AS nombre,
                            MAX(dd.Nivelinternsidad) AS max_intensidad
                        FROM DiarioSintoma d
                        JOIN paciente_actual p ON p.DNIPaciente = d.DNIPaciente
                        JOIN DetalleDiarioSintoma dd ON dd.IdDiario = d.IdDiario
                        JOIN CatlogoSintoma c ON c.IdCatSintoma = dd.IdCatSintoma
                        CROSS JOIN fecha_base fb
                        WHERE d.FechaRegistro::date >= fb.hoy - (%s * INTERVAL '1 day')
                        GROUP BY d.FechaRegistro::date, c.NombreSintoma
                    )
                    SELECT
                        (SELECT DNIPaciente FROM paciente_actual) AS dni,
                        (SELECT COUNT(DISTINCT IdDiario) FROM diarios_periodo) AS total_registros,
                        COALESCE(
                            (SELECT json_agg(
                                json_build_object(
                                    'fecha', Fecha,
                                    'promedio', promedio,
                                    'registros', registros,
                                    'sintomas', sintomas
                                ) ORDER BY Fecha ASC
                            ) FROM promedios_dia),
                            '[]'::json
                        ) AS dias_json,
                        COALESCE(
                            (SELECT json_agg(
                                json_build_object(
                                    'nombre', nombre,
                                    'cantidad', cantidad,
                                    'intensidadPromedio', intensidad_promedio
                                )
                            ) FROM conteo_sintomas),
                            '[]'::json
                        ) AS sintomas_json,
                        COALESCE(
                            (SELECT json_agg(
                                json_build_object(
                                    'fecha', fecha,
                                    'nombre', nombre,
                                    'intensidad', max_intensidad
                                ) ORDER BY fecha ASC
                            ) FROM sintomas_severos_recientes),
                            '[]'::json
                        ) AS severos_json
                    """,
                    (user_id, dias_offset, dias_alerta_offset),
                )
                fila = cursor.fetchone()
                if not fila or not fila[0]:
                    return None

                return {
                    "dni": fila[0],
                    "total_registros": int(fila[1] or 0),
                    "dias": fila[2] or [],
                    "sintomas": fila[3] or [],
                    "severos": fila[4] or [],
                }
        finally:
            conn.close()

    def obtener_detalle_diario_export(self, user_id: int, dias: int = 7) -> Dict[str, Any]:
        """Obtiene datos del usuario y entradas detalladas del Diario para el reporte PDF (RF-36)."""
        dias_offset = max(0, int(dias) - 1)
        conn = self._get_connection()
        try:
            with conn.cursor() as cursor:
                cursor.execute(
                    "SELECT Nombre, Apellidos, Etapa FROM Usuario WHERE IdUsuario = %s",
                    (user_id,),
                )
                u = cursor.fetchone()
                nombre_completo = f"{(u[0] or '').strip()} {(u[1] or '').strip()}".strip() if u else "Usuaria"
                etapa = (u[2] or "No definida") if u else "No definida"

                cursor.execute(
                    "SELECT DNIPaciente FROM Paciente WHERE IdUsuario = %s",
                    (user_id,),
                )
                p = cursor.fetchone()
                if not p:
                    return {
                        "paciente": nombre_completo,
                        "etapa": etapa,
                        "entradas": [],
                    }

                dni_paciente = p[0]
                cursor.execute(
                    """
                    SELECT
                        d.FechaRegistro::date AS fecha,
                        d.CalidadSueno,
                        COALESCE(d.ComentariosGenerales, '') AS comentarios,
                        COALESCE(
                            STRING_AGG(
                                c.NombreSintoma || ' (' || dd.Nivelinternsidad || '/5)',
                                ', ' ORDER BY dd.Nivelinternsidad DESC, c.NombreSintoma ASC
                            ),
                            ''
                        ) AS sintomas
                    FROM DiarioSintoma d
                    LEFT JOIN DetalleDiarioSintoma dd ON dd.IdDiario = d.IdDiario
                    LEFT JOIN CatlogoSintoma c ON c.IdCatSintoma = dd.IdCatSintoma
                    WHERE d.DNIPaciente = %s
                      AND d.FechaRegistro::date >= ((NOW() AT TIME ZONE 'America/Lima')::date - (%s * INTERVAL '1 day'))
                    GROUP BY d.IdDiario, d.FechaRegistro::date, d.CalidadSueno, d.ComentariosGenerales
                    ORDER BY d.FechaRegistro::date DESC, d.IdDiario DESC
                    LIMIT 60
                    """,
                    (dni_paciente, dias_offset),
                )
                filas = cursor.fetchall()
                entradas = [
                    {
                        "fecha": f[0].strftime("%d/%m/%Y") if f[0] else "",
                        "energia": _etiqueta_nivel_energia(float(f[1] or 0)),
                        "puntaje": int(f[1] or 0),
                        "sintomas": f[3] or "Sin síntomas registrados",
                        "nota": (f[2] or "").strip(),
                    }
                    for f in filas
                ]
                return {
                    "paciente": nombre_completo,
                    "etapa": etapa,
                    "entradas": entradas,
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
    Fachada de negocio para indicadores de salud (RF-31..RF-37):
    - Soporta rangos dinámicos 7d, 30d, 90d con caché por (user_id, rango)
    - Calcula KPIs, series para gráfico con tooltip, síntomas ordenados y alerta orientativa
    - Genera payload estructurado para exportación PDF
    """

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
        for rango in RANGOS_VALIDOS:
            self._cache.invalidate((user_id, rango))
        self._cache.invalidate(user_id)

    def obtener_indicadores(self, user_id: int, rango: str = "7d") -> Dict[str, Any]:
        rango_norm = normalizar_rango(rango)
        cfg = RANGOS_VALIDOS[rango_norm]
        total_dias = cfg["dias"]
        cache_key = (user_id, rango_norm)

        cached = self._cache.get(cache_key)
        if cached is not None:
            return cached

        datos = self._repo.obtener_datos_periodo(user_id, dias=total_dias)
        if not datos:
            resultado_vacio = {
                "rango": rango_norm,
                "rangoEtiqueta": cfg["etiqueta"],
                "totalDiasRango": total_dias,
                "diasRegistrados": 0,
                "calidadSueno": "Sin datos",
                "energia": "Sin datos",
                "promedioBienestar": 0,
                "bienestarSemana": self._construir_serie_bienestar({}, rango_norm),
                "sintomas": [],
                "alertaOrientativa": {"activa": False},
            }
            self._cache.set(cache_key, resultado_vacio)
            return resultado_vacio

        detalle_por_fecha: Dict[str, Dict[str, Any]] = {}
        for item in datos["dias"]:
            fecha_str = str(item.get("fecha") or "")
            if not fecha_str or item.get("promedio") is None:
                continue
            detalle_por_fecha[fecha_str] = {
                "promedio": float(item["promedio"]),
                "registros": int(item.get("registros") or 1),
                "sintomas": (item.get("sintomas") or "").strip(),
            }

        bienestar_serie = self._construir_serie_bienestar(detalle_por_fecha, rango_norm)
        dias_registrados = len(detalle_por_fecha)
        valores = [d["promedio"] for d in detalle_por_fecha.values()]
        promedio_bienestar = round(sum(valores) / len(valores), 1) if valores else 0

        calidad_sueno = self._strategy.evaluar_sueno(valores)
        energia = self._strategy.evaluar_energia(dias_registrados, total_dias, valores)

        total_registros = datos["total_registros"]
        sintomas = []
        if total_registros > 0:
            for item in datos["sintomas"]:
                cantidad = int(item.get("cantidad") or 0)
                porcentaje = min(100, round((cantidad / total_registros) * 100))
                sintomas.append({
                    "nombre": item["nombre"],
                    "cantidad": cantidad,
                    "porcentaje": porcentaje,
                    "intensidadPromedio": float(item.get("intensidadPromedio") or 0),
                })

        alerta = self.evaluar_alerta_orientativa(datos.get("severos") or [])

        resultado = {
            "rango": rango_norm,
            "rangoEtiqueta": cfg["etiqueta"],
            "totalDiasRango": total_dias,
            "diasRegistrados": dias_registrados,
            "calidadSueno": calidad_sueno,
            "energia": energia,
            "promedioBienestar": promedio_bienestar,
            "bienestarSemana": bienestar_serie,
            "sintomas": sintomas,
            "alertaOrientativa": alerta,
        }
        self._cache.set(cache_key, resultado)
        return resultado

    def obtener_datos_exportacion(self, user_id: int, rango: str = "7d") -> Dict[str, Any]:
        """Combina indicadores de salud y detalle del Diario para generar PDF (RF-36)."""
        rango_norm = normalizar_rango(rango)
        total_dias = RANGOS_VALIDOS[rango_norm]["dias"]
        indicadores = self.obtener_indicadores(user_id, rango=rango_norm)
        detalle = self._repo.obtener_detalle_diario_export(user_id, dias=total_dias)
        hoy = _hoy_peru()
        return {
            "generadoEn": hoy.strftime("%d/%m/%Y"),
            "paciente": detalle["paciente"],
            "etapa": detalle["etapa"],
            "indicadores": indicadores,
            "diario": detalle["entradas"],
        }

    @staticmethod
    def evaluar_alerta_orientativa(registros_sintomas: List[Dict[str, Any]]) -> Dict[str, Any]:
        """
        RF-37: Detecta síntomas severos registrados en >= 3 días consecutivos.
        Severo = intensidad >= 4, o síntoma prioritario (insomnio, ansiedad, etc.) con intensidad >= 3.
        """
        if not registros_sintomas:
            return {"activa": False}

        fechas_por_sintoma: Dict[str, List[Tuple[datetime.date, int]]] = {}
        for item in registros_sintomas:
            nombre = (item.get("nombre") or "").strip()
            fecha_raw = str(item.get("fecha") or "")
            intensidad = int(item.get("intensidad") or 0)
            if not nombre or not fecha_raw:
                continue

            es_prioritario = any(k in nombre.lower() for k in SINTOMAS_PRIORITARIOS_KEYWORDS)
            es_severo = intensidad >= 4 or (es_prioritario and intensidad >= 3)
            if not es_severo:
                continue

            try:
                fecha_dt = datetime.date.fromisoformat(fecha_raw[:10])
            except ValueError:
                continue

            fechas_por_sintoma.setdefault(nombre, []).append((fecha_dt, intensidad))

        detectados: List[Dict[str, Any]] = []
        for nombre, pares in fechas_por_sintoma.items():
            # Ordenar por fecha ascendente y deduplicar fechas quedándonos con la mayor intensidad
            mapa_fechas: Dict[datetime.date, int] = {}
            for f, inten in pares:
                mapa_fechas[f] = max(mapa_fechas.get(f, 0), inten)
            fechas_ord = sorted(mapa_fechas.keys())

            mejor_racha = 1
            racha_actual = 1
            intensidades_mejor = [mapa_fechas[fechas_ord[0]]]
            intensidades_actual = [mapa_fechas[fechas_ord[0]]]

            for i in range(1, len(fechas_ord)):
                if (fechas_ord[i] - fechas_ord[i - 1]).days == 1:
                    racha_actual += 1
                    intensidades_actual.append(mapa_fechas[fechas_ord[i]])
                    if racha_actual >= mejor_racha:
                        mejor_racha = racha_actual
                        intensidades_mejor = list(intensidades_actual)
                else:
                    racha_actual = 1
                    intensidades_actual = [mapa_fechas[fechas_ord[i]]]

            if mejor_racha >= 3:
                prom_int = round(sum(intensidades_mejor) / len(intensidades_mejor), 1)
                detectados.append({
                    "nombre": nombre,
                    "diasConsecutivos": mejor_racha,
                    "intensidadPromedio": prom_int,
                })

        if not detectados:
            return {"activa": False}

        detectados.sort(key=lambda x: (-x["diasConsecutivos"], -x["intensidadPromedio"], x["nombre"]))
        principal = detectados[0]
        nombres_lista = ", ".join(d["nombre"] for d in detectados[:2])
        mensaje = (
            f"Registraste {nombres_lista} con intensidad elevada durante {principal['diasConsecutivos']} días consecutivos. "
            "Si estos síntomas persisten, conversar con una especialista puede ayudarte a encontrar alivio y un plan adecuado para ti."
        )

        return {
            "activa": True,
            "titulo": "Seguimiento orientativo de tus síntomas",
            "mensaje": mensaje,
            "sintomasDetectados": detectados[:3],
            "ctaTexto": "Agendar con una especialista",
            "ctaUrl": "especialistas.html",
        }

    def _construir_serie_bienestar(
        self,
        detalle_por_fecha: Dict[str, Dict[str, Any]],
        rango: str,
    ) -> List[Dict[str, Any]]:
        hoy = _hoy_peru()

        if rango == "7d":
            # Ventana de los últimos 7 días (etiqueta corta + detalle completo para tooltip RF-33)
            serie = []
            for i in range(6, -1, -1):
                fecha = hoy - datetime.timedelta(days=i)
                info = detalle_por_fecha.get(fecha.isoformat())
                valor = round(info["promedio"], 1) if info else 0
                serie.append({
                    "dia": DIAS_SEMANA_CORTOS[fecha.weekday()],
                    "fecha": fecha.isoformat(),
                    "fechaCorta": fecha.strftime("%d/%m"),
                    "valor": valor,
                    "nivel": _etiqueta_nivel_energia(valor),
                    "registros": info["registros"] if info else 0,
                    "sintomas": info["sintomas"] if info else "",
                })
            return serie

        if rango == "30d":
            # 5 bloques de 6 días para mantener un gráfico de barras legible con tooltip por rango
            return self._construir_bloques(detalle_por_fecha, hoy, total_dias=30, tam_bloque=6, prefijo="Sem")

        # 90d: 6 bloques quincenales (15 días c/u)
        return self._construir_bloques(detalle_por_fecha, hoy, total_dias=90, tam_bloque=15, prefijo="Q")

    def _construir_bloques(
        self,
        detalle_por_fecha: Dict[str, Dict[str, Any]],
        hoy: datetime.date,
        total_dias: int,
        tam_bloque: int,
        prefijo: str,
    ) -> List[Dict[str, Any]]:
        inicio_total = hoy - datetime.timedelta(days=total_dias - 1)
        bloques: List[Dict[str, Any]] = []
        num_bloques = total_dias // tam_bloque

        for idx in range(num_bloques):
            desde = inicio_total + datetime.timedelta(days=idx * tam_bloque)
            hasta = min(hoy, desde + datetime.timedelta(days=tam_bloque - 1))
            valores = []
            dias_con_registro = 0
            sintomas_set: List[str] = []

            cursor_fecha = desde
            while cursor_fecha <= hasta:
                info = detalle_por_fecha.get(cursor_fecha.isoformat())
                if info:
                    valores.append(info["promedio"])
                    dias_con_registro += 1
                    if info["sintomas"]:
                        for s in info["sintomas"].split(", "):
                            if s and s not in sintomas_set:
                                sintomas_set.append(s)
                cursor_fecha += datetime.timedelta(days=1)

            promedio = round(sum(valores) / len(valores), 1) if valores else 0
            etiqueta = f"{desde.day} {MESES_CORTOS[desde.month - 1]}"
            bloques.append({
                "dia": etiqueta,
                "fecha": desde.isoformat(),
                "fechaCorta": f"{desde.strftime('%d/%m')} - {hasta.strftime('%d/%m')}",
                "valor": promedio,
                "nivel": _etiqueta_nivel_energia(promedio),
                "registros": dias_con_registro,
                "sintomas": ", ".join(sintomas_set[:4]),
            })
        return bloques
