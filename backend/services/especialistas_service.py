import re
import unicodedata
from typing import Any, Dict, List, Optional
from services.salud_service import TTLCache
from services.citas_rules_service import (
    ahora_peru,
    cita_ya_finalizo,
    generar_codigo_reserva,
    generar_enlace_videollamada,
    puede_reprogramar_cita,
    puede_unirse_videollamada,
)


NOMBRES_MASCULINOS = {
    "jorge", "ricardo", "carlos", "luis", "miguel", "diego",
    "andrés", "andres", "josé", "jose", "fernando", "daniel", "alejandro",
}

# Perfiles curados de respaldo por especialidad para RF-41 cuando las columnas
# opcionales en la tabla Doctor aún no tienen contenido personalizado.
PERFILES_POR_ESPECIALIDAD: Dict[str, Dict[str, Any]] = {
    "ginecologia": {
        "biografia": (
            "Especialista en salud integral de la mujer enfocada en el acompañamiento clínico "
            "durante la perimenopausia, menopausia y postmenopausia con medicina basada en evidencia."
        ),
        "experienciaMenopausia": (
            "Más de 8 años atendiendo síntomas vasomotores, salud urogenital, terapia hormonal "
            "individualizada y prevención de osteoporosis."
        ),
        "idiomas": ["Español", "Inglés"],
    },
    "endocrinologia": {
        "biografia": (
            "Médica especialista en equilibrio hormonal y metabólico, dedicada a evaluar cambios "
            "tiroideos, resistencia a la insulina y transición endocrina en la mediana edad."
        ),
        "experienciaMenopausia": (
            "Amplia experiencia en manejo endocrino del climaterio, salud ósea, perfil metabólico "
            "y ajuste hormonal seguro para mujeres en transición menopáusica."
        ),
        "idiomas": ["Español", "Inglés"],
    },
    "neuropsicologia": {
        "biografia": (
            "Especialista en cognición y salud cerebral femenina, enfocada en estrategias prácticas "
            "para memoria, atención, claridad mental y calidad del sueño."
        ),
        "experienciaMenopausia": (
            "Más de 6 años acompañando a mujeres con niebla mental, fatiga cognitiva y trastornos "
            "del descanso asociados a los cambios hormonales."
        ),
        "idiomas": ["Español"],
    },
    "nutricion": {
        "biografia": (
            "Nutricionista clínica orientada a la salud hormonal femenina, diseñando planes "
            "antiinflamatorios sostenibles sin restricciones extremas."
        ),
        "experienciaMenopausia": (
            "Experiencia en nutrición para perimenopausia y menopausia: preservación de masa "
            "muscular, salud ósea, microbiota y control de bochornos."
        ),
        "idiomas": ["Español", "Inglés"],
    },
    "psicologia": {
        "biografia": (
            "Psicóloga clínica con enfoque compasivo y basado en evidencia para el manejo del "
            "estrés, ansiedad, cambios del estado de ánimo y autocuidado."
        ),
        "experienciaMenopausia": (
            "Más de 7 años acompañando procesos emocionales en perimenopausia y menopausia, "
            "higiene del sueño y regulación del estrés."
        ),
        "idiomas": ["Español"],
    },
    "psiquiatria": {
        "biografia": (
            "Médica psiquiatra especializada en salud mental femenina y trastornos del sueño y "
            "del ánimo vinculados a etapas de transición hormonal."
        ),
        "experienciaMenopausia": (
            "Experiencia clínica en abordaje integral de insomnio persistente, ansiedad y "
            "cambios anímicos durante la perimenopausia y menopausia."
        ),
        "idiomas": ["Español", "Inglés"],
    },
}

PERFIL_DEFAULT: Dict[str, Any] = {
    "biografia": (
        "Profesional de la salud comprometida con el acompañamiento cercano, empático y "
        "personalizado en salud femenina y bienestar integral."
    ),
    "experienciaMenopausia": (
        "Experiencia en atención clínica multidisciplinaria orientada a síntomas y bienestar "
        "durante la perimenopausia y menopausia."
    ),
    "idiomas": ["Español"],
}


