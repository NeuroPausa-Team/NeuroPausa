import datetime
import html as html_lib
import secrets
import threading
import time
import traceback
from typing import Any, Callable, Dict, List, Optional, Tuple


NOMBRES_MASCULINOS = {
    "jorge", "ricardo", "carlos", "luis", "miguel", "diego",
    "andrés", "andres", "josé", "jose", "fernando", "daniel", "alejandro",
}

MESES_ES = (
    "enero", "febrero", "marzo", "abril", "mayo", "junio",
    "julio", "agosto", "septiembre", "octubre", "noviembre", "diciembre",
)


def formatear_nombre_doctor(nombre: str, apellidos: str) -> str:
    prefijo = "Dr." if (nombre or "").strip().lower() in NOMBRES_MASCULINOS else "Dra."
    return f"{prefijo} {(nombre or '').strip()} {(apellidos or '').strip()}".strip()


def formatear_fecha_hora_es(fecha_dt: Optional[datetime.datetime]) -> Tuple[str, str]:
    if not fecha_dt:
        return "Por confirmar", ""
    fecha_str = f"{fecha_dt.day:02d} de {MESES_ES[fecha_dt.month - 1]} de {fecha_dt.year}"
    hora_str = fecha_dt.strftime("%I:%M %p").lstrip("0")
    return fecha_str, hora_str


def generar_enlace_virtual(id_cita: int) -> str:
    token = secrets.token_hex(4)
    return f"https://meet.jit.si/NeuroPausa-Cita-{id_cita}-{token}"


