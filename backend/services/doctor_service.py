import datetime
import re
import threading
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import urlparse

from services.citas_rules_service import (
    DURACION_BLOQUE_MINUTOS,
    ahora_peru,
    cita_ya_finalizo,
    generar_codigo_reserva,
    generar_enlace_videollamada,
)
from services.diario_service import calcular_racha_diario, fecha_hoy_peru


DIAS_SEMANA_ES = (
    "Lunes",
    "Martes",
    "Miércoles",
    "Jueves",
    "Viernes",
    "Sábado",
    "Domingo",
)

ESTADOS_SEGUIMIENTO_VALIDOS = {"Realizada", "No asistió"}
TIPOS_BLOQUEO_VALIDOS = {"Descanso", "Vacaciones", "Congreso", "Otro"}
DOMINIOS_VIDEO_PERMITIDOS = (
    "meet.google.com",
    "zoom.us",
    "meet.jit.si",
    "teams.microsoft.com",
    "teams.live.com",
)
MAX_NOTAS_CLINICAS = 1500
MAX_MOTIVO_BLOQUEO = 300


def normalizar_rol(nombre_rol: Optional[str]) -> str:
    raw = (nombre_rol or "").strip().lower()
    if raw in ("doctor", "especialista", "medico", "médico"):
        return "Doctor"
    if raw in ("admin", "administrador"):
        return "Admin"
    return "Paciente"


def validar_enlace_videollamada(url_raw: Optional[str]) -> Tuple[bool, str, Optional[str]]:
    """
    RF-79: Valida que el enlace de videollamada sea HTTPS y pertenezca a
    Google Meet, Zoom (incluyendo subdominios *.zoom.us), Jitsi o Teams.
    """
    url = (url_raw or "").strip()
    if not url:
        return False, "", "Ingresa el enlace de la videollamada (Google Meet o Zoom)."
    if len(url) > 500:
        return False, url, "El enlace de videollamada es demasiado largo."

    parsed = urlparse(url)
    if parsed.scheme.lower() != "https":
        return False, url, "El enlace de videollamada debe comenzar con https://"

    host = (parsed.hostname or "").lower()
    if not host:
        return False, url, "El enlace de videollamada no tiene un dominio válido."

    dominio_valido = any(
        host == dom or host.endswith(f".{dom}")
        for dom in DOMINIOS_VIDEO_PERMITIDOS
    )
    if not dominio_valido:
        return (
            False,
            url,
            "Usa un enlace válido de Google Meet (meet.google.com), Zoom (zoom.us), Jitsi o Teams.",
        )

    if not parsed.path or parsed.path == "/":
        return False, url, "Incluye la ruta completa de la sala de videollamada."

    return True, url, None


def validar_seguimiento_cita(
    estado_raw: Optional[str],
    notas_raw: Optional[str],
) -> Tuple[Optional[Dict[str, str]], Optional[str]]:
    """RF-76: Valida estado (Realizada / No asistió) y notas clínicas breves."""
    estado_limpio = (estado_raw or "").strip()
    mapa_estados = {
        "realizada": "Realizada",
        "no asistio": "No asistió",
        "no asistió": "No asistió",
    }
    estado = mapa_estados.get(estado_limpio.lower())
    if not estado:
        return None, "El estado debe ser 'Realizada' o 'No asistió'."

    notas = (notas_raw or "").strip()
    if len(notas) > MAX_NOTAS_CLINICAS:
        return (
            None,
            f"Las notas clínicas no pueden superar los {MAX_NOTAS_CLINICAS} caracteres.",
        )

    return {"estado": estado, "notasClinicas": notas}, None


def _parsear_hora_hhmm(hora_raw: Any) -> Optional[datetime.time]:
    if isinstance(hora_raw, datetime.time):
        return hora_raw.replace(second=0, microsecond=0)
    texto = str(hora_raw or "").strip()
    if not re.match(r"^\d{2}:\d{2}(:\d{2})?$", texto):
        return None
    try:
        partes = [int(p) for p in texto.split(":")]
        return datetime.time(partes[0], partes[1], 0)
    except ValueError:
        return None