def normalizar_texto(texto: Optional[str]) -> str:
    """Normaliza cadenas para búsquedas sin distinguir mayúsculas ni tildes."""
    if not texto:
        return ""
    sin_tildes = unicodedata.normalize("NFKD", str(texto))
    sin_tildes = "".join(c for c in sin_tildes if not unicodedata.combining(c))
    return re.sub(r"\s+", " ", sin_tildes).strip().lower()


def _formatear_nombre_doctor(nombre: str, apellidos: str) -> str:
    prefijo = "Dr." if (nombre or "").strip().lower() in NOMBRES_MASCULINOS else "Dra."
    return f"{prefijo} {nombre} {apellidos}".strip()


def _calcular_iniciales(nombre_formateado: str) -> str:
    sin_prefijo = re.sub(r"^(Dra\.|Dr\.)\s*", "", nombre_formateado or "", flags=re.IGNORECASE).strip()
    partes = [p for p in sin_prefijo.split() if p]
    if not partes:
        return "NP"
    primera = partes[0][0]
    segunda = partes[1][0] if len(partes) > 1 else (partes[0][1] if len(partes[0]) > 1 else "")
    return (primera + segunda).upper() or "NP"


def _parsear_idiomas(idiomas_raw: Any, fallback: List[str]) -> List[str]:
    if isinstance(idiomas_raw, list):
        limpios = [str(i).strip() for i in idiomas_raw if str(i).strip()]
        return limpios or list(fallback)
    if isinstance(idiomas_raw, str) and idiomas_raw.strip():
        limpios = [p.strip() for p in re.split(r"[,;/|]", idiomas_raw) if p.strip()]
        return limpios or list(fallback)
    return list(fallback)


def _resolver_modalidades(
    ofrece_virtual_raw: Any,
    ofrece_presencial_raw: Any,
    centro_afiliado: Optional[str],
) -> Dict[str, Any]:
    """
    Determina las modalidades de atención del especialista (RF-42).
    Si la BD no define explícitamente OfreceVirtual, los especialistas con clínica
    afiliada externa se marcan como solo presencial y los de la red NeuroPausa como
    virtual y presencial.
    """
    if ofrece_presencial_raw is None:
        ofrece_presencial = True
    else:
        ofrece_presencial = bool(ofrece_presencial_raw)

    if ofrece_virtual_raw is None:
        ofrece_virtual = not bool((centro_afiliado or "").strip())
    else:
        ofrece_virtual = bool(ofrece_virtual_raw)

    # Garantizar al menos una modalidad válida
    if not ofrece_presencial and not ofrece_virtual:
        ofrece_presencial = True

    modalidades: List[str] = []
    if ofrece_presencial:
        modalidades.append("Presencial")
    if ofrece_virtual:
        modalidades.append("Virtual")

    if ofrece_virtual and ofrece_presencial:
        etiqueta = "Virtual y presencial"
    elif ofrece_virtual:
        etiqueta = "Solo virtual (en línea)"
    else:
        etiqueta = "Solo presencial en clínica"

    return {
        "ofreceVirtual": ofrece_virtual,
        "ofrecePresencial": ofrece_presencial,
        "soloPresencial": ofrece_presencial and not ofrece_virtual,
        "modalidades": modalidades,
        "modalidadEtiqueta": etiqueta,
    }


def _resolver_sedes_doctor(
    centro_afiliado: Optional[str],
    sedes_catalogo: List[Dict[str, Any]],
    ofrece_presencial: bool,
) -> List[Dict[str, Any]]:
    if not ofrece_presencial:
        return []

    centro = (centro_afiliado or "").strip()
    if centro:
        centro_norm = normalizar_texto(centro)
        coincidentes = [
            s for s in sedes_catalogo
            if centro_norm in normalizar_texto(s.get("nombre"))
            or normalizar_texto(s.get("nombre")) in centro_norm
        ]
        if coincidentes:
            return coincidentes
        return [{"id": None, "nombre": centro, "direccion": "Clínica afiliada"}]

    return list(sedes_catalogo)


