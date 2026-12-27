import datetime
import re
from typing import Any, Dict, List, Optional, Set, Tuple

TZ_PERU = datetime.timezone(datetime.timedelta(hours=-5))

# RF-45 y RF-46: Reglas de horario laboral y bloques de 30 minutos
DURACION_BLOQUE_MINUTOS = 30
HORA_INICIO_PRESENCIAL = 8    # 08:00 a. m.
HORA_FIN_PRESENCIAL = 20      # 08:00 p. m. (último inicio 19:30)
HORA_INICIO_VIRTUAL = 7       # 07:00 a. m. (extendido configurable)
HORA_FIN_VIRTUAL = 22         # 10:00 p. m. (último inicio 21:30)
ANTICIPACION_REPROGRAMAR_HORAS = 2
VENTANA_UNIRSE_VIDEOLLAMADA_MIN = 15


def ahora_peru() -> datetime.datetime:
    """Hora actual de Perú (UTC-5) sin tzinfo para comparar con TIMESTAMP WITHOUT TIME ZONE."""
    return datetime.datetime.now(TZ_PERU).replace(tzinfo=None)


def normalizar_fecha_hora_peru(fecha_hora_str: Optional[str]) -> Tuple[Optional[datetime.datetime], Optional[str]]:
    if not fecha_hora_str or not isinstance(fecha_hora_str, str):
        return None, "Formato de fecha y hora inválido"
    try:
        dt_val = datetime.datetime.fromisoformat(fecha_hora_str.strip().replace("Z", "+00:00"))
    except ValueError:
        return None, "Formato de fecha y hora inválido"

    if dt_val.tzinfo is not None:
        dt_local = dt_val.astimezone(TZ_PERU).replace(tzinfo=None)
    else:
        dt_local = dt_val

    return dt_local.replace(microsecond=0), None


def obtener_rango_horario(
    modalidad: str,
    hora_inicio_virtual: int = HORA_INICIO_VIRTUAL,
    hora_fin_virtual: int = HORA_FIN_VIRTUAL,
) -> Tuple[int, int]:
    if modalidad == "Virtual":
        return int(hora_inicio_virtual), int(hora_fin_virtual)
    return HORA_INICIO_PRESENCIAL, HORA_FIN_PRESENCIAL


def validar_horario_cita(
    fecha_hora_local: datetime.datetime,
    modalidad: str,
    ahora: Optional[datetime.datetime] = None,
    hora_inicio_virtual: int = HORA_INICIO_VIRTUAL,
    hora_fin_virtual: int = HORA_FIN_VIRTUAL,
) -> Tuple[bool, Optional[str]]:
    """
    Valida RF-44 (no pasado en UTC-5), RF-45 (horario laboral real según modalidad)
    y RF-46 (bloques exactos de 30 minutos).
    """
    ref_ahora = ahora or ahora_peru()
    if fecha_hora_local <= ref_ahora:
        return False, "No puedes agendar una cita en una fecha u hora pasada (hora de Perú, UTC-5)."

    # RF-46: Solo intervalos exactos de 30 minutos (ej. 09:00, 09:30)
    if fecha_hora_local.second != 0 or (fecha_hora_local.minute % DURACION_BLOQUE_MINUTOS) != 0:
        return (
            False,
            f"Selecciona un bloque horario válido cada {DURACION_BLOQUE_MINUTOS} minutos (ej. 09:00, 09:30, 10:00).",
        )

    # RF-45: Horario laboral real
    h_ini, h_fin = obtener_rango_horario(modalidad, hora_inicio_virtual, hora_fin_virtual)
    minutos_dia = fecha_hora_local.hour * 60 + fecha_hora_local.minute
    min_inicio = h_ini * 60
    min_ultimo_bloque = h_fin * 60 - DURACION_BLOQUE_MINUTOS

    if minutos_dia < min_inicio or minutos_dia > min_ultimo_bloque:
        return (
            False,
            f"Horario fuera de atención para modalidad {modalidad}. "
            f"Disponible de {h_ini:02d}:00 a {h_fin:02d}:00 (último turno {h_fin - 1:02d}:30).",
        )

    return True, None


def hora_en_ventanas_doctor(
    hora_local: datetime.time,
    ventanas: List[Tuple[datetime.time, datetime.time]],
) -> bool:
    """RF-75: Verifica si un bloque de 30 min cabe dentro de alguna ventana horaria del doctor."""
    min_slot = hora_local.hour * 60 + hora_local.minute
    for h_ini, h_fin in ventanas:
        min_ini = h_ini.hour * 60 + h_ini.minute
        min_fin = h_fin.hour * 60 + h_fin.minute
        if min_slot >= min_ini and (min_slot + DURACION_BLOQUE_MINUTOS) <= min_fin:
            return True
    return False