def validar_horarios_disponibilidad(
    horarios_raw: Any,
) -> Tuple[Optional[List[Dict[str, Any]]], Optional[str]]:
    """
    RF-75: Valida la lista de horarios semanales por modalidad y sede.
    Cada bloque debe estar en múltiplos de 30 min y con horaInicio < horaFin.
    """
    if not isinstance(horarios_raw, list):
        return None, "El formato de horarios debe ser una lista."

    validados: List[Dict[str, Any]] = []
    por_dia_modalidad: Dict[Tuple[int, str, Optional[int]], List[Tuple[int, int]]] = {}

    for idx, item in enumerate(horarios_raw):
        if not isinstance(item, dict):
            return None, f"Horario #{idx + 1} inválido."

        try:
            dia = int(item.get("diaSemana"))
        except (TypeError, ValueError):
            return None, f"Día de la semana inválido en horario #{idx + 1}."
        if dia < 0 or dia > 6:
            return None, "El día de la semana debe estar entre 0 (Lunes) y 6 (Domingo)."

        modalidad = (item.get("modalidad") or "").strip()
        if modalidad not in ("Presencial", "Virtual"):
            return None, f"Modalidad inválida en horario #{idx + 1} (usa Presencial o Virtual)."

        id_sede_raw = item.get("idSede")
        id_sede: Optional[int] = None
        if modalidad == "Presencial":
            if id_sede_raw is None or str(id_sede_raw).strip() == "":
                return None, f"Selecciona una sede para el horario presencial del {DIAS_SEMANA_ES[dia]}."
            try:
                id_sede = int(id_sede_raw)
            except (TypeError, ValueError):
                return None, f"Sede inválida en horario #{idx + 1}."

        h_ini = _parsear_hora_hhmm(item.get("horaInicio"))
        h_fin = _parsear_hora_hhmm(item.get("horaFin"))
        if not h_ini or not h_fin:
            return None, f"Formato de hora inválido en horario #{idx + 1} (usa HH:MM)."

        if (h_ini.minute % DURACION_BLOQUE_MINUTOS) != 0 or (h_fin.minute % DURACION_BLOQUE_MINUTOS) != 0:
            return None, "Las horas de inicio y fin deben estar en intervalos de 30 minutos (ej. 08:00, 08:30)."

        min_ini = h_ini.hour * 60 + h_ini.minute
        min_fin = h_fin.hour * 60 + h_fin.minute
        if min_fin <= min_ini:
            return None, f"La hora de fin debe ser mayor a la hora de inicio ({DIAS_SEMANA_ES[dia]})."
        if (min_fin - min_ini) < DURACION_BLOQUE_MINUTOS:
            return None, "Cada franja horaria debe durar al menos 30 minutos."

        activo = bool(item.get("activo", True))
        if activo:
            clave = (dia, modalidad, id_sede)
            existentes = por_dia_modalidad.setdefault(clave, [])
            for prev_ini, prev_fin in existentes:
                if min_ini < prev_fin and min_fin > prev_ini:
                    return None, f"Tienes horarios superpuestos el {DIAS_SEMANA_ES[dia]} ({modalidad})."
            existentes.append((min_ini, min_fin))

        validados.append({
            "diaSemana": dia,
            "modalidad": modalidad,
            "idSede": id_sede,
            "horaInicio": h_ini,
            "horaFin": h_fin,
            "activo": activo,
        })

    return validados, None


def validar_bloqueo_doctor(
    datos: Dict[str, Any],
) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """RF-75: Valida fechas, tipo y motivo de un bloqueo de descanso o vacaciones."""
    if not isinstance(datos, dict):
        return None, "Datos de bloqueo inválidos."

    f_ini_raw = (datos.get("fechaInicio") or "").strip()
    f_fin_raw = (datos.get("fechaFin") or f_ini_raw).strip()
    if not f_ini_raw:
        return None, "Selecciona la fecha de inicio del bloqueo."

    try:
        fecha_inicio = datetime.date.fromisoformat(f_ini_raw)
        fecha_fin = datetime.date.fromisoformat(f_fin_raw)
    except ValueError:
        return None, "Formato de fecha inválido (usa YYYY-MM-DD)."

    if fecha_fin < fecha_inicio:
        return None, "La fecha de fin no puede ser anterior a la fecha de inicio."

    if (fecha_fin - fecha_inicio).days > 180:
        return None, "Un bloqueo no puede exceder los 180 días consecutivos."

    tipo_raw = (datos.get("tipo") or "Descanso").strip()
    tipo = tipo_raw if tipo_raw in TIPOS_BLOQUEO_VALIDOS else "Descanso"

    motivo = (datos.get("motivo") or "").strip()
    if len(motivo) > MAX_MOTIVO_BLOQUEO:
        return None, f"El motivo no puede superar los {MAX_MOTIVO_BLOQUEO} caracteres."

    return {
        "fechaInicio": fecha_inicio,
        "fechaFin": fecha_fin,
        "tipo": tipo,
        "motivo": motivo,
    }, None


def calcular_rango_agenda(
    vista: str,
    fecha_base: datetime.date,
) -> Tuple[datetime.date, datetime.date]:
    """RF-74: Calcula rango [fecha_inicio, fecha_fin] para vista diaria o semanal (Lunes-Domingo)."""
    if (vista or "").strip().lower() == "semanal":
        inicio_semana = fecha_base - datetime.timedelta(days=fecha_base.weekday())
        fin_semana = inicio_semana + datetime.timedelta(days=6)
        return inicio_semana, fin_semana
    return fecha_base, fecha_base


