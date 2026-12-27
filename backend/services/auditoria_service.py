import json
import threading
import traceback
from typing import Any, Callable, Dict, List, Optional


class AuditoriaService:
    """
    Servicio transversal de auditoría y privacidad (RF-83, RF-84, RF-85):
    - RF-83: Registro y consulta de envíos/errores de correo Brevo + estado de recordatorios
    - RF-84: Auditoría inmutable de eventos críticos (citas, roles, cuentas, gestión admin)
    - RF-85: Consentimiento explícito de la paciente para compartir su Diario con especialistas
    """

    def __init__(self, connection_factory: Callable[[], Any]):
        self._get_connection = connection_factory
        self._esquema_listo = False
        self._lock = threading.Lock()

    def asegurar_esquema(self, conn=None, cursor=None) -> None:
        if self._esquema_listo:
            return
        with self._lock:
            if self._esquema_listo:
                return
            own_conn = conn is None
            if own_conn:
                conn = self._get_connection()
                cursor = conn.cursor()
            try:
                cursor.execute(
                    """
                    CREATE TABLE IF NOT EXISTS AuditoriaEvento (
                        IdAuditoria SERIAL PRIMARY KEY,
                        FechaHora TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                        IdUsuario INTEGER,
                        UsuarioCorreo VARCHAR(180),
                        RolUsuario VARCHAR(40),
                        TipoEvento VARCHAR(60) NOT NULL,
                        Entidad VARCHAR(60),
                        EntidadId VARCHAR(80),
                        Detalle TEXT,
                        IpOrigen VARCHAR(64)
                    )
                    """
                )
                cursor.execute(
                    """
                    CREATE TABLE IF NOT EXISTS CorreoLog (
                        IdCorreoLog SERIAL PRIMARY KEY,
                        FechaHora TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                        Destinatario VARCHAR(180) NOT NULL,
                        Asunto VARCHAR(255),
                        Proveedor VARCHAR(30) NOT NULL DEFAULT 'brevo',
                        Estado VARCHAR(20) NOT NULL,
                        ErrorDetalle TEXT
                    )
                    """
                )
                cursor.execute(
                    """
                    CREATE TABLE IF NOT EXISTS ConsentimientoPrivacidad (
                        IdUsuario INTEGER PRIMARY KEY REFERENCES Usuario(IdUsuario) ON DELETE CASCADE,
                        CompartirDiarioEspecialistas BOOLEAN NOT NULL DEFAULT TRUE,
                        ActualizadoEn TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                        IpOrigen VARCHAR(64)
                    )
                    """
                )
                cursor.execute(
                    "ALTER TABLE Cita ADD COLUMN IF NOT EXISTS recordatorio_24h_enviado BOOLEAN NOT NULL DEFAULT FALSE"
                )
                cursor.execute(
                    "ALTER TABLE Cita ADD COLUMN IF NOT EXISTS recordatorio_1h_enviado BOOLEAN NOT NULL DEFAULT FALSE"
                )
                conn.commit()
                self._esquema_listo = True
            finally:
                if own_conn:
                    cursor.close()
                    conn.close()

    # ===========================================================
    # RF-84: AUDITORÍA DE EVENTOS CRÍTICOS
    # ===========================================================

    def registrar_evento(
        self,
        tipo_evento: str,
        id_usuario: Optional[int] = None,
        usuario_correo: Optional[str] = None,
        rol_usuario: Optional[str] = None,
        entidad: Optional[str] = None,
        entidad_id: Optional[Any] = None,
        detalle: Optional[Any] = None,
        ip_origen: Optional[str] = None,
    ) -> None:
        """Registra un evento crítico sin interrumpir el flujo principal si ocurre un fallo transitorio."""
        try:
            if isinstance(detalle, (dict, list)):
                detalle_str = json.dumps(detalle, ensure_ascii=False)
            else:
                detalle_str = str(detalle) if detalle is not None else ""

            with self._get_connection() as conn:
                with conn.cursor() as cursor:
                    self.asegurar_esquema(conn, cursor)
                    correo_res = usuario_correo
                    if not correo_res and id_usuario:
                        cursor.execute("SELECT Correo FROM Usuario WHERE IdUsuario = %s", (id_usuario,))
                        row = cursor.fetchone()
                        if row:
                            correo_res = row[0]

                    cursor.execute(
                        """
                        INSERT INTO AuditoriaEvento
                            (IdUsuario, UsuarioCorreo, RolUsuario, TipoEvento, Entidad, EntidadId, Detalle, IpOrigen)
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                        """,
                        (
                            id_usuario,
                            (correo_res or "")[:180],
                            (rol_usuario or "Sistema")[:40],
                            (tipo_evento or "EVENTO")[:60],
                            (entidad or "")[:60],
                            str(entidad_id)[:80] if entidad_id is not None else None,
                            detalle_str[:2000],
                            (ip_origen or "")[:64],
                        ),
                    )
                conn.commit()
        except Exception:
            print(f"WARN: No se pudo registrar evento de auditoría {tipo_evento}:")
            print(traceback.format_exc())

    def listar_eventos(
        self,
        tipo_evento: Optional[str] = None,
        limite: int = 80,
    ) -> List[Dict[str, Any]]:
        limite_safe = max(1, min(200, int(limite or 80)))
        with self._get_connection() as conn:
            with conn.cursor() as cursor:
                self.asegurar_esquema(conn, cursor)
                if tipo_evento and tipo_evento.strip():
                    cursor.execute(
                        """
                        SELECT IdAuditoria, FechaHora, IdUsuario, UsuarioCorreo, RolUsuario,
                               TipoEvento, Entidad, EntidadId, Detalle, IpOrigen
                        FROM AuditoriaEvento
                        WHERE TipoEvento = %s
                        ORDER BY FechaHora DESC, IdAuditoria DESC
                        LIMIT %s
                        """,
                        (tipo_evento.strip(), limite_safe),
                    )
                else:
                    cursor.execute(
                        """
                        SELECT IdAuditoria, FechaHora, IdUsuario, UsuarioCorreo, RolUsuario,
                               TipoEvento, Entidad, EntidadId, Detalle, IpOrigen
                        FROM AuditoriaEvento
                        ORDER BY FechaHora DESC, IdAuditoria DESC
                        LIMIT %s
                        """,
                        (limite_safe,),
                    )
                filas = cursor.fetchall()

        return [
            {
                "id": f[0],
                "fechaHora": f[1].isoformat() if f[1] else "",
                "idUsuario": f[2],
                "usuarioCorreo": f[3] or "Sistema",
                "rolUsuario": f[4] or "Sistema",
                "tipoEvento": f[5],
                "entidad": f[6] or "",
                "entidadId": f[7] or "",
                "detalle": f[8] or "",
                "ipOrigen": f[9] or "",
            }
            for f in filas
        ]

    # ===========================================================
    # RF-83: LOGS DE CORREO (BREVO) Y ESTADO DE RECORDATORIOS
    # ===========================================================

    def registrar_envio_correo(
        self,
        destinatario: str,
        asunto: str,
        exito: bool,
        proveedor: str = "brevo",
        error_detalle: Optional[str] = None,
    ) -> None:
        try:
            with self._get_connection() as conn:
                with conn.cursor() as cursor:
                    self.asegurar_esquema(conn, cursor)
                    cursor.execute(
                        """
                        INSERT INTO CorreoLog (Destinatario, Asunto, Proveedor, Estado, ErrorDetalle)
                        VALUES (%s, %s, %s, %s, %s)
                        """,
                        (
                            (destinatario or "")[:180],
                            (asunto or "")[:255],
                            (proveedor or "brevo")[:30],
                            "enviado" if exito else "error",
                            (str(error_detalle)[:2000] if error_detalle else None),
                        ),
                    )
                conn.commit()
        except Exception:
            print("WARN: No se pudo registrar CorreoLog:")
            print(traceback.format_exc())

    def obtener_auditoria_correos(self, limite: int = 50) -> Dict[str, Any]:
        limite_safe = max(1, min(150, int(limite or 50)))
        with self._get_connection() as conn:
            with conn.cursor() as cursor:
                self.asegurar_esquema(conn, cursor)

                cursor.execute(
                    """
                    SELECT
                        COUNT(*) FILTER (WHERE Estado = 'enviado') AS total_enviados,
                        COUNT(*) FILTER (WHERE Estado = 'error') AS total_errores,
                        COUNT(*) FILTER (WHERE Estado = 'error' AND FechaHora >= NOW() - INTERVAL '24 hours') AS errores_24h
                    FROM CorreoLog
                    """
                )
                stats_row = cursor.fetchone() or (0, 0, 0)

                cursor.execute(
                    """
                    SELECT IdCorreoLog, FechaHora, Destinatario, Asunto, Proveedor, Estado, ErrorDetalle
                    FROM CorreoLog
                    ORDER BY FechaHora DESC, IdCorreoLog DESC
                    LIMIT %s
                    """,
                    (limite_safe,),
                )
                logs = [
                    {
                        "id": r[0],
                        "fechaHora": r[1].isoformat() if r[1] else "",
                        "destinatario": r[2],
                        "asunto": r[3] or "",
                        "proveedor": r[4] or "brevo",
                        "estado": r[5],
                        "errorDetalle": r[6] or "",
                    }
                    for r in cursor.fetchall()
                ]

                # Estado de recordatorios programados de citas futuras / recientes
                cursor.execute(
                    """
                    SELECT
                        c.IdCita,
                        c.FechaHoraCita,
                        COALESCE(c.TipoCita, 'Presencial') AS Modalidad,
                        COALESCE(c.Estado, 'Programada') AS Estado,
                        COALESCE(c.recordatorio_24h_enviado, FALSE) AS r24,
                        COALESCE(c.recordatorio_1h_enviado, FALSE) AS r1,
                        d.Nombre || ' ' || d.Apellidos AS Doctor
                    FROM Cita c
                    JOIN Doctor d ON d.DNIDoctor = c.DNIDoctor
                    WHERE c.FechaHoraCita >= (NOW() AT TIME ZONE 'America/Lima') - INTERVAL '2 days'
                    ORDER BY c.FechaHoraCita ASC
                    LIMIT 40
                    """
                )
                recordatorios = [
                    {
                        "idCita": r[0],
                        "fechaHora": r[1].isoformat() if r[1] else "",
                        "modalidad": r[2],
                        "estado": r[3],
                        "recordatorio24hEnviado": bool(r[4]),
                        "recordatorio1hEnviado": bool(r[5]),
                        "doctor": (r[6] or "").strip(),
                    }
                    for r in cursor.fetchall()
                ]

        return {
            "resumen": {
                "totalEnviados": int(stats_row[0] or 0),
                "totalErrores": int(stats_row[1] or 0),
                "erroresUltimas24h": int(stats_row[2] or 0),
            },
            "logs": logs,
            "recordatorios": recordatorios,
        }

    # ===========================================================
    # RF-85: CONSENTIMIENTO DE PRIVACIDAD DEL DIARIO
    # ===========================================================

    def obtener_consentimiento(self, user_id: int) -> Dict[str, Any]:
        with self._get_connection() as conn:
            with conn.cursor() as cursor:
                self.asegurar_esquema(conn, cursor)
                cursor.execute(
                    """
                    SELECT CompartirDiarioEspecialistas, ActualizadoEn
                    FROM ConsentimientoPrivacidad
                    WHERE IdUsuario = %s
                    """,
                    (user_id,),
                )
                fila = cursor.fetchone()

        if not fila:
            return {
                "compartirDiario": True,
                "actualizadoEn": None,
                "configuradoExplicitamente": False,
            }
        return {
            "compartirDiario": bool(fila[0]),
            "actualizadoEn": fila[1].isoformat() if fila[1] else None,
            "configuradoExplicitamente": True,
        }

    def actualizar_consentimiento(
        self,
        user_id: int,
        compartir_diario: bool,
        ip_origen: Optional[str] = None,
    ) -> Dict[str, Any]:
        with self._get_connection() as conn:
            with conn.cursor() as cursor:
                self.asegurar_esquema(conn, cursor)
                cursor.execute(
                    """
                    INSERT INTO ConsentimientoPrivacidad
                        (IdUsuario, CompartirDiarioEspecialistas, ActualizadoEn, IpOrigen)
                    VALUES (%s, %s, NOW(), %s)
                    ON CONFLICT (IdUsuario) DO UPDATE SET
                        CompartirDiarioEspecialistas = EXCLUDED.CompartirDiarioEspecialistas,
                        ActualizadoEn = NOW(),
                        IpOrigen = EXCLUDED.IpOrigen
                    RETURNING ActualizadoEn
                    """,
                    (user_id, bool(compartir_diario), (ip_origen or "")[:64]),
                )
                ts = cursor.fetchone()[0]
            conn.commit()

        self.registrar_evento(
            tipo_evento="CONSENTIMIENTO_PRIVACIDAD",
            id_usuario=user_id,
            rol_usuario="Paciente",
            entidad="ConsentimientoPrivacidad",
            entidad_id=user_id,
            detalle={"compartirDiarioEspecialistas": bool(compartir_diario)},
            ip_origen=ip_origen,
        )

        return {
            "compartirDiario": bool(compartir_diario),
            "actualizadoEn": ts.isoformat() if ts else None,
            "configuradoExplicitamente": True,
        }