def generar_bloques_dia(
    fecha: datetime.date,
    modalidad: str,
    ocupados_doctor: Optional[Set[str]] = None,
    ocupados_paciente: Optional[Set[str]] = None,
    ahora: Optional[datetime.datetime] = None,
    hora_inicio_virtual: int = HORA_INICIO_VIRTUAL,
    hora_fin_virtual: int = HORA_FIN_VIRTUAL,
    bloqueado_doctor: bool = False,
    usa_disponibilidad_doctor: bool = False,
    ventanas_doctor: Optional[List[Tuple[datetime.time, datetime.time]]] = None,
) -> List[Dict[str, Any]]:
    """
    RF-45 + RF-46 + RF-75: Genera todos los bloques de 30 minutos de una fecha y marca
    disponibilidad real excluyendo horarios pasados, bloqueos/horarios del doctor,
    ocupados del doctor y ocupados de la paciente.
    """
    if bloqueado_doctor:
        return []

    ref_ahora = ahora or ahora_peru()
    doc_occ = ocupados_doctor or set()
    pac_occ = ocupados_paciente or set()
    h_ini, h_fin = obtener_rango_horario(modalidad, hora_inicio_virtual, hora_fin_virtual)

    bloques: List[Dict[str, Any]] = []
    if usa_disponibilidad_doctor:
        ventanas = ventanas_doctor or []
        if not ventanas:
            return []
        horas_vistas: Set[str] = set()
        for v_ini, v_fin in sorted(ventanas, key=lambda x: (x[0], x[1])):
            actual = datetime.datetime(fecha.year, fecha.month, fecha.day, v_ini.hour, v_ini.minute, 0)
            limite = datetime.datetime(fecha.year, fecha.month, fecha.day, v_fin.hour, v_fin.minute, 0)
            while actual + datetime.timedelta(minutes=DURACION_BLOQUE_MINUTOS) <= limite:
                hora_str = actual.strftime("%H:%M")
                if hora_str not in horas_vistas:
                    horas_vistas.add(hora_str)
                    iso_str = actual.isoformat(timespec="seconds")
                    motivo = None
                    if actual <= ref_ahora:
                        motivo = "pasado"
                    elif hora_str in doc_occ:
                        motivo = "ocupado_doctor"
                    elif hora_str in pac_occ:
                        motivo = "ocupado_paciente"
                    bloques.append({
                        "hora": hora_str,
                        "etiqueta": actual.strftime("%I:%M %p").lstrip("0").lower(),
                        "fechaHora": iso_str,
                        "disponible": motivo is None,
                        "motivo": motivo,
                    })
                actual += datetime.timedelta(minutes=DURACION_BLOQUE_MINUTOS)
        return bloques

    actual = datetime.datetime(fecha.year, fecha.month, fecha.day, h_ini, 0, 0)
    limite = datetime.datetime(fecha.year, fecha.month, fecha.day, h_fin, 0, 0)

    while actual < limite:
        hora_str = actual.strftime("%H:%M")
        iso_str = actual.isoformat(timespec="seconds")
        motivo = None
        if actual <= ref_ahora:
            motivo = "pasado"
        elif hora_str in doc_occ:
            motivo = "ocupado_doctor"
        elif hora_str in pac_occ:
            motivo = "ocupado_paciente"

        bloques.append({
            "hora": hora_str,
            "etiqueta": actual.strftime("%I:%M %p").lstrip("0").lower(),
            "fechaHora": iso_str,
            "disponible": motivo is None,
            "motivo": motivo,
        })
        actual += datetime.timedelta(minutes=DURACION_BLOQUE_MINUTOS)

    return bloques


def puede_reprogramar_cita(
    fecha_hora_actual: datetime.datetime,
    estado: str,
    ahora: Optional[datetime.datetime] = None,
) -> Tuple[bool, Optional[str]]:
    """RF-50: Solo citas confirmadas/programadas con al menos 2 horas de anticipación."""
    estado_norm = (estado or "").strip().lower()
    if estado_norm not in ("programada", "confirmada"):
        return False, "Solo puedes reprogramar citas confirmadas."

    ref_ahora = ahora or ahora_peru()
    diferencia = fecha_hora_actual - ref_ahora
    if diferencia < datetime.timedelta(hours=ANTICIPACION_REPROGRAMAR_HORAS):
        return (
            False,
            f"Las citas solo pueden reprogramarse con al menos {ANTICIPACION_REPROGRAMAR_HORAS} horas de anticipación.",
        )
    return True, None