def _enriquecer_doctor(
    d: Dict[str, Any],
    sedes_catalogo: List[Dict[str, Any]],
) -> Dict[str, Any]:
    nombre_raw = d.get("nombre_raw", "")
    apellidos_raw = d.get("apellidos_raw", "")
    nombre_formateado = _formatear_nombre_doctor(nombre_raw, apellidos_raw)
    especialidad = (d.get("especialidad") or "").strip()
    centro_afiliado = (d.get("centro_afiliado") or "").strip() or None

    esp_key = normalizar_texto(especialidad)
    perfil_base = PERFILES_POR_ESPECIALIDAD.get(esp_key, PERFIL_DEFAULT)

    biografia = (d.get("biografia") or "").strip() or perfil_base["biografia"]
    experiencia = (d.get("experiencia_menopausia") or "").strip() or perfil_base["experienciaMenopausia"]
    idiomas = _parsear_idiomas(d.get("idiomas"), perfil_base["idiomas"])
    foto_url = (d.get("foto_url") or "").strip() or None

    mod_info = _resolver_modalidades(
        d.get("ofrece_virtual"),
        d.get("ofrece_presencial"),
        centro_afiliado,
    )
    sedes_disponibles = _resolver_sedes_doctor(
        centro_afiliado,
        sedes_catalogo,
        mod_info["ofrecePresencial"],
    )

    if centro_afiliado:
        sede_principal = centro_afiliado
    elif sedes_disponibles:
        sede_principal = (
            sedes_disponibles[0]["nombre"]
            if len(sedes_disponibles) == 1
            else f"{len(sedes_disponibles)} sedes NeuroPausa"
        )
    else:
        sede_principal = "Atención en línea"

    return {
        "dni": d["dni"],
        "nombre": nombre_formateado,
        "iniciales": _calcular_iniciales(nombre_formateado),
        "fotoUrl": foto_url,
        "idEspecialidad": d.get("id_especialidad"),
        "especialidad": especialidad,
        "centroAfiliado": centro_afiliado,
        "sedePrincipal": sede_principal,
        "sedesDisponibles": sedes_disponibles,
        "biografia": biografia,
        "experienciaMenopausia": experiencia,
        "idiomas": idiomas,
        **mod_info,
    }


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
        self._schema_checked = False
        self._extended_columns_available = False

    def _asegurar_columnas_doctor(self, conn, cursor) -> bool:
        if self._schema_checked:
            return self._extended_columns_available
        try:
            cursor.execute("ALTER TABLE Doctor ADD COLUMN IF NOT EXISTS Biografia TEXT")
            cursor.execute("ALTER TABLE Doctor ADD COLUMN IF NOT EXISTS ExperienciaMenopausia TEXT")
            cursor.execute("ALTER TABLE Doctor ADD COLUMN IF NOT EXISTS Idiomas TEXT")
            cursor.execute("ALTER TABLE Doctor ADD COLUMN IF NOT EXISTS OfreceVirtual BOOLEAN")
            cursor.execute("ALTER TABLE Doctor ADD COLUMN IF NOT EXISTS OfrecePresencial BOOLEAN")
            cursor.execute("ALTER TABLE Doctor ADD COLUMN IF NOT EXISTS FotoUrl TEXT")
            conn.commit()
            self._extended_columns_available = True
        except Exception:
            try:
                conn.rollback()
            except Exception:
                pass
            self._extended_columns_available = False
        self._schema_checked = True
        return self._extended_columns_available

    def obtener_catalogo_completo(self) -> Dict[str, List[Dict[str, Any]]]:
        conn = self._get_connection()
        try:
            cursor = conn.cursor()
            con_extendidas = self._asegurar_columnas_doctor(conn, cursor)

            if con_extendidas:
                columnas_extra = """,
                        d.Biografia AS biografia,
                        d.ExperienciaMenopausia AS experiencia_menopausia,
                        d.Idiomas AS idiomas,
                        d.OfreceVirtual AS ofrece_virtual,
                        d.OfrecePresencial AS ofrece_presencial,
                        d.FotoUrl AS foto_url"""
            else:
                columnas_extra = ""

            cursor.execute(
                f"""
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
                        d.CentroAfiliado AS centro_afiliado{columnas_extra}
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

            doctores = [_enriquecer_doctor(d, sedes) for d in doctores_raw]

            return {
                "especialidades": especialidades,
                "doctores": doctores,
                "sedes": sedes,
            }
        finally:
            conn.close()

    def _asegurar_esquema_citas(self, conn, cursor) -> None:
        if getattr(self, "_citas_schema_checked", False):
            return
        try:
            cursor.execute("ALTER TABLE Cita ADD COLUMN IF NOT EXISTS CodigoReserva VARCHAR(40)")
            cursor.execute("ALTER TABLE Cita ADD COLUMN IF NOT EXISTS EnlaceVirtual TEXT")
            cursor.execute("ALTER TABLE Cita ADD COLUMN IF NOT EXISTS Calificacion INTEGER")
            cursor.execute("ALTER TABLE Cita ADD COLUMN IF NOT EXISTS ResenaPrivada TEXT")
            # RF-47, RF-48 y RNF-13: Índices únicos parciales anti-colisiones en BD (solo citas activas no canceladas)
            cursor.execute(
                """
                CREATE UNIQUE INDEX IF NOT EXISTS idx_cita_doctor_fecha_activa
                ON Cita (DNIDoctor, FechaHoraCita)
                WHERE COALESCE(Estado, 'Programada') <> 'Cancelada'
                """
            )
            cursor.execute(
                """
                CREATE UNIQUE INDEX IF NOT EXISTS idx_cita_paciente_fecha_activa
                ON Cita (DNIPaciente, FechaHoraCita)
                WHERE COALESCE(Estado, 'Programada') <> 'Cancelada'
                """
            )
            conn.commit()
            self._citas_schema_checked = True
        except Exception:
            try:
                conn.rollback()
            except Exception:
                pass

    def obtener_citas_usuario(self, user_id: int) -> List[Dict[str, Any]]:
        conn = self._get_connection()
        try:
            cursor = conn.cursor()
            self._asegurar_esquema_citas(conn, cursor)
            ahora = ahora_peru()

            # RF-52: Marcar automáticamente como Realizada las citas cuya fecha y hora ya finalizaron (+30 min)
            try:
                limite_finalizada = ahora - __import__("datetime").timedelta(minutes=30)
                cursor.execute(
                    """
                    UPDATE Cita
                    SET Estado = 'Realizada'
                    WHERE DNIPaciente = (SELECT DNIPaciente FROM Paciente WHERE IdUsuario = %s LIMIT 1)
                      AND COALESCE(Estado, 'Programada') IN ('Programada', 'Confirmada')
                      AND FechaHoraCita <= %s
                    """,
                    (user_id, limite_finalizada),
                )
                conn.commit()
            except Exception:
                try:
                    conn.rollback()
                except Exception:
                    pass

            cursor.execute(
                """
                SELECT
                    c.IdCita,
                    c.FechaHoraCita,
                    c.TipoCita,
                    c.Estado,
                    d.DNIDoctor,
                    d.Nombre,
                    d.Apellidos,
                    (
                        SELECT STRING_AGG(e.Nombre, ', ')
                        FROM DoctorEspecialidad de
                        JOIN EspecialidadMedica e ON e.IdEspecialidad = de.IdEspecialidad
                        WHERE de.DNIDoctor = d.DNIDoctor
                    ) AS Especialidad,
                    c.IdSede,
                    s.NombreSede,
                    s.Direccion,
                    c.CodigoReserva,
                    c.EnlaceVirtual,
                    c.Calificacion,
                    c.ResenaPrivada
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
                id_cita = f[0]
                fecha_dt = f[1]
                modalidad = f[2] or "Presencial"
                estado_raw = f[3] or "Programada"
                if estado_raw in ("Programada", "Confirmada") and fecha_dt and cita_ya_finalizo(fecha_dt, ahora):
                    estado_norm = "Realizada"
                elif estado_raw == "Programada":
                    estado_norm = "Confirmada"
                else:
                    estado_norm = estado_raw

                codigo = (f[11] or "").strip() or (
                    generar_codigo_reserva(id_cita, fecha_dt) if fecha_dt else f"NP-{id_cita:04d}"
                )
                enlace = (f[12] or "").strip() or (
                    generar_enlace_videollamada(codigo) if modalidad == "Virtual" else ""
                )
                puede_unirse = puede_unirse_videollamada(fecha_dt, modalidad, estado_norm, ahora)
                puede_reprog, _ = (
                    puede_reprogramar_cita(fecha_dt, estado_norm, ahora)
                    if fecha_dt
                    else (False, None)
                )

                citas.append({
                    "idCita": id_cita,
                    "codigoReserva": codigo,
                    "fechaHora": fecha_dt.isoformat() if fecha_dt else "",
                    "modalidad": modalidad,
                    "estado": estado_norm,
                    "dniDoctor": f[4],
                    "doctor": _formatear_nombre_doctor(f[5] or "", f[6] or ""),
                    "especialidad": f[7] or "Especialista",
                    "idSede": f[8],
                    "sede": f[9] or "",
                    "direccionSede": f[10] or "",
                    "enlaceVirtual": enlace if modalidad == "Virtual" else "",
                    "puedeUnirse": puede_unirse,
                    "puedeReprogramar": puede_reprog,
                    "puedeCancelar": estado_norm == "Confirmada" and bool(fecha_dt and fecha_dt > ahora),
                    "calificacion": int(f[13]) if f[13] is not None else None,
                    "resenaPrivada": (f[14] or "").strip(),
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

    def invalidar_catalogo(self) -> None:
        self._cache_catalogo.invalidate(self.CATALOGO_KEY)

    def obtener_especialidades(self) -> List[Dict[str, Any]]:
        return self.obtener_catalogo()["especialidades"]

    def obtener_doctores(
        self,
        id_especialidad: Optional[str] = None,
        query: Optional[str] = None,
        modalidad: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        doctores = self.obtener_catalogo()["doctores"]

        if id_especialidad:
            esp_str = str(id_especialidad).strip()
            esp_norm = normalizar_texto(esp_str)
            doctores = [
                d for d in doctores
                if str(d.get("idEspecialidad")) == esp_str
                or normalizar_texto(d.get("especialidad")) == esp_norm
            ]

        if query:
            q_norm = normalizar_texto(query)
            if q_norm:
                doctores = [
                    d for d in doctores
                    if q_norm in normalizar_texto(d.get("nombre"))
                    or q_norm in normalizar_texto(d.get("especialidad"))
                    or q_norm in normalizar_texto(d.get("sedePrincipal"))
                ]

        if modalidad:
            mod_norm = normalizar_texto(modalidad)
            if mod_norm == "virtual":
                doctores = [d for d in doctores if d.get("ofreceVirtual")]
            elif mod_norm == "presencial":
                doctores = [d for d in doctores if d.get("ofrecePresencial")]

        return doctores

    def obtener_doctor_por_dni(self, dni: str) -> Optional[Dict[str, Any]]:
        dni_limpio = str(dni or "").strip()
        if not dni_limpio:
            return None
        for d in self.obtener_catalogo()["doctores"]:
            if str(d.get("dni")) == dni_limpio:
                return d
        return None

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