class NotificacionesService:
    """
    Servicio de Notificaciones y Recordatorios por Correo (Brevo / fallback SMTP):
    - RF-59: Confirmación inmediata al agendar cita
    - RF-60: Recordatorio automático 24 horas antes
    - RF-61: Recordatorio automático 1 hora antes (con enlace si es virtual)
    - RF-62: Aviso por correo al reprogramar o cancelar cita
    - RF-63: Preferencias de notificaciones por usuaria (citas, diario, consejos)
    - RF-64: Registro idempotente en BD (recordatorio_24h_enviado, recordatorio_1h_enviado)
    """

    def __init__(
        self,
        connection_factory: Callable[[], Any],
        enviar_correo_fn: Callable[[str, str, str, str], Tuple[bool, Optional[str]]],
        executor: Any = None,
    ):
        self._get_connection = connection_factory
        self._enviar_correo_html = enviar_correo_fn
        self._executor = executor
        self._esquema_listo = False
        self._esquema_lock = threading.Lock()
        self._scheduler_iniciado = False
        self._scheduler_lock = threading.Lock()

    # ===========================================================
    # ESQUEMA IDEMPOTENTE EN BASE DE DATOS (RF-63, RF-64)
    # ===========================================================

    def asegurar_esquema(self, conn=None, cursor=None) -> None:
        if self._esquema_listo:
            return
        with self._esquema_lock:
            if self._esquema_listo:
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
                    "ALTER TABLE Cita ADD COLUMN IF NOT EXISTS EnlaceVirtual TEXT"
                )
                cursor.execute(
                    "ALTER TABLE Cita ADD COLUMN IF NOT EXISTS recordatorio_24h_enviado BOOLEAN NOT NULL DEFAULT FALSE"
                )
                cursor.execute(
                    "ALTER TABLE Cita ADD COLUMN IF NOT EXISTS recordatorio_1h_enviado BOOLEAN NOT NULL DEFAULT FALSE"
                )
                cursor.execute(
                    """
                    CREATE TABLE IF NOT EXISTS PreferenciasNotificacion (
                        IdUsuario INTEGER PRIMARY KEY REFERENCES Usuario(IdUsuario) ON DELETE CASCADE,
                        NotifCitas BOOLEAN NOT NULL DEFAULT TRUE,
                        NotifDiario BOOLEAN NOT NULL DEFAULT TRUE,
                        NotifConsejos BOOLEAN NOT NULL DEFAULT TRUE,
                        ActualizadoEn TIMESTAMPTZ NOT NULL DEFAULT NOW()
                    )
                    """
                )
                conn.commit()
                self._esquema_listo = True
            finally:
                if own_conn:
                    cursor.close()
                    conn.close()

    # ===========================================================
    # PREFERENCIAS DE NOTIFICACIÓN (RF-63)
    # ===========================================================

    def obtener_preferencias(self, user_id: int) -> Dict[str, bool]:
        with self._get_connection() as conn:
            with conn.cursor() as cursor:
                self.asegurar_esquema(conn, cursor)
                cursor.execute(
                    """
                    SELECT NotifCitas, NotifDiario, NotifConsejos
                    FROM PreferenciasNotificacion
                    WHERE IdUsuario = %s
                    """,
                    (user_id,),
                )
                fila = cursor.fetchone()

        if not fila:
            return {
                "notifCitas": True,
                "notifDiario": True,
                "notifConsejos": True,
            }
        return {
            "notifCitas": bool(fila[0]),
            "notifDiario": bool(fila[1]),
            "notifConsejos": bool(fila[2]),
        }

    def actualizar_preferencias(
        self,
        user_id: int,
        notif_citas: bool,
        notif_diario: bool,
        notif_consejos: bool,
    ) -> Dict[str, bool]:
        with self._get_connection() as conn:
            with conn.cursor() as cursor:
                self.asegurar_esquema(conn, cursor)
                cursor.execute(
                    """
                    INSERT INTO PreferenciasNotificacion
                        (IdUsuario, NotifCitas, NotifDiario, NotifConsejos, ActualizadoEn)
                    VALUES (%s, %s, %s, %s, NOW())
                    ON CONFLICT (IdUsuario) DO UPDATE SET
                        NotifCitas = EXCLUDED.NotifCitas,
                        NotifDiario = EXCLUDED.NotifDiario,
                        NotifConsejos = EXCLUDED.NotifConsejos,
                        ActualizadoEn = NOW()
                    """,
                    (user_id, bool(notif_citas), bool(notif_diario), bool(notif_consejos)),
                )
            conn.commit()

        return {
            "notifCitas": bool(notif_citas),
            "notifDiario": bool(notif_diario),
            "notifConsejos": bool(notif_consejos),
        }

    # ===========================================================
    # CONSULTA DE DETALLE COMPLETO DE UNA CITA
    # ===========================================================

    def obtener_detalle_cita(self, id_cita: int) -> Optional[Dict[str, Any]]:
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
                        COALESCE(c.EnlaceVirtual, '') AS EnlaceVirtual,
                        u.IdUsuario,
                        u.Correo,
                        u.Nombre AS NombrePaciente,
                        d.Nombre AS NombreDoctor,
                        d.Apellidos AS ApellidosDoctor,
                        (
                            SELECT STRING_AGG(e.Nombre, ', ')
                            FROM DoctorEspecialidad de
                            JOIN EspecialidadMedica e ON e.IdEspecialidad = de.IdEspecialidad
                            WHERE de.DNIDoctor = d.DNIDoctor
                        ) AS Especialidad,
                        COALESCE(s.NombreSede, '') AS NombreSede,
                        COALESCE(s.Direccion, '') AS DireccionSede,
                        COALESCE(pn.NotifCitas, TRUE) AS NotifCitas,
                        COALESCE(NULLIF(TRIM(d.Correo), ''), u_doc.Correo, '') AS CorreoDoctor
                    FROM Cita c
                    JOIN Paciente p ON p.DNIPaciente = c.DNIPaciente
                    JOIN Usuario u ON u.IdUsuario = p.IdUsuario
                    JOIN Doctor d ON d.DNIDoctor = c.DNIDoctor
                    LEFT JOIN Usuario u_doc ON u_doc.IdUsuario = d.IdUsuario
                    LEFT JOIN Sede s ON s.IdSede = c.IdSede
                    LEFT JOIN PreferenciasNotificacion pn ON pn.IdUsuario = u.IdUsuario
                    WHERE c.IdCita = %s
                    """,
                    (id_cita,),
                )
                f = cursor.fetchone()

        if not f:
            return None

        fecha_str, hora_str = formatear_fecha_hora_es(f[1])
        modalidad = "Virtual" if (f[2] or "").strip().lower() == "virtual" else "Presencial"
        enlace = (f[4] or "").strip()
        if modalidad == "Virtual" and not enlace:
            enlace = generar_enlace_virtual(f[0])

        return {
            "idCita": f[0],
            "fechaHoraDt": f[1],
            "fechaTexto": fecha_str,
            "horaTexto": hora_str,
            "modalidad": modalidad,
            "estado": f[3],
            "enlaceVirtual": enlace,
            "idUsuario": f[5],
            "correo": (f[6] or "").strip(),
            "nombrePaciente": (f[7] or "Usuaria").strip(),
            "doctor": formatear_nombre_doctor(f[8] or "", f[9] or ""),
            "especialidad": f[10] or "Especialista",
            "sede": f[11] or "",
            "direccionSede": f[12] or "",
            "notifCitas": bool(f[13]),
            "correoDoctor": (f[14] or "").strip() if len(f) > 14 else "",
        }

    # ===========================================================
    # PLANTILLAS HTML DE CORREO (BREVO)
    # ===========================================================

    @staticmethod
    def _envolver_plantilla_html(subtitulo: str, cuerpo_html: str) -> str:
        return f"""
        <html>
        <body style="margin:0;padding:0;background:#F5F0E8;font-family:Arial, sans-serif;">
        <table width="100%" cellpadding="0" cellspacing="0" style="background:#F5F0E8;padding:24px 0;">
        <tr><td align="center">
        <table width="600" style="background:white;border-radius:12px;overflow:hidden;box-shadow:0 4px 12px rgba(0,0,0,0.06);">
            <tr><td style="background:#1F3326;padding:28px;text-align:center;">
                <h1 style="color:white;margin:0;font-size:26px;font-family:Georgia, serif;">NeuroPausa</h1>
                <p style="color:#CFE0D4;margin:6px 0 0 0;font-size:14px;">{subtitulo}</p>
            </td></tr>
            <tr><td style="padding:34px 30px;">
                {cuerpo_html}
            </td></tr>
            <tr><td style="background:#F1F4F2;padding:18px;text-align:center;color:#7d8780;font-size:12px;">
                <p style="margin:0;">© 2026 NeuroPausa · Puedes gestionar tus notificaciones en Perfil → Notificaciones.</p>
            </td></tr>
        </table>
        </td></tr></table>
        </body></html>
        """

    @staticmethod
    def _bloque_detalle_cita_html(detalle: Dict[str, Any]) -> str:
        if detalle["modalidad"] == "Virtual":
            ubicacion_html = (
                f"<tr><td style='padding:6px 0;color:#666;'><b>Modalidad:</b></td>"
                f"<td style='padding:6px 0;color:#2C3E50;'>Virtual (videollamada)</td></tr>"
                f"<tr><td style='padding:6px 0;color:#666;'><b>Enlace:</b></td>"
                f"<td style='padding:6px 0;'><a href='{detalle['enlaceVirtual']}' style='color:#1F3326;font-weight:bold;'>{detalle['enlaceVirtual']}</a></td></tr>"
            )
        else:
            lugar = detalle["sede"] or "Sede NeuroPausa"
            direccion = f" — {detalle['direccionSede']}" if detalle["direccionSede"] else ""
            ubicacion_html = (
                f"<tr><td style='padding:6px 0;color:#666;'><b>Modalidad:</b></td>"
                f"<td style='padding:6px 0;color:#2C3E50;'>Presencial</td></tr>"
                f"<tr><td style='padding:6px 0;color:#666;'><b>Dirección:</b></td>"
                f"<td style='padding:6px 0;color:#2C3E50;'>{lugar}{direccion}</td></tr>"
            )

        return f"""
        <div style="background:#F8FBF8;border:1px solid #dce8de;border-left:4px solid #1F3326;border-radius:8px;padding:18px;margin:20px 0;">
            <table width="100%" cellpadding="0" cellspacing="0" style="font-size:14px;">
                <tr><td style="padding:6px 0;color:#666;width:130px;"><b>Especialista:</b></td>
                    <td style="padding:6px 0;color:#2C3E50;">{detalle['doctor']} ({detalle['especialidad']})</td></tr>
                <tr><td style="padding:6px 0;color:#666;"><b>Fecha:</b></td>
                    <td style="padding:6px 0;color:#2C3E50;">{detalle['fechaTexto']}</td></tr>
                <tr><td style="padding:6px 0;color:#666;"><b>Hora:</b></td>
                    <td style="padding:6px 0;color:#2C3E50;">{detalle['horaTexto']} (hora Perú)</td></tr>
                {ubicacion_html}
            </table>
        </div>
        """

    def construir_correo_confirmacion_cita(self, detalle: Dict[str, Any]) -> Tuple[str, str]:
        asunto = f"Cita confirmada con {detalle['doctor']} - NeuroPausa"
        boton = ""
        if detalle["modalidad"] == "Virtual" and detalle["enlaceVirtual"]:
            boton = f"""
            <div style="text-align:center;margin:24px 0;">
                <a href="{detalle['enlaceVirtual']}" style="background:#1F3326;color:white;padding:13px 26px;text-decoration:none;border-radius:8px;font-weight:bold;font-size:15px;display:inline-block;">
                    Guardar enlace de videollamada
                </a>
            </div>
            """
        cuerpo = f"""
            <h2 style="color:#2C3E50;margin-top:0;">¡Tu cita ha sido confirmada, {detalle['nombrePaciente']}!</h2>
            <p style="color:#555;font-size:15px;line-height:1.6;">
                Hemos registrado tu consulta en <b>NeuroPausa</b>. Aquí tienes todos los detalles:
            </p>
            {self._bloque_detalle_cita_html(detalle)}
            {boton}
            <p style="color:#666;font-size:13.5px;line-height:1.5;">
                También te enviaremos un recordatorio 24 horas y 1 hora antes de tu cita.
            </p>
        """
        return asunto, self._envolver_plantilla_html("Confirmación de cita", cuerpo)

    def construir_correo_recordatorio_24h(self, detalle: Dict[str, Any]) -> Tuple[str, str]:
        asunto = f"Recordatorio: Tu cita es mañana con {detalle['doctor']} - NeuroPausa"
        cuerpo = f"""
            <h2 style="color:#2C3E50;margin-top:0;">Hola, {detalle['nombrePaciente']}</h2>
            <p style="color:#555;font-size:15px;line-height:1.6;">
                Te recordamos que tienes una consulta programada dentro de las próximas <b>24 horas</b>:
            </p>
            {self._bloque_detalle_cita_html(detalle)}
            <p style="color:#666;font-size:13.5px;line-height:1.5;">
                Consejo: puedes exportar tu resumen de Salud y Diario en PDF desde la sección <b>Salud</b> para compartirlo con tu especialista.
            </p>
        """
        return asunto, self._envolver_plantilla_html("Recordatorio de cita (24 horas antes)", cuerpo)

    def construir_correo_recordatorio_1h(self, detalle: Dict[str, Any]) -> Tuple[str, str]:
        asunto = f"Tu cita comienza en 1 hora con {detalle['doctor']} - NeuroPausa"
        boton = ""
        if detalle["modalidad"] == "Virtual" and detalle["enlaceVirtual"]:
            boton = f"""
            <div style="text-align:center;margin:24px 0;">
                <a href="{detalle['enlaceVirtual']}" style="background:#1F3326;color:white;padding:14px 28px;text-decoration:none;border-radius:8px;font-weight:bold;font-size:15px;display:inline-block;">
                    Unirme a la consulta virtual
                </a>
            </div>
            """
        cuerpo = f"""
            <h2 style="color:#2C3E50;margin-top:0;">¡Tu consulta comienza pronto, {detalle['nombrePaciente']}!</h2>
            <p style="color:#555;font-size:15px;line-height:1.6;">
                Te recordamos que tu cita está programada en aproximadamente <b>1 hora</b>:
            </p>
            {self._bloque_detalle_cita_html(detalle)}
            {boton}
        """
        return asunto, self._envolver_plantilla_html("Recordatorio de cita (1 hora antes)", cuerpo)

    def construir_correo_cita_reprogramada(
        self, detalle: Dict[str, Any], fecha_anterior_str: str
    ) -> Tuple[str, str]:
        asunto = f"Tu cita con {detalle['doctor']} fue reprogramada - NeuroPausa"
        cuerpo = f"""
            <h2 style="color:#2C3E50;margin-top:0;">Hola, {detalle['nombrePaciente']}</h2>
            <p style="color:#555;font-size:15px;line-height:1.6;">
                Tu cita originalmente programada para <b>{fecha_anterior_str}</b> ha sido <b>reprogramada</b>. Estos son los nuevos detalles:
            </p>
            {self._bloque_detalle_cita_html(detalle)}
            <p style="color:#666;font-size:13.5px;line-height:1.5;">
                Recibirás nuevos recordatorios antes de la fecha actualizada.
            </p>
        """
        return asunto, self._envolver_plantilla_html("Actualización de cita reprogramada", cuerpo)

    def construir_correo_cita_cancelada(
        self, detalle: Dict[str, Any], motivo: str = ""
    ) -> Tuple[str, str]:
        asunto = f"Aviso: Tu cita con {detalle['doctor']} ha sido cancelada - NeuroPausa"
        bloque_motivo = (
            f"<p style='color:#666;font-size:14px;'><b>Motivo indicado:</b> {motivo}</p>"
            if motivo else ""
        )
        cuerpo = f"""
            <h2 style="color:#2C3E50;margin-top:0;">Hola, {detalle['nombrePaciente']}</h2>
            <p style="color:#555;font-size:15px;line-height:1.6;">
                Te confirmamos que tu cita del <b>{detalle['fechaTexto']} a las {detalle['horaTexto']}</b> con <b>{detalle['doctor']}</b> ha sido <b>cancelada</b>.
            </p>
            {bloque_motivo}
            <p style="color:#666;font-size:14px;line-height:1.5;">
                Cuando lo necesites, puedes agendar una nueva consulta desde la sección <b>Especialistas</b> de NeuroPausa.
            </p>
        """
        return asunto, self._envolver_plantilla_html("Aviso de cita cancelada", cuerpo)

    def construir_correo_solicitud_cita_publica(self, datos: Dict[str, Any]) -> Tuple[str, str]:
        nombre = html_lib.escape(str(datos.get("nombre") or "Paciente").strip())
        modalidad = "Virtual" if str(datos.get("modalidad") or "").strip().lower() == "virtual" else "Presencial"
        sede = html_lib.escape(str(datos.get("sede") or "").strip())
        telefono = html_lib.escape(str(datos.get("telefono") or "").strip())
        direccion = html_lib.escape(str(datos.get("direccion") or "").strip())
        fecha_pref = html_lib.escape(str(datos.get("fechaPreferida") or "Por coordinar").strip())
        hora_pref = html_lib.escape(str(datos.get("horaPreferida") or "Por coordinar").strip())
        motivo = html_lib.escape(str(datos.get("motivo") or "").strip())

        asunto = f"Solicitud de cita {modalidad.lower()} recibida - NeuroPausa"

        filas = [
            f"<tr><td style='padding:6px 0;color:#666;width:140px;'><b>Modalidad:</b></td>"
            f"<td style='padding:6px 0;color:#2C3E50;'>{modalidad}{' (videollamada)' if modalidad == 'Virtual' else ''}</td></tr>"
        ]
        if modalidad == "Presencial" and sede:
            filas.append(
                f"<tr><td style='padding:6px 0;color:#666;'><b>Sede:</b></td>"
                f"<td style='padding:6px 0;color:#2C3E50;'>{sede} (Lima)</td></tr>"
            )
        filas.append(
            f"<tr><td style='padding:6px 0;color:#666;'><b>Fecha preferida:</b></td>"
            f"<td style='padding:6px 0;color:#2C3E50;'>{fecha_pref}</td></tr>"
        )
        filas.append(
            f"<tr><td style='padding:6px 0;color:#666;'><b>Hora preferida:</b></td>"
            f"<td style='padding:6px 0;color:#2C3E50;'>{hora_pref}</td></tr>"
        )
        if telefono:
            filas.append(
                f"<tr><td style='padding:6px 0;color:#666;'><b>Teléfono:</b></td>"
                f"<td style='padding:6px 0;color:#2C3E50;'>{telefono}</td></tr>"
            )
        if direccion:
            filas.append(
                f"<tr><td style='padding:6px 0;color:#666;'><b>Dirección:</b></td>"
                f"<td style='padding:6px 0;color:#2C3E50;'>{direccion}</td></tr>"
            )
        if motivo:
            filas.append(
                f"<tr><td style='padding:6px 0;color:#666;vertical-align:top;'><b>Motivo:</b></td>"
                f"<td style='padding:6px 0;color:#2C3E50;'>{motivo}</td></tr>"
            )

        cuerpo = f"""
            <h2 style="color:#2C3E50;margin-top:0;">¡Recibimos tu solicitud de cita, {nombre}!</h2>
            <p style="color:#555;font-size:15px;line-height:1.6;">
                Gracias por confiar en <b>NeuroPausa</b>. Hemos registrado los datos de tu solicitud de consulta y nuestro equipo te confirmará la disponibilidad a la brevedad:
            </p>
            <div style="background:#F8FBF8;border:1px solid #dce8de;border-left:4px solid #1F3326;border-radius:8px;padding:18px;margin:20px 0;">
                <table width="100%" cellpadding="0" cellspacing="0" style="font-size:14px;">
                    {''.join(filas)}
                </table>
            </div>
            <p style="color:#666;font-size:13.5px;line-height:1.5;">
                {'Te enviaremos el enlace de videollamada antes de tu sesión.' if modalidad == 'Virtual' else 'Te confirmaremos la dirección exacta y recomendaciones para tu visita presencial.'}
            </p>
        """
        return asunto, self._envolver_plantilla_html("Confirmación de solicitud de cita", cuerpo)

    def enviar_confirmacion_solicitud_cita_publica(
        self, datos: Dict[str, Any]
    ) -> Tuple[bool, Optional[str]]:
        correo = str(datos.get("correo") or "").strip()
        nombre = str(datos.get("nombre") or "Paciente").strip()
        if not correo:
            return False, "Correo electrónico requerido"
        asunto, html = self.construir_correo_solicitud_cita_publica(datos)
        return self._enviar_correo_html(correo, nombre, asunto, html)

    # ===========================================================
    # PLANTILLAS HTML PARA EL DOCTOR / ESPECIALISTA (RF-78)
    # ===========================================================

    @staticmethod
    def _bloque_detalle_para_doctor_html(detalle: Dict[str, Any]) -> str:
        if detalle["modalidad"] == "Virtual":
            ubicacion_html = (
                f"<tr><td style='padding:6px 0;color:#666;'><b>Modalidad:</b></td>"
                f"<td style='padding:6px 0;color:#2C3E50;'>Virtual (videollamada)</td></tr>"
                f"<tr><td style='padding:6px 0;color:#666;'><b>Enlace actual:</b></td>"
                f"<td style='padding:6px 0;'><a href='{detalle['enlaceVirtual']}' style='color:#1F3326;font-weight:bold;'>{detalle['enlaceVirtual']}</a></td></tr>"
            )
        else:
            lugar = detalle["sede"] or "Sede NeuroPausa"
            direccion = f" — {detalle['direccionSede']}" if detalle["direccionSede"] else ""
            ubicacion_html = (
                f"<tr><td style='padding:6px 0;color:#666;'><b>Modalidad:</b></td>"
                f"<td style='padding:6px 0;color:#2C3E50;'>Presencial</td></tr>"
                f"<tr><td style='padding:6px 0;color:#666;'><b>Sede:</b></td>"
                f"<td style='padding:6px 0;color:#2C3E50;'>{lugar}{direccion}</td></tr>"
            )

        return f"""
        <div style="background:#F8FBF8;border:1px solid #dce8de;border-left:4px solid #1F3326;border-radius:8px;padding:18px;margin:20px 0;">
            <table width="100%" cellpadding="0" cellspacing="0" style="font-size:14px;">
                <tr><td style="padding:6px 0;color:#666;width:130px;"><b>Paciente:</b></td>
                    <td style="padding:6px 0;color:#2C3E50;">{detalle['nombrePaciente']}</td></tr>
                <tr><td style="padding:6px 0;color:#666;"><b>Fecha:</b></td>
                    <td style="padding:6px 0;color:#2C3E50;">{detalle['fechaTexto']}</td></tr>
                <tr><td style="padding:6px 0;color:#666;"><b>Hora:</b></td>
                    <td style="padding:6px 0;color:#2C3E50;">{detalle['horaTexto']} (hora Perú)</td></tr>
                {ubicacion_html}
            </table>
        </div>
        """

    def construir_correo_doctor_nueva_cita(self, detalle: Dict[str, Any]) -> Tuple[str, str]:
        asunto = f"Nueva cita agendada: {detalle['nombrePaciente']} ({detalle['fechaTexto']}) - NeuroPausa"
        cuerpo = f"""
            <h2 style="color:#2C3E50;margin-top:0;">Nueva cita en tu agenda, {detalle['doctor']}</h2>
            <p style="color:#555;font-size:15px;line-height:1.6;">
                Una paciente ha agendado una nueva consulta contigo a través de <b>NeuroPausa</b>:
            </p>
            {self._bloque_detalle_para_doctor_html(detalle)}
            <p style="color:#666;font-size:13.5px;line-height:1.5;">
                Puedes gestionar tus citas, actualizar el enlace de videollamada o registrar notas clínicas desde tu <b>Panel Médico</b>.
            </p>
        """
        return asunto, self._envolver_plantilla_html("Notificación de agenda médica", cuerpo)

    def construir_correo_doctor_cita_reprogramada(
        self, detalle: Dict[str, Any], fecha_anterior_str: str
    ) -> Tuple[str, str]:
        asunto = f"Cita reprogramada por {detalle['nombrePaciente']} - NeuroPausa"
        cuerpo = f"""
            <h2 style="color:#2C3E50;margin-top:0;">Actualización en tu agenda, {detalle['doctor']}</h2>
            <p style="color:#555;font-size:15px;line-height:1.6;">
                La paciente <b>{detalle['nombrePaciente']}</b> reprogramó su cita originalmente prevista para <b>{fecha_anterior_str}</b>. Estos son los nuevos detalles:
            </p>
            {self._bloque_detalle_para_doctor_html(detalle)}
        """
        return asunto, self._envolver_plantilla_html("Aviso de cita reprogramada", cuerpo)

    def construir_correo_doctor_cita_cancelada(
        self, detalle: Dict[str, Any], motivo: str = ""
    ) -> Tuple[str, str]:
        asunto = f"Cita cancelada por {detalle['nombrePaciente']} ({detalle['fechaTexto']}) - NeuroPausa"
        bloque_motivo = (
            f"<p style='color:#666;font-size:14px;'><b>Motivo indicado por la paciente:</b> {motivo}</p>"
            if motivo else ""
        )
        cuerpo = f"""
            <h2 style="color:#2C3E50;margin-top:0;">Aviso de cancelación, {detalle['doctor']}</h2>
            <p style="color:#555;font-size:15px;line-height:1.6;">
                La paciente <b>{detalle['nombrePaciente']}</b> ha cancelado su cita del <b>{detalle['fechaTexto']} a las {detalle['horaTexto']}</b>.
            </p>
            {bloque_motivo}
            <p style="color:#666;font-size:14px;line-height:1.5;">
                Ese bloque horario ha quedado liberado automáticamente en tu agenda.
            </p>
        """
        return asunto, self._envolver_plantilla_html("Aviso de cita cancelada", cuerpo)

    # ===========================================================
    # ENVÍOS ASÍNCRONOS (RF-59, RF-62, RF-78)
    # ===========================================================

    def _despachar_async(self, fn: Callable[[], None]) -> None:
        if self._executor is not None:
            self._executor.submit(fn)
        else:
            fn()

    def enviar_confirmacion_cita_async(self, id_cita: int) -> None:
        def _tarea():
            try:
                detalle = self.obtener_detalle_cita(id_cita)
                if not detalle:
                    return
                if detalle["correo"] and detalle["notifCitas"]:
                    asunto, html = self.construir_correo_confirmacion_cita(detalle)
                    self._enviar_correo_html(detalle["correo"], detalle["nombrePaciente"], asunto, html)
                # RF-78: Notificar también al doctor cuando se agenda una cita
                if detalle.get("correoDoctor"):
                    asunto_doc, html_doc = self.construir_correo_doctor_nueva_cita(detalle)
                    self._enviar_correo_html(detalle["correoDoctor"], detalle["doctor"], asunto_doc, html_doc)
            except Exception:
                print(f"ERROR en envío de confirmación para cita {id_cita}:")
                print(traceback.format_exc())

        self._despachar_async(_tarea)

    def enviar_aviso_reprogramacion_async(self, id_cita: int, fecha_anterior_dt: Optional[datetime.datetime]) -> None:
        fecha_ant, hora_ant = formatear_fecha_hora_es(fecha_anterior_dt)
        fecha_anterior_str = f"{fecha_ant} a las {hora_ant}".strip()

        def _tarea():
            try:
                detalle = self.obtener_detalle_cita(id_cita)
                if not detalle:
                    return
                if detalle["correo"] and detalle["notifCitas"]:
                    asunto, html = self.construir_correo_cita_reprogramada(detalle, fecha_anterior_str)
                    self._enviar_correo_html(detalle["correo"], detalle["nombrePaciente"], asunto, html)
                # RF-78: Notificar también al doctor cuando se reprograma una cita
                if detalle.get("correoDoctor"):
                    asunto_doc, html_doc = self.construir_correo_doctor_cita_reprogramada(detalle, fecha_anterior_str)
                    self._enviar_correo_html(detalle["correoDoctor"], detalle["doctor"], asunto_doc, html_doc)
            except Exception:
                print(f"ERROR en envío de aviso de reprogramación para cita {id_cita}:")
                print(traceback.format_exc())

        self._despachar_async(_tarea)

    def enviar_aviso_cancelacion_async(self, id_cita: int, motivo: str = "") -> None:
        def _tarea():
            try:
                detalle = self.obtener_detalle_cita(id_cita)
                if not detalle:
                    return
                if detalle["correo"] and detalle["notifCitas"]:
                    asunto, html = self.construir_correo_cita_cancelada(detalle, motivo)
                    self._enviar_correo_html(detalle["correo"], detalle["nombrePaciente"], asunto, html)
                # RF-78: Notificar también al doctor cuando se cancela una cita
                if detalle.get("correoDoctor"):
                    asunto_doc, html_doc = self.construir_correo_doctor_cita_cancelada(detalle, motivo)
                    self._enviar_correo_html(detalle["correoDoctor"], detalle["doctor"], asunto_doc, html_doc)
            except Exception:
                print(f"ERROR en envío de aviso de cancelación para cita {id_cita}:")
                print(traceback.format_exc())

        self._despachar_async(_tarea)

    # ===========================================================
    # PROCESADOR DE RECORDATORIOS 24H Y 1H CON IDEMPOTENCIA (RF-60, RF-61, RF-64)
    # ===========================================================

    def procesar_recordatorios_pendientes(self) -> Dict[str, int]:
        enviados_24h = self._procesar_ventana("24h")
        enviados_1h = self._procesar_ventana("1h")
        return {"enviados24h": enviados_24h, "enviados1h": enviados_1h}

    def _procesar_ventana(self, tipo: str) -> int:
        if tipo == "1h":
            columna = "recordatorio_1h_enviado"
            filtro_tiempo = """
                c.FechaHoraCita > (NOW() AT TIME ZONE 'America/Lima')
                AND c.FechaHoraCita <= (NOW() AT TIME ZONE 'America/Lima') + INTERVAL '1 hour'
            """
        else:
            columna = "recordatorio_24h_enviado"
            filtro_tiempo = """
                c.FechaHoraCita > (NOW() AT TIME ZONE 'America/Lima') + INTERVAL '1 hour'
                AND c.FechaHoraCita <= (NOW() AT TIME ZONE 'America/Lima') + INTERVAL '24 hours'
            """

        citas_ids: List[int] = []
        with self._get_connection() as conn:
            with conn.cursor() as cursor:
                self.asegurar_esquema(conn, cursor)
                cursor.execute(
                    f"""
                    SELECT c.IdCita
                    FROM Cita c
                    JOIN Paciente p ON p.DNIPaciente = c.DNIPaciente
                    JOIN Usuario u ON u.IdUsuario = p.IdUsuario
                    LEFT JOIN PreferenciasNotificacion pn ON pn.IdUsuario = u.IdUsuario
                    WHERE COALESCE(c.Estado, 'Programada') NOT IN ('Cancelada', 'Completada')
                      AND COALESCE(c.{columna}, FALSE) = FALSE
                      AND COALESCE(pn.NotifCitas, TRUE) = TRUE
                      AND {filtro_tiempo}
                    ORDER BY c.FechaHoraCita ASC
                    LIMIT 50
                    """
                )
                citas_ids = [row[0] for row in cursor.fetchall()]

        enviados = 0
        for id_cita in citas_ids:
            # RF-64: Claim atómico en BD para evitar correos duplicados bajo concurrencia
            reclamada = False
            with self._get_connection() as conn:
                with conn.cursor() as cursor:
                    cursor.execute(
                        f"""
                        UPDATE Cita
                        SET {columna} = TRUE
                        WHERE IdCita = %s AND COALESCE({columna}, FALSE) = FALSE
                        RETURNING IdCita
                        """,
                        (id_cita,),
                    )
                    reclamada = cursor.fetchone() is not None
                conn.commit()

            if not reclamada:
                continue

            detalle = self.obtener_detalle_cita(id_cita)
            if not detalle or not detalle["correo"]:
                continue

            if tipo == "1h":
                asunto, html = self.construir_correo_recordatorio_1h(detalle)
            else:
                asunto, html = self.construir_correo_recordatorio_24h(detalle)

            ok, _ = self._enviar_correo_html(detalle["correo"], detalle["nombrePaciente"], asunto, html)
            if ok:
                enviados += 1
            else:
                # Si falla el proveedor de correo, revertir bandera para reintentar en el siguiente ciclo
                with self._get_connection() as conn:
                    with conn.cursor() as cursor:
                        cursor.execute(
                            f"UPDATE Cita SET {columna} = FALSE WHERE IdCita = %s",
                            (id_cita,),
                        )
                    conn.commit()

        return enviados

    def iniciar_scheduler_recordatorios(self, intervalo_segundos: int = 300) -> None:
        with self._scheduler_lock:
            if self._scheduler_iniciado:
                return
            self._scheduler_iniciado = True

        def _loop():
            # Esperar brevemente al arranque antes del primer barrido
            time.sleep(15)
            while True:
                try:
                    res = self.procesar_recordatorios_pendientes()
                    if res["enviados24h"] or res["enviados1h"]:
                        print(f"Recordatorios enviados: 24h={res['enviados24h']}, 1h={res['enviados1h']}")
                except Exception as ex:
                    print(f"WARN en scheduler de recordatorios: {ex}")
                time.sleep(max(60, int(intervalo_segundos)))

        hilo = threading.Thread(target=_loop, name="notificaciones-scheduler", daemon=True)
        hilo.start()