class DoctorRepository:
    """
    Repositorio del Módulo 9 (Rol Doctor / Especialista):
    - Asegura el esquema de forma idempotente (columnas y tablas)
    - Resuelve vinculación Usuario <-> Doctor
    - Gestiona agenda, horarios de atención, bloqueos, seguimiento clínico,
      enlaces virtuales y acceso autorizado al historial resumido del diario.
    """

    def __init__(self, connection_factory: Callable[[], Any]):
        self._get_connection = connection_factory
        self._schema_ready = False
        self._schema_lock = threading.Lock()

    def asegurar_esquema(self, conn=None, cursor=None) -> None:
        if self._schema_ready:
            return
        with self._schema_lock:
            if self._schema_ready:
                return
            own_conn = conn is None
            if own_conn:
                conn = self._get_connection()
                cursor = conn.cursor()
            try:
                cursor.execute(
                    "ALTER TABLE Doctor ADD COLUMN IF NOT EXISTS IdUsuario INTEGER REFERENCES Usuario(IdUsuario) ON DELETE SET NULL"
                )
                cursor.execute(
                    "ALTER TABLE Doctor ADD COLUMN IF NOT EXISTS Correo VARCHAR(180)"
                )
                cursor.execute(
                    "ALTER TABLE Cita ADD COLUMN IF NOT EXISTS CodigoReserva VARCHAR(40)"
                )
                cursor.execute(
                    "ALTER TABLE Cita ADD COLUMN IF NOT EXISTS EnlaceVirtual TEXT"
                )
                cursor.execute(
                    "ALTER TABLE Cita ADD COLUMN IF NOT EXISTS NotasClinicas TEXT"
                )
                cursor.execute(
                    "ALTER TABLE Cita ADD COLUMN IF NOT EXISTS ActualizadoEstadoEn TIMESTAMPTZ"
                )
                cursor.execute(
                    "ALTER TABLE Usuario ADD COLUMN IF NOT EXISTS CompartirDiarioDoctor BOOLEAN NOT NULL DEFAULT FALSE"
                )
                cursor.execute(
                    """
                    CREATE TABLE IF NOT EXISTS DoctorDisponibilidad (
                        IdDisponibilidad SERIAL PRIMARY KEY,
                        DNIDoctor VARCHAR(20) NOT NULL REFERENCES Doctor(DNIDoctor) ON DELETE CASCADE,
                        DiaSemana SMALLINT NOT NULL CHECK (DiaSemana BETWEEN 0 AND 6),
                        Modalidad VARCHAR(20) NOT NULL CHECK (Modalidad IN ('Presencial', 'Virtual')),
                        IdSede INTEGER REFERENCES Sede(IdSede) ON DELETE SET NULL,
                        HoraInicio TIME NOT NULL,
                        HoraFin TIME NOT NULL,
                        Activo BOOLEAN NOT NULL DEFAULT TRUE,
                        ActualizadoEn TIMESTAMPTZ NOT NULL DEFAULT NOW()
                    )
                    """
                )
                cursor.execute(
                    """
                    CREATE INDEX IF NOT EXISTS idx_doc_disp_doctor_dia
                    ON DoctorDisponibilidad (DNIDoctor, DiaSemana, Modalidad)
                    """
                )
                cursor.execute(
                    """
                    CREATE TABLE IF NOT EXISTS DoctorBloqueo (
                        IdBloqueo SERIAL PRIMARY KEY,
                        DNIDoctor VARCHAR(20) NOT NULL REFERENCES Doctor(DNIDoctor) ON DELETE CASCADE,
                        FechaInicio DATE NOT NULL,
                        FechaFin DATE NOT NULL,
                        Tipo VARCHAR(30) NOT NULL DEFAULT 'Descanso',
                        Motivo TEXT,
                        CreadoEn TIMESTAMPTZ NOT NULL DEFAULT NOW()
                    )
                    """
                )
                cursor.execute(
                    """
                    CREATE INDEX IF NOT EXISTS idx_doc_bloq_doctor_fechas
                    ON DoctorBloqueo (DNIDoctor, FechaInicio, FechaFin)
                    """
                )
                conn.commit()
                self._schema_ready = True
            except Exception:
                try:
                    conn.rollback()
                except Exception:
                    pass
                raise
            finally:
                if own_conn:
                    cursor.close()
                    conn.close()

    def obtener_perfil_doctor_por_usuario(self, id_usuario: int) -> Optional[Dict[str, Any]]:
        """RF-73: Resuelve el registro de Doctor asociado al Usuario autenticado."""
        with self._get_connection() as conn:
            with conn.cursor() as cursor:
                self.asegurar_esquema(conn, cursor)
                cursor.execute(
                    """
                    SELECT
                        d.DNIDoctor,
                        d.Nombre,
                        d.Apellidos,
                        COALESCE(d.Correo, u.Correo, '') AS Correo,
                        COALESCE(d.CentroAfiliado, '') AS CentroAfiliado,
                        (
                            SELECT STRING_AGG(e.Nombre, ', ')
                            FROM DoctorEspecialidad de
                            JOIN EspecialidadMedica e ON e.IdEspecialidad = de.IdEspecialidad
                            WHERE de.DNIDoctor = d.DNIDoctor
                        ) AS Especialidad
                    FROM Usuario u
                    LEFT JOIN Doctor d
                        ON d.IdUsuario = u.IdUsuario
                        OR (d.IdUsuario IS NULL AND d.Correo IS NOT NULL AND LOWER(d.Correo) = LOWER(u.Correo))
                    WHERE u.IdUsuario = %s
                    LIMIT 1
                    """,
                    (id_usuario,),
                )
                fila = cursor.fetchone()
                if not fila or not fila[0]:
                    return None
                return {
                    "dniDoctor": fila[0],
                    "nombre": (fila[1] or "").strip(),
                    "apellidos": (fila[2] or "").strip(),
                    "correo": (fila[3] or "").strip(),
                    "centroAfiliado": (fila[4] or "").strip(),
                    "especialidad": fila[5] or "Especialista",
                }

    def obtener_agenda(
        self,
        dni_doctor: str,
        vista: str = "diaria",
        fecha_base: Optional[datetime.date] = None,
        estado_filtro: Optional[str] = None,
    ) -> Dict[str, Any]:
        """RF-74: Agenda diaria o semanal ordenada cronológicamente."""
        ahora = ahora_peru()
        base = fecha_base or ahora.date()
        vista_norm = "semanal" if (vista or "").strip().lower() == "semanal" else "diaria"
        fecha_inicio, fecha_fin = calcular_rango_agenda(vista_norm, base)

        with self._get_connection() as conn:
            with conn.cursor() as cursor:
                self.asegurar_esquema(conn, cursor)
                cursor.execute(
                    """
                    SELECT
                        c.IdCita,
                        c.FechaHoraCita,
                        COALESCE(c.TipoCita, 'Presencial') AS Modalidad,
                        COALESCE(c.Estado, 'Programada') AS Estado,
                        c.CodigoReserva,
                        c.EnlaceVirtual,
                        c.NotasClinicas,
                        c.IdSede,
                        COALESCE(s.NombreSede, '') AS NombreSede,
                        COALESCE(s.Direccion, '') AS DireccionSede,
                        p.DNIPaciente,
                        COALESCE(p.Nombre, u.Nombre, '') AS NombrePaciente,
                        COALESCE(p.Apellidos, u.Apellidos, '') AS ApellidosPaciente,
                        COALESCE(p.Telefono, '') AS TelefonoPaciente,
                        COALESCE(u.Etapa, 'No definida') AS EtapaPaciente,
                        COALESCE(u.CompartirDiarioDoctor, FALSE) AS ConsentimientoDiario
                    FROM Cita c
                    JOIN Paciente p ON p.DNIPaciente = c.DNIPaciente
                    JOIN Usuario u ON u.IdUsuario = p.IdUsuario
                    LEFT JOIN Sede s ON s.IdSede = c.IdSede
                    WHERE c.DNIDoctor = %s
                      AND c.FechaHoraCita::date BETWEEN %s AND %s
                    ORDER BY c.FechaHoraCita ASC, c.IdCita ASC
                    """,
                    (dni_doctor, fecha_inicio, fecha_fin),
                )
                filas = cursor.fetchall()

        citas: List[Dict[str, Any]] = []
        resumen = {
            "total": 0,
            "confirmadas": 0,
            "realizadas": 0,
            "canceladas": 0,
            "noAsistio": 0,
        }

        filtro_norm = (estado_filtro or "").strip().lower()

        for f in filas:
            id_cita = f[0]
            fecha_dt = f[1]
            modalidad = "Virtual" if (f[2] or "").strip().lower() == "virtual" else "Presencial"
            estado_raw = (f[3] or "Programada").strip()

            if estado_raw == "Programada":
                estado_norm = "Confirmada"
            else:
                estado_norm = estado_raw

            # Actualizar contadores globales del rango
            resumen["total"] += 1
            if estado_norm == "Confirmada":
                resumen["confirmadas"] += 1
            elif estado_norm == "Realizada":
                resumen["realizadas"] += 1
            elif estado_norm == "Cancelada":
                resumen["canceladas"] += 1
            elif estado_norm == "No asistió":
                resumen["noAsistio"] += 1

            if filtro_norm and filtro_norm != "todas":
                if estado_norm.lower() != filtro_norm:
                    continue

            codigo = (f[4] or "").strip() or (
                generar_codigo_reserva(id_cita, fecha_dt) if fecha_dt else f"NP-{id_cita:04d}"
            )
            enlace = (f[5] or "").strip()
            if modalidad == "Virtual" and not enlace:
                enlace = generar_enlace_videollamada(codigo)

            nombre_paciente = f"{(f[11] or '').strip()} {(f[12] or '').strip()}".strip() or "Paciente"
            cita_activa = estado_norm == "Confirmada"
            consentimiento = bool(f[15])

            citas.append({
                "idCita": id_cita,
                "codigoReserva": codigo,
                "fechaHora": fecha_dt.isoformat() if fecha_dt else "",
                "fecha": fecha_dt.date().isoformat() if fecha_dt else "",
                "hora": fecha_dt.strftime("%H:%M") if fecha_dt else "",
                "modalidad": modalidad,
                "estado": estado_norm,
                "idSede": f[7],
                "sede": f[8] or "",
                "direccionSede": f[9] or "",
                "enlaceVirtual": enlace if modalidad == "Virtual" else "",
                "notasClinicas": (f[6] or "").strip(),
                "dniPaciente": f[10],
                "pacienteNombre": nombre_paciente,
                "pacienteTelefono": f[13] or "",
                "pacienteEtapa": f[14] or "No definida",
                "consentimientoDiario": consentimiento,
                "puedeVerDiario": cita_activa and consentimiento,
                "puedeEditarEnlace": modalidad == "Virtual" and estado_norm == "Confirmada",
                "puedeRegistrarSeguimiento": estado_norm != "Cancelada",
                "yaPaso": bool(fecha_dt and cita_ya_finalizo(fecha_dt, ahora)),
            })

        return {
            "vista": vista_norm,
            "fechaBase": base.isoformat(),
            "fechaInicio": fecha_inicio.isoformat(),
            "fechaFin": fecha_fin.isoformat(),
            "resumen": resumen,
            "citas": citas,
        }

    def obtener_disponibilidad_y_bloqueos(self, dni_doctor: str) -> Dict[str, Any]:
        """RF-75: Obtiene horarios configurados, bloqueos y catálogo de sedes."""
        with self._get_connection() as conn:
            with conn.cursor() as cursor:
                self.asegurar_esquema(conn, cursor)
                cursor.execute(
                    """
                    SELECT
                        dd.IdDisponibilidad,
                        dd.DiaSemana,
                        dd.Modalidad,
                        dd.IdSede,
                        COALESCE(s.NombreSede, '') AS NombreSede,
                        dd.HoraInicio,
                        dd.HoraFin,
                        dd.Activo
                    FROM DoctorDisponibilidad dd
                    LEFT JOIN Sede s ON s.IdSede = dd.IdSede
                    WHERE dd.DNIDoctor = %s
                    ORDER BY dd.DiaSemana ASC, dd.HoraInicio ASC
                    """,
                    (dni_doctor,),
                )
                horarios = []
                for r in cursor.fetchall():
                    horarios.append({
                        "idDisponibilidad": r[0],
                        "diaSemana": int(r[1]),
                        "diaNombre": DIAS_SEMANA_ES[int(r[1])],
                        "modalidad": r[2],
                        "idSede": r[3],
                        "sede": r[4] or "",
                        "horaInicio": r[5].strftime("%H:%M") if r[5] else "",
                        "horaFin": r[6].strftime("%H:%M") if r[6] else "",
                        "activo": bool(r[7]),
                    })

                cursor.execute(
                    """
                    SELECT IdBloqueo, FechaInicio, FechaFin, Tipo, COALESCE(Motivo, '')
                    FROM DoctorBloqueo
                    WHERE DNIDoctor = %s
                    ORDER BY FechaInicio ASC, IdBloqueo ASC
                    """,
                    (dni_doctor,),
                )
                bloqueos = [
                    {
                        "idBloqueo": r[0],
                        "fechaInicio": r[1].isoformat() if r[1] else "",
                        "fechaFin": r[2].isoformat() if r[2] else "",
                        "tipo": r[3] or "Descanso",
                        "motivo": r[4] or "",
                    }
                    for r in cursor.fetchall()
                ]

                cursor.execute(
                    "SELECT IdSede, NombreSede, COALESCE(Direccion, '') FROM Sede ORDER BY NombreSede ASC"
                )
                sedes = [
                    {"id": r[0], "nombre": r[1], "direccion": r[2]}
                    for r in cursor.fetchall()
                ]

        return {
            "horarios": horarios,
            "bloqueos": bloqueos,
            "sedes": sedes,
        }

    def guardar_disponibilidad(
        self,
        dni_doctor: str,
        horarios: List[Dict[str, Any]],
    ) -> List[Dict[str, Any]]:
        """RF-75: Reemplaza la configuración semanal de horarios de atención del doctor."""
        with self._get_connection() as conn:
            with conn.cursor() as cursor:
                self.asegurar_esquema(conn, cursor)
                cursor.execute(
                    "DELETE FROM DoctorDisponibilidad WHERE DNIDoctor = %s",
                    (dni_doctor,),
                )
                for h in horarios:
                    cursor.execute(
                        """
                        INSERT INTO DoctorDisponibilidad
                            (DNIDoctor, DiaSemana, Modalidad, IdSede, HoraInicio, HoraFin, Activo, ActualizadoEn)
                        VALUES (%s, %s, %s, %s, %s, %s, %s, NOW())
                        """,
                        (
                            dni_doctor,
                            h["diaSemana"],
                            h["modalidad"],
                            h["idSede"],
                            h["horaInicio"],
                            h["horaFin"],
                            h["activo"],
                        ),
                    )
            conn.commit()
        return self.obtener_disponibilidad_y_bloqueos(dni_doctor)["horarios"]

    def crear_bloqueo(
        self,
        dni_doctor: str,
        bloqueo: Dict[str, Any],
    ) -> Dict[str, Any]:
        """RF-75: Registra un bloqueo de descanso o vacaciones."""
        with self._get_connection() as conn:
            with conn.cursor() as cursor:
                self.asegurar_esquema(conn, cursor)
                cursor.execute(
                    """
                    INSERT INTO DoctorBloqueo (DNIDoctor, FechaInicio, FechaFin, Tipo, Motivo)
                    VALUES (%s, %s, %s, %s, %s)
                    RETURNING IdBloqueo
                    """,
                    (
                        dni_doctor,
                        bloqueo["fechaInicio"],
                        bloqueo["fechaFin"],
                        bloqueo["tipo"],
                        bloqueo["motivo"],
                    ),
                )
                id_bloqueo = cursor.fetchone()[0]
            conn.commit()

        return {
            "idBloqueo": id_bloqueo,
            "fechaInicio": bloqueo["fechaInicio"].isoformat(),
            "fechaFin": bloqueo["fechaFin"].isoformat(),
            "tipo": bloqueo["tipo"],
            "motivo": bloqueo["motivo"],
        }

    def eliminar_bloqueo(self, dni_doctor: str, id_bloqueo: int) -> bool:
        with self._get_connection() as conn:
            with conn.cursor() as cursor:
                self.asegurar_esquema(conn, cursor)
                cursor.execute(
                    "DELETE FROM DoctorBloqueo WHERE IdBloqueo = %s AND DNIDoctor = %s RETURNING IdBloqueo",
                    (id_bloqueo, dni_doctor),
                )
                eliminado = cursor.fetchone() is not None
            conn.commit()
        return eliminado

    def obtener_reglas_fecha_para_reserva(
        self,
        dni_doctor: str,
        fecha: datetime.date,
        modalidad: str,
        id_sede: Optional[int] = None,
    ) -> Dict[str, Any]:
        """
        RF-75: Consulta si la fecha está bloqueada y qué ventanas horarias configuró el doctor.
        Si el doctor no ha configurado ninguna regla activa en DoctorDisponibilidad,
        devuelve `usaPersonalizado=False` para mantener compatibilidad con horarios globales.
        """
        with self._get_connection() as conn:
            with conn.cursor() as cursor:
                self.asegurar_esquema(conn, cursor)
                cursor.execute(
                    """
                    SELECT Tipo, COALESCE(Motivo, '')
                    FROM DoctorBloqueo
                    WHERE DNIDoctor = %s
                      AND %s BETWEEN FechaInicio AND FechaFin
                    ORDER BY IdBloqueo ASC
                    LIMIT 1
                    """,
                    (dni_doctor, fecha),
                )
                bloq = cursor.fetchone()
                if bloq:
                    return {
                        "bloqueado": True,
                        "motivoBloqueo": bloq[1] or bloq[0] or "Día bloqueado por el especialista",
                        "usaPersonalizado": True,
                        "ventanas": [],
                    }

                cursor.execute(
                    "SELECT COUNT(*) FROM DoctorDisponibilidad WHERE DNIDoctor = %s AND Activo = TRUE",
                    (dni_doctor,),
                )
                tiene_config = int(cursor.fetchone()[0] or 0) > 0
                if not tiene_config:
                    return {
                        "bloqueado": False,
                        "motivoBloqueo": None,
                        "usaPersonalizado": False,
                        "ventanas": [],
                    }

                dia_semana = fecha.weekday()
                if modalidad == "Presencial" and id_sede is not None:
                    cursor.execute(
                        """
                        SELECT HoraInicio, HoraFin, IdSede
                        FROM DoctorDisponibilidad
                        WHERE DNIDoctor = %s
                          AND DiaSemana = %s
                          AND Modalidad = 'Presencial'
                          AND Activo = TRUE
                          AND (IdSede = %s OR IdSede IS NULL)
                        ORDER BY HoraInicio ASC
                        """,
                        (dni_doctor, dia_semana, int(id_sede)),
                    )
                else:
                    cursor.execute(
                        """
                        SELECT HoraInicio, HoraFin, IdSede
                        FROM DoctorDisponibilidad
                        WHERE DNIDoctor = %s
                          AND DiaSemana = %s
                          AND Modalidad = %s
                          AND Activo = TRUE
                        ORDER BY HoraInicio ASC
                        """,
                        (dni_doctor, dia_semana, modalidad),
                    )
                ventanas = [
                    (r[0], r[1]) for r in cursor.fetchall() if r[0] and r[1]
                ]

        return {
            "bloqueado": False,
            "motivoBloqueo": None,
            "usaPersonalizado": True,
            "ventanas": ventanas,
        }

    def actualizar_seguimiento_cita(
        self,
        dni_doctor: str,
        id_cita: int,
        estado: str,
        notas_clinicas: str,
    ) -> Tuple[Optional[Dict[str, Any]], Optional[str], int]:
        """RF-76: Marca la cita como Realizada o No asistió y guarda notas clínicas breves."""
        with self._get_connection() as conn:
            with conn.cursor() as cursor:
                self.asegurar_esquema(conn, cursor)
                cursor.execute(
                    """
                    SELECT c.IdCita, COALESCE(c.Estado, 'Programada'), p.IdUsuario
                    FROM Cita c
                    JOIN Paciente p ON p.DNIPaciente = c.DNIPaciente
                    WHERE c.IdCita = %s AND c.DNIDoctor = %s
                    FOR UPDATE
                    """,
                    (id_cita, dni_doctor),
                )
                fila = cursor.fetchone()
                if not fila:
                    return None, "Cita no encontrada en tu agenda.", 404

                estado_actual = (fila[1] or "Programada").strip()
                id_usuario_paciente = fila[2]
                if estado_actual == "Cancelada":
                    return None, "No puedes registrar seguimiento en una cita cancelada.", 400

                cursor.execute(
                    """
                    UPDATE Cita
                    SET Estado = %s,
                        NotasClinicas = %s,
                        ActualizadoEstadoEn = NOW()
                    WHERE IdCita = %s AND DNIDoctor = %s
                    """,
                    (estado, notas_clinicas, id_cita, dni_doctor),
                )
            conn.commit()

        return (
            {
                "idCita": id_cita,
                "estado": estado,
                "notasClinicas": notas_clinicas,
                "idUsuarioPaciente": id_usuario_paciente,
            },
            None,
            200,
        )

    def actualizar_enlace_virtual(
        self,
        dni_doctor: str,
        id_cita: int,
        enlace_virtual: str,
    ) -> Tuple[Optional[Dict[str, Any]], Optional[str], int]:
        """RF-79: Agrega o actualiza enlace de videollamada en citas virtuales confirmadas."""
        with self._get_connection() as conn:
            with conn.cursor() as cursor:
                self.asegurar_esquema(conn, cursor)
                cursor.execute(
                    """
                    SELECT c.IdCita, COALESCE(c.TipoCita, 'Presencial'), COALESCE(c.Estado, 'Programada'), p.IdUsuario
                    FROM Cita c
                    JOIN Paciente p ON p.DNIPaciente = c.DNIPaciente
                    WHERE c.IdCita = %s AND c.DNIDoctor = %s
                    FOR UPDATE
                    """,
                    (id_cita, dni_doctor),
                )
                fila = cursor.fetchone()
                if not fila:
                    return None, "Cita no encontrada en tu agenda.", 404

                modalidad = (fila[1] or "Presencial").strip()
                estado_actual = (fila[2] or "Programada").strip()
                id_usuario_paciente = fila[3]

                if modalidad.lower() != "virtual":
                    return None, "Solo las citas en modalidad Virtual admiten enlace de videollamada.", 400

                if estado_actual not in ("Programada", "Confirmada"):
                    return None, "Solo puedes actualizar el enlace en citas virtuales confirmadas.", 400

                cursor.execute(
                    "UPDATE Cita SET EnlaceVirtual = %s WHERE IdCita = %s AND DNIDoctor = %s",
                    (enlace_virtual, id_cita, dni_doctor),
                )
            conn.commit()

        return (
            {
                "idCita": id_cita,
                "enlaceVirtual": enlace_virtual,
                "idUsuarioPaciente": id_usuario_paciente,
            },
            None,
            200,
        )

    def obtener_pacientes_doctor(self, dni_doctor: str) -> List[Dict[str, Any]]:
        """Lista pacientes vinculadas a citas del doctor indicando estado de cita activa y consentimiento."""
        with self._get_connection() as conn:
            with conn.cursor() as cursor:
                self.asegurar_esquema(conn, cursor)
                cursor.execute(
                    """
                    SELECT
                        p.DNIPaciente,
                        COALESCE(p.Nombre, u.Nombre, '') AS Nombre,
                        COALESCE(p.Apellidos, u.Apellidos, '') AS Apellidos,
                        COALESCE(u.Etapa, 'No definida') AS Etapa,
                        COALESCE(p.Telefono, '') AS Telefono,
                        COALESCE(u.CompartirDiarioDoctor, FALSE) AS Consentimiento,
                        COUNT(c.IdCita) AS TotalCitas,
                        SUM(CASE WHEN COALESCE(c.Estado, 'Programada') IN ('Programada', 'Confirmada') THEN 1 ELSE 0 END) AS CitasActivas,
                        MAX(c.FechaHoraCita) AS UltimaCita
                    FROM Cita c
                    JOIN Paciente p ON p.DNIPaciente = c.DNIPaciente
                    JOIN Usuario u ON u.IdUsuario = p.IdUsuario
                    WHERE c.DNIDoctor = %s
                    GROUP BY p.DNIPaciente, p.Nombre, u.Nombre, p.Apellidos, u.Apellidos, u.Etapa, p.Telefono, u.CompartirDiarioDoctor
                    ORDER BY CitasActivas DESC, UltimaCita DESC
                    """,
                    (dni_doctor,),
                )
                filas = cursor.fetchall()

        pacientes = []
        for f in filas:
            citas_activas = int(f[7] or 0)
            consentimiento = bool(f[5])
            pacientes.append({
                "dniPaciente": f[0],
                "nombre": f"{(f[1] or '').strip()} {(f[2] or '').strip()}".strip() or "Paciente",
                "etapa": f[3] or "No definida",
                "telefono": f[4] or "",
                "consentimientoDiario": consentimiento,
                "tieneCitaActiva": citas_activas > 0,
                "puedeVerDiario": citas_activas > 0 and consentimiento,
                "totalCitas": int(f[6] or 0),
                "citasActivas": citas_activas,
                "ultimaCita": f[8].isoformat() if f[8] else "",
            })
        return pacientes

    def obtener_historial_diario_paciente(
        self,
        dni_doctor: str,
        dni_paciente: str,
        dias: int = 30,
    ) -> Tuple[Optional[Dict[str, Any]], Optional[str], int]:
        """
        RF-77: Devuelve el historial resumido de síntomas del Diario de una paciente
        SOLO SI tiene al menos una cita activa con el doctor Y dio consentimiento de privacidad.
        """
        dias_seguro = max(7, min(90, int(dias or 30)))
        hoy = fecha_hoy_peru()
        fecha_desde = hoy - datetime.timedelta(days=dias_seguro - 1)

        with self._get_connection() as conn:
            with conn.cursor() as cursor:
                self.asegurar_esquema(conn, cursor)
                cursor.execute(
                    """
                    SELECT
                        p.DNIPaciente,
                        COALESCE(p.Nombre, u.Nombre, '') AS Nombre,
                        COALESCE(p.Apellidos, u.Apellidos, '') AS Apellidos,
                        COALESCE(u.Etapa, 'No definida') AS Etapa,
                        COALESCE(u.CompartirDiarioDoctor, FALSE) AS Consentimiento
                    FROM Paciente p
                    JOIN Usuario u ON u.IdUsuario = p.IdUsuario
                    WHERE p.DNIPaciente = %s
                    LIMIT 1
                    """,
                    (dni_paciente,),
                )
                pac = cursor.fetchone()
                if not pac:
                    return None, "Paciente no encontrada.", 404

                # Validación 1: Cita activa con este doctor
                cursor.execute(
                    """
                    SELECT COUNT(*)
                    FROM Cita
                    WHERE DNIDoctor = %s
                      AND DNIPaciente = %s
                      AND COALESCE(Estado, 'Programada') IN ('Programada', 'Confirmada')
                    """,
                    (dni_doctor, dni_paciente),
                )
                citas_activas = int(cursor.fetchone()[0] or 0)
                if citas_activas <= 0:
                    return (
                        None,
                        "Acceso restringido: solo puedes ver el Diario de pacientes con una cita activa contigo.",
                        403,
                    )

                # Validación 2: Consentimiento de privacidad otorgado por la paciente
                if not bool(pac[4]):
                    return (
                        None,
                        "Acceso restringido: la paciente no ha otorgado consentimiento de privacidad para compartir su Diario.",
                        403,
                    )

                # Resumen de entradas del periodo
                cursor.execute(
                    """
                    SELECT IdDiario, FechaRegistro, NivelEnergia, HorasSueno, EstadoAnimo, Notas
                    FROM DiarioSintoma
                    WHERE DNIPaciente = %s
                      AND FechaRegistro::date >= %s
                    ORDER BY FechaRegistro DESC
                    LIMIT 40
                    """,
                    (dni_paciente, fecha_desde),
                )
                diarios = cursor.fetchall()

                fechas_unicas = sorted(
                    {d[1].date() for d in diarios if isinstance(d[1], datetime.datetime)}
                    | {d[1] for d in diarios if isinstance(d[1], datetime.date) and not isinstance(d[1], datetime.datetime)},
                    reverse=True,
                )
                racha, _ = calcular_racha_diario(fechas_unicas, hoy=hoy)

                suenos = [float(d[3]) for d in diarios if d[3] is not None]
                energias = [float(d[2]) for d in diarios if d[2] is not None]

                cursor.execute(
                    """
                    SELECT c.NombreSintoma, COUNT(*) AS Frecuencia, AVG(COALESCE(dd.Intensidad, 3)) AS IntensidadProm
                    FROM DetalleDiarioSintoma dd
                    JOIN CatlogoSintoma c ON c.IdCatSintoma = dd.IdCatSintoma
                    JOIN DiarioSintoma d ON d.IdDiario = dd.IdDiario
                    WHERE d.DNIPaciente = %s
                      AND d.FechaRegistro::date >= %s
                    GROUP BY c.NombreSintoma
                    ORDER BY Frecuencia DESC, IntensidadProm DESC
                    LIMIT 8
                    """,
                    (dni_paciente, fecha_desde),
                )
                sintomas_frecuentes = [
                    {
                        "nombre": r[0],
                        "frecuencia": int(r[1]),
                        "intensidadPromedio": round(float(r[2] or 0), 1),
                    }
                    for r in cursor.fetchall()
                ]

                ids_recientes = [d[0] for d in diarios[:10]]
                sintomas_por_diario: Dict[int, List[Dict[str, Any]]] = {}
                if ids_recientes:
                    cursor.execute(
                        """
                        SELECT dd.IdDiario, c.NombreSintoma, COALESCE(dd.Intensidad, 3)
                        FROM DetalleDiarioSintoma dd
                        JOIN CatlogoSintoma c ON c.IdCatSintoma = dd.IdCatSintoma
                        WHERE dd.IdDiario = ANY(%s)
                        ORDER BY dd.IdDiario DESC, dd.Intensidad DESC
                        """,
                        (ids_recientes,),
                    )
                    for r in cursor.fetchall():
                        sintomas_por_diario.setdefault(r[0], []).append({
                            "nombre": r[1],
                            "intensidad": int(r[2] or 3),
                        })

                entradas_recientes = []
                for d in diarios[:10]:
                    fecha_val = d[1]
                    entradas_recientes.append({
                        "idDiario": d[0],
                        "fecha": fecha_val.isoformat() if fecha_val else "",
                        "nivelEnergia": int(d[2]) if d[2] is not None else None,
                        "horasSueno": round(float(d[3]), 1) if d[3] is not None else None,
                        "estadoAnimo": (d[4] or "").strip(),
                        "sintomas": sintomas_por_diario.get(d[0], []),
                    })

        nombre_pac = f"{(pac[1] or '').strip()} {(pac[2] or '').strip()}".strip() or "Paciente"
        return (
            {
                "paciente": {
                    "dniPaciente": pac[0],
                    "nombre": nombre_pac,
                    "etapa": pac[3] or "No definida",
                },
                "periodoDias": dias_seguro,
                "resumen": {
                    "totalRegistros": len(diarios),
                    "racha": racha,
                    "promedioSueno": round(sum(suenos) / len(suenos), 1) if suenos else None,
                    "promedioEnergia": round(sum(energias) / len(energias), 1) if energias else None,
                },
                "sintomasFrecuentes": sintomas_frecuentes,
                "entradasRecientes": entradas_recientes,
            },
            None,
            200,
        )

    def obtener_consentimiento_diario_usuario(self, id_usuario: int) -> bool:
        with self._get_connection() as conn:
            with conn.cursor() as cursor:
                self.asegurar_esquema(conn, cursor)
                cursor.execute(
                    "SELECT COALESCE(CompartirDiarioDoctor, FALSE) FROM Usuario WHERE IdUsuario = %s",
                    (id_usuario,),
                )
                fila = cursor.fetchone()
                return bool(fila[0]) if fila else False

    def actualizar_consentimiento_diario_usuario(self, id_usuario: int, consentimiento: bool) -> bool:
        with self._get_connection() as conn:
            with conn.cursor() as cursor:
                self.asegurar_esquema(conn, cursor)
                cursor.execute(
                    "UPDATE Usuario SET CompartirDiarioDoctor = %s WHERE IdUsuario = %s",
                    (bool(consentimiento), id_usuario),
                )
            conn.commit()
        return bool(consentimiento)