def cita_ya_finalizo(
    fecha_hora_cita: datetime.datetime,
    ahora: Optional[datetime.datetime] = None,
) -> bool:
    """RF-52: Determina si una cita ya concluyó (hora inicio + 30 min <= ahora)."""
    ref_ahora = ahora or ahora_peru()
    return (fecha_hora_cita + datetime.timedelta(minutes=DURACION_BLOQUE_MINUTOS)) <= ref_ahora


def puede_unirse_videollamada(
    fecha_hora_cita: Optional[datetime.datetime],
    modalidad: str,
    estado: str,
    ahora: Optional[datetime.datetime] = None,
) -> bool:
    """RF-53: Habilita el enlace directo de videollamada cuando faltan <= 15 minutos."""
    if not fecha_hora_cita or modalidad != "Virtual":
        return False
    if (estado or "").strip().lower() not in ("programada", "confirmada"):
        return False
    ref_ahora = ahora or ahora_peru()
    inicio_ventana = fecha_hora_cita - datetime.timedelta(minutes=VENTANA_UNIRSE_VIDEOLLAMADA_MIN)
    fin_ventana = fecha_hora_cita + datetime.timedelta(minutes=DURACION_BLOQUE_MINUTOS + 15)
    return inicio_ventana <= ref_ahora <= fin_ventana


def generar_codigo_reserva(id_cita: int, fecha_hora: datetime.datetime) -> str:
    return f"NP-{fecha_hora.strftime('%Y%m%d')}-{int(id_cita):04d}"


def generar_enlace_videollamada(codigo_reserva: str) -> str:
    slug = re.sub(r"[^A-Za-z0-9\-]", "", codigo_reserva or "NeuroPausa")
    return f"https://meet.jit.si/NeuroPausa-{slug}"


def _escapar_ics(texto: str) -> str:
    return (
        str(texto or "")
        .replace("\\", "\\\\")
        .replace("\n", "\\n")
        .replace(",", "\\,")
        .replace(";", "\\;")
    )


def generar_contenido_ics(
    id_cita: int,
    codigo_reserva: str,
    doctor: str,
    especialidad: str,
    modalidad: str,
    fecha_hora: datetime.datetime,
    sede: str = "",
    direccion_sede: str = "",
    enlace_virtual: str = "",
) -> str:
    """RF-55: Genera archivo .ics compatible con Google Calendar y Apple Calendar."""
    dt_inicio = fecha_hora.strftime("%Y%m%dT%H%M%S")
    dt_fin = (fecha_hora + datetime.timedelta(minutes=DURACION_BLOQUE_MINUTOS)).strftime("%Y%m%dT%H%M%S")
    dt_stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")

    resumen = f"Cita NeuroPausa - {doctor} ({especialidad})"
    if modalidad == "Virtual":
        ubicacion = enlace_virtual or "Consulta virtual NeuroPausa"
        descripcion = f"Código de reserva: {codigo_reserva}\nModalidad: Virtual\nEnlace de consulta: {ubicacion}"
    else:
        ubicacion = f"{sede} - {direccion_sede}".strip(" -") if sede else "Sede NeuroPausa"
        descripcion = f"Código de reserva: {codigo_reserva}\nModalidad: Presencial\nLugar: {ubicacion}"

    lineas = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//NeuroPausa//Agenda Medica//ES",
        "CALSCALE:GREGORIAN",
        "METHOD:PUBLISH",
        "BEGIN:VEVENT",
        f"UID:neuropausa-cita-{id_cita}@neuropausa.pe",
        f"DTSTAMP:{dt_stamp}",
        f"DTSTART;TZID=America/Lima:{dt_inicio}",
        f"DTEND;TZID=America/Lima:{dt_fin}",
        f"SUMMARY:{_escapar_ics(resumen)}",
        f"LOCATION:{_escapar_ics(ubicacion)}",
        f"DESCRIPTION:{_escapar_ics(descripcion)}",
        "STATUS:CONFIRMED",
        "BEGIN:VALARM",
        "TRIGGER:-PT15M",
        "ACTION:DISPLAY",
        "DESCRIPTION:Tu cita en NeuroPausa comienza en 15 minutos",
        "END:VALARM",
        "END:VEVENT",
        "END:VCALENDAR",
    ]
    return "\r\n".join(lineas) + "\r\n"
