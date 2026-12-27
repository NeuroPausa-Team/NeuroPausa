import threading
from typing import Any, Callable, Dict, List, Optional, Tuple
from werkzeug.security import generate_password_hash


class AdminService:
    """
    Servicio de Gestión Interna para el Rol Administrador (RF-80..RF-84):
    - RF-80: CRUD y activación/desactivación de especialistas + asignación de especialidades y sedes
    - RF-81: CRUD y activación/desactivación de sedes físicas (nombre, dirección, ciudad, activo)
    - RF-82: Métricas globales estrictamente anonimizadas (sin exponer identidades privadas)
    - RF-84: Cambio de rol de usuarios con registro en auditoría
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
                cursor.execute("ALTER TABLE Doctor ADD COLUMN IF NOT EXISTS Activo BOOLEAN NOT NULL DEFAULT TRUE")
                cursor.execute("ALTER TABLE Doctor ADD COLUMN IF NOT EXISTS IdSede INTEGER REFERENCES Sede(IdSede)")
                cursor.execute("ALTER TABLE Sede ADD COLUMN IF NOT EXISTS Activo BOOLEAN NOT NULL DEFAULT TRUE")
                cursor.execute("ALTER TABLE Sede ADD COLUMN IF NOT EXISTS Ciudad VARCHAR(120) DEFAULT 'Lima'")
                cursor.execute("ALTER TABLE Usuario ADD COLUMN IF NOT EXISTS Activo BOOLEAN NOT NULL DEFAULT TRUE")

                # Garantizar roles base en tabla Rol
                for nombre_rol, desc in (
                    ("Paciente", "Usuario paciente de la plataforma"),
                    ("Especialista", "Profesional de salud y especialista clínico"),
                    ("Administrador", "Administrador interno de la plataforma"),
                ):
                    cursor.execute("SELECT IdRol FROM Rol WHERE LOWER(NombreRol) = LOWER(%s)", (nombre_rol,))
                    if not cursor.fetchone():
                        cursor.execute(
                            "INSERT INTO Rol (NombreRol, Descripcion) VALUES (%s, %s)",
                            (nombre_rol, desc),
                        )

                conn.commit()
                self._esquema_listo = True
            finally:
                if own_conn:
                    cursor.close()
                    conn.close()

    def _obtener_id_rol(self, cursor, nombre_rol: str) -> Optional[int]:
        cursor.execute("SELECT IdRol FROM Rol WHERE LOWER(NombreRol) = LOWER(%s) LIMIT 1", (nombre_rol,))
        row = cursor.fetchone()
        return row[0] if row else None

    # ===========================================================
    # RF-80: GESTIÓN DE ESPECIALISTAS
    # ===========================================================

    def listar_especialidades(self) -> List[Dict[str, Any]]:
        with self._get_connection() as conn:
            with conn.cursor() as cursor:
                cursor.execute("SELECT IdEspecialidad, Nombre FROM EspecialidadMedica ORDER BY Nombre ASC")
                return [{"id": r[0], "nombre": r[1]} for r in cursor.fetchall()]

    def listar_especialistas(self) -> List[Dict[str, Any]]:
        with self._get_connection() as conn:
            with conn.cursor() as cursor:
                self.asegurar_esquema(conn, cursor)
                cursor.execute(
                    """
                    SELECT
                        d.DNIDoctor,
                        d.IdUsuario,
                        COALESCE(d.CMP, '') AS CMP,
                        d.Nombre,
                        d.Apellidos,
                        COALESCE(d.Telefono, '') AS Telefono,
                        COALESCE(d.Correo, u.Correo, '') AS Correo,
                        COALESCE(d.CentroAfiliado, '') AS CentroAfiliado,
                        d.IdSede,
                        COALESCE(s.NombreSede, '') AS NombreSede,
                        COALESCE(d.Activo, TRUE) AS Activo,
                        COALESCE(
                            (
                                SELECT json_agg(json_build_object('id', e.IdEspecialidad, 'nombre', e.Nombre) ORDER BY e.Nombre)
                                FROM DoctorEspecialidad de
                                JOIN EspecialidadMedica e ON e.IdEspecialidad = de.IdEspecialidad
                                WHERE de.DNIDoctor = d.DNIDoctor
                            ),
                            '[]'::json
                        ) AS Especialidades
                    FROM Doctor d
                    LEFT JOIN Usuario u ON u.IdUsuario = d.IdUsuario
                    LEFT JOIN Sede s ON s.IdSede = d.IdSede
                    ORDER BY COALESCE(d.Activo, TRUE) DESC, d.Nombre ASC, d.Apellidos ASC
                    """
                )
                filas = cursor.fetchall()

        return [
            {
                "dni": f[0],
                "idUsuario": f[1],
                "cmp": f[2],
                "nombre": f[3] or "",
                "apellidos": f[4] or "",
                "telefono": f[5],
                "correo": f[6],
                "centroAfiliado": f[7],
                "idSede": f[8],
                "nombreSede": f[9],
                "activo": bool(f[10]),
                "especialidades": f[11] or [],
            }
            for f in filas
        ]

    def crear_especialista(self, datos: Dict[str, Any]) -> Tuple[Optional[Dict[str, Any]], Optional[str], int]:
        dni = str(datos.get("dni") or "").strip()
        nombre = (datos.get("nombre") or "").strip()
        apellidos = (datos.get("apellidos") or "").strip()
        correo = (datos.get("correo") or "").strip().lower()
        password = datos.get("password") or ""
        cmp_cod = (datos.get("cmp") or "").strip()
        telefono = (datos.get("telefono") or "").strip()
        centro = (datos.get("centroAfiliado") or "").strip()
        id_sede = datos.get("idSede") or None
        especialidades_ids = datos.get("especialidades") or []

        if not dni or len(dni) != 8 or not dni.isdigit():
            return None, "El DNI del especialista debe tener 8 dígitos numéricos", 400
        if not nombre or not apellidos or not correo:
            return None, "Nombre, apellidos y correo son obligatorios", 400
        if len(password) < 8:
            return None, "La contraseña inicial debe tener al menos 8 caracteres", 400
        if not isinstance(especialidades_ids, list) or len(especialidades_ids) == 0:
            return None, "Asigna al menos una especialidad al especialista", 400

        with self._get_connection() as conn:
            with conn.cursor() as cursor:
                self.asegurar_esquema(conn, cursor)
                cursor.execute("SELECT 1 FROM Doctor WHERE DNIDoctor = %s", (dni,))
                if cursor.fetchone():
                    return None, "Ya existe un especialista registrado con ese DNI", 409

                cursor.execute("SELECT 1 FROM Usuario WHERE LOWER(Correo) = %s", (correo,))
                if cursor.fetchone():
                    return None, "Ya existe una cuenta registrada con ese correo electrónico", 409

                id_rol_esp = self._obtener_id_rol(cursor, "Especialista")
                if not id_rol_esp:
                    return None, "Rol Especialista no configurado", 500

                sede_nombre = centro
                if id_sede:
                    cursor.execute("SELECT NombreSede FROM Sede WHERE IdSede = %s", (int(id_sede),))
                    s_row = cursor.fetchone()
                    if not s_row:
                        return None, "La sede seleccionada no existe", 400
                    if not sede_nombre:
                        sede_nombre = s_row[0]

                password_hash = generate_password_hash(password)
                cursor.execute(
                    """
                    INSERT INTO Usuario (IdRol, Correo, PasswordHash, Nombre, Apellidos, OnboardingCompleto, Activo)
                    VALUES (%s, %s, %s, %s, %s, TRUE, TRUE)
                    RETURNING IdUsuario
                    """,
                    (id_rol_esp, correo, password_hash, nombre, apellidos),
                )
                id_usuario = cursor.fetchone()[0]

                cursor.execute(
                    """
                    INSERT INTO Doctor (DNIDoctor, IdUsuario, CMP, Nombre, Apellidos, Telefono, CentroAfiliado, Correo, IdSede, Activo)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, TRUE)
                    """,
                    (
                        dni,
                        id_usuario,
                        cmp_cod or None,
                        nombre,
                        apellidos,
                        telefono or None,
                        sede_nombre or None,
                        correo,
                        int(id_sede) if id_sede else None,
                    ),
                )

                for esp_id in {int(e) for e in especialidades_ids}:
                    cursor.execute(
                        "INSERT INTO DoctorEspecialidad (DNIDoctor, IdEspecialidad) VALUES (%s, %s) ON CONFLICT DO NOTHING",
                        (dni, esp_id),
                    )
            conn.commit()

        return {"dni": dni, "idUsuario": id_usuario, "nombre": f"{nombre} {apellidos}", "correo": correo}, None, 201

    def editar_especialista(self, dni: str, datos: Dict[str, Any]) -> Tuple[Optional[Dict[str, Any]], Optional[str], int]:
        dni_limpio = str(dni or "").strip()
        nombre = (datos.get("nombre") or "").strip()
        apellidos = (datos.get("apellidos") or "").strip()
        cmp_cod = (datos.get("cmp") or "").strip()
        telefono = (datos.get("telefono") or "").strip()
        correo = (datos.get("correo") or "").strip().lower()
        centro = (datos.get("centroAfiliado") or "").strip()
        id_sede = datos.get("idSede") or None
        especialidades_ids = datos.get("especialidades")

        if not nombre or not apellidos:
            return None, "Nombre y apellidos son obligatorios", 400

        with self._get_connection() as conn:
            with conn.cursor() as cursor:
                self.asegurar_esquema(conn, cursor)
                cursor.execute("SELECT IdUsuario FROM Doctor WHERE DNIDoctor = %s", (dni_limpio,))
                row = cursor.fetchone()
                if not row:
                    return None, "Especialista no encontrado", 404
                id_usuario = row[0]

                sede_nombre = centro
                if id_sede:
                    cursor.execute("SELECT NombreSede FROM Sede WHERE IdSede = %s", (int(id_sede),))
                    s_row = cursor.fetchone()
                    if not s_row:
                        return None, "La sede seleccionada no existe", 400
                    if not sede_nombre:
                        sede_nombre = s_row[0]

                cursor.execute(
                    """
                    UPDATE Doctor
                    SET Nombre = %s,
                        Apellidos = %s,
                        CMP = %s,
                        Telefono = %s,
                        CentroAfiliado = %s,
                        Correo = COALESCE(NULLIF(%s, ''), Correo),
                        IdSede = %s
                    WHERE DNIDoctor = %s
                    """,
                    (
                        nombre,
                        apellidos,
                        cmp_cod or None,
                        telefono or None,
                        sede_nombre or None,
                        correo,
                        int(id_sede) if id_sede else None,
                        dni_limpio,
                    ),
                )

                if id_usuario:
                    cursor.execute(
                        """
                        UPDATE Usuario
                        SET Nombre = %s,
                            Apellidos = %s,
                            Correo = COALESCE(NULLIF(%s, ''), Correo)
                        WHERE IdUsuario = %s
                        """,
                        (nombre, apellidos, correo, id_usuario),
                    )

                if isinstance(especialidades_ids, list) and len(especialidades_ids) > 0:
                    cursor.execute("DELETE FROM DoctorEspecialidad WHERE DNIDoctor = %s", (dni_limpio,))
                    for esp_id in {int(e) for e in especialidades_ids}:
                        cursor.execute(
                            "INSERT INTO DoctorEspecialidad (DNIDoctor, IdEspecialidad) VALUES (%s, %s) ON CONFLICT DO NOTHING",
                            (dni_limpio, esp_id),
                        )
            conn.commit()

        return {"dni": dni_limpio, "nombre": f"{nombre} {apellidos}"}, None, 200

    def cambiar_estado_especialista(self, dni: str, activo: bool) -> Tuple[Optional[Dict[str, Any]], Optional[str], int]:
        dni_limpio = str(dni or "").strip()
        with self._get_connection() as conn:
            with conn.cursor() as cursor:
                self.asegurar_esquema(conn, cursor)
                cursor.execute("SELECT IdUsuario, Nombre, Apellidos FROM Doctor WHERE DNIDoctor = %s", (dni_limpio,))
                row = cursor.fetchone()
                if not row:
                    return None, "Especialista no encontrado", 404
                id_usuario, nombre, apellidos = row

                cursor.execute("UPDATE Doctor SET Activo = %s WHERE DNIDoctor = %s", (bool(activo), dni_limpio))
                if id_usuario:
                    cursor.execute("UPDATE Usuario SET Activo = %s WHERE IdUsuario = %s", (bool(activo), id_usuario))
            conn.commit()

        return {
            "dni": dni_limpio,
            "nombre": f"{nombre or ''} {apellidos or ''}".strip(),
            "activo": bool(activo),
        }, None, 200

    # ===========================================================
    # RF-81: GESTIÓN DE SEDES FÍSICAS
    # ===========================================================

    def listar_sedes(self) -> List[Dict[str, Any]]:
        with self._get_connection() as conn:
            with conn.cursor() as cursor:
                self.asegurar_esquema(conn, cursor)
                cursor.execute(
                    """
                    SELECT IdSede, NombreSede, COALESCE(Direccion, ''), COALESCE(Ciudad, 'Lima'), COALESCE(Activo, TRUE)
                    FROM Sede
                    ORDER BY COALESCE(Activo, TRUE) DESC, NombreSede ASC
                    """
                )
                return [
                    {
                        "id": r[0],
                        "nombre": r[1],
                        "direccion": r[2],
                        "ciudad": r[3],
                        "activo": bool(r[4]),
                    }
                    for r in cursor.fetchall()
                ]

    def crear_sede(self, datos: Dict[str, Any]) -> Tuple[Optional[Dict[str, Any]], Optional[str], int]:
        nombre = (datos.get("nombre") or "").strip()
        direccion = (datos.get("direccion") or "").strip()
        ciudad = (datos.get("ciudad") or "Lima").strip()
        activo = bool(datos.get("activo", True))

        if not nombre or not direccion:
            return None, "Nombre y dirección de la sede son obligatorios", 400

        with self._get_connection() as conn:
            with conn.cursor() as cursor:
                self.asegurar_esquema(conn, cursor)
                cursor.execute(
                    """
                    INSERT INTO Sede (NombreSede, Direccion, Ciudad, Activo)
                    VALUES (%s, %s, %s, %s)
                    RETURNING IdSede
                    """,
                    (nombre, direccion, ciudad, activo),
                )
                id_sede = cursor.fetchone()[0]
            conn.commit()

        return {
            "id": id_sede,
            "nombre": nombre,
            "direccion": direccion,
            "ciudad": ciudad,
            "activo": activo,
        }, None, 201

    def editar_sede(self, id_sede: int, datos: Dict[str, Any]) -> Tuple[Optional[Dict[str, Any]], Optional[str], int]:
        nombre = (datos.get("nombre") or "").strip()
        direccion = (datos.get("direccion") or "").strip()
        ciudad = (datos.get("ciudad") or "Lima").strip()
        activo = datos.get("activo")

        if not nombre or not direccion:
            return None, "Nombre y dirección de la sede son obligatorios", 400

        with self._get_connection() as conn:
            with conn.cursor() as cursor:
                self.asegurar_esquema(conn, cursor)
                cursor.execute("SELECT Activo FROM Sede WHERE IdSede = %s", (id_sede,))
                row = cursor.fetchone()
                if not row:
                    return None, "Sede no encontrada", 404
                estado_final = bool(activo) if activo is not None else bool(row[0])

                cursor.execute(
                    """
                    UPDATE Sede
                    SET NombreSede = %s, Direccion = %s, Ciudad = %s, Activo = %s
                    WHERE IdSede = %s
                    """,
                    (nombre, direccion, ciudad, estado_final, id_sede),
                )
            conn.commit()

        return {
            "id": id_sede,
            "nombre": nombre,
            "direccion": direccion,
            "ciudad": ciudad,
            "activo": estado_final,
        }, None, 200

    def cambiar_estado_sede(self, id_sede: int, activo: bool) -> Tuple[Optional[Dict[str, Any]], Optional[str], int]:
        with self._get_connection() as conn:
            with conn.cursor() as cursor:
                self.asegurar_esquema(conn, cursor)
                cursor.execute(
                    "UPDATE Sede SET Activo = %s WHERE IdSede = %s RETURNING NombreSede",
                    (bool(activo), id_sede),
                )
                row = cursor.fetchone()
                if not row:
                    return None, "Sede no encontrada", 404
            conn.commit()

        return {"id": id_sede, "nombre": row[0], "activo": bool(activo)}, None, 200

    # ===========================================================
    # RF-82: MÉTRICAS GLOBALES ANONIMIZADAS (SIN PII)
    # ===========================================================

    def obtener_metricas_anonimizadas(self) -> Dict[str, Any]:
        """Devuelve agregados estadísticos anónimos sin exponer nombres, correos ni DNIs."""
        with self._get_connection() as conn:
            with conn.cursor() as cursor:
                self.asegurar_esquema(conn, cursor)

                cursor.execute(
                    """
                    SELECT
                        (SELECT COUNT(*) FROM Usuario u LEFT JOIN Rol r ON r.IdRol = u.IdRol
                         WHERE COALESCE(r.NombreRol, 'Paciente') = 'Paciente') AS total_pacientes,
                        (SELECT COUNT(*) FROM Doctor WHERE COALESCE(Activo, TRUE) = TRUE) AS especialistas_activos,
                        (SELECT COUNT(*) FROM Sede WHERE COALESCE(Activo, TRUE) = TRUE) AS sedes_activas,
                        (SELECT COUNT(*) FROM Cita) AS total_citas,
                        (SELECT COUNT(*) FROM DiarioSintoma) AS total_registros_diario
                    """
                )
                kpis = cursor.fetchone() or (0, 0, 0, 0, 0)

                # Citas agendadas por mes (últimos 6 meses)
                cursor.execute(
                    """
                    SELECT
                        TO_CHAR(DATE_TRUNC('month', FechaHoraCita), 'YYYY-MM') AS mes_key,
                        COUNT(*) AS total,
                        COUNT(*) FILTER (WHERE COALESCE(Estado, 'Programada') = 'Cancelada') AS canceladas
                    FROM Cita
                    WHERE FechaHoraCita >= DATE_TRUNC('month', NOW() AT TIME ZONE 'America/Lima') - INTERVAL '5 months'
                    GROUP BY mes_key
                    ORDER BY mes_key ASC
                    """
                )
                citas_por_mes = [
                    {
                        "mes": r[0],
                        "total": int(r[1] or 0),
                        "canceladas": int(r[2] or 0),
                    }
                    for r in cursor.fetchall()
                ]

                # Distribución por modalidad
                cursor.execute(
                    """
                    SELECT COALESCE(TipoCita, 'Presencial') AS modalidad, COUNT(*) AS total
                    FROM Cita
                    GROUP BY modalidad
                    ORDER BY total DESC
                    """
                )
                citas_por_modalidad = [
                    {"modalidad": r[0], "total": int(r[1] or 0)}
                    for r in cursor.fetchall()
                ]

                # Síntomas más frecuentes globalmente (anonimizado)
                cursor.execute(
                    """
                    SELECT c.NombreSintoma, COUNT(*) AS frecuencia
                    FROM DetalleDiarioSintoma dd
                    JOIN CatlogoSintoma c ON c.IdCatSintoma = dd.IdCatSintoma
                    GROUP BY c.NombreSintoma
                    ORDER BY frecuencia DESC, c.NombreSintoma ASC
                    LIMIT 10
                    """
                )
                filas_sintomas = cursor.fetchall()
                max_frec = max((int(r[1]) for r in filas_sintomas), default=1)
                sintomas_frecuentes = [
                    {
                        "nombre": r[0],
                        "frecuencia": int(r[1]),
                        "porcentajeRelativo": round((int(r[1]) / max_frec) * 100),
                    }
                    for r in filas_sintomas
                ]

        return {
            "anonimizado": True,
            "kpis": {
                "totalPacientes": int(kpis[0] or 0),
                "especialistasActivos": int(kpis[1] or 0),
                "sedesActivas": int(kpis[2] or 0),
                "totalCitas": int(kpis[3] or 0),
                "totalRegistrosDiario": int(kpis[4] or 0),
            },
            "citasPorMes": citas_por_mes,
            "citasPorModalidad": citas_por_modalidad,
            "sintomasFrecuentes": sintomas_frecuentes,
        }

    # ===========================================================
    # RF-84: CAMBIO DE ROL DE USUARIO (AUDITABLE)
    # ===========================================================

    def cambiar_rol_usuario(self, id_usuario: int, nuevo_rol: str) -> Tuple[Optional[Dict[str, Any]], Optional[str], int]:
        rol_limpio = (nuevo_rol or "").strip()
        mapa_roles = {
            "paciente": "Paciente",
            "especialista": "Especialista",
            "doctor": "Especialista",
            "administrador": "Administrador",
            "admin": "Administrador",
        }
        rol_objetivo = mapa_roles.get(rol_limpio.lower())
        if not rol_objetivo:
            return None, "Rol inválido. Usa Paciente, Especialista o Administrador", 400

        with self._get_connection() as conn:
            with conn.cursor() as cursor:
                self.asegurar_esquema(conn, cursor)
                cursor.execute(
                    """
                    SELECT u.Correo, COALESCE(r.NombreRol, 'Paciente')
                    FROM Usuario u
                    LEFT JOIN Rol r ON r.IdRol = u.IdRol
                    WHERE u.IdUsuario = %s
                    """,
                    (id_usuario,),
                )
                row = cursor.fetchone()
                if not row:
                    return None, "Usuario no encontrado", 404
                correo_obj, rol_anterior = row

                id_rol_nuevo = self._obtener_id_rol(cursor, rol_objetivo)
                if not id_rol_nuevo:
                    return None, "Rol destino no encontrado en catálogo", 500

                cursor.execute("UPDATE Usuario SET IdRol = %s WHERE IdUsuario = %s", (id_rol_nuevo, id_usuario))
            conn.commit()

        return {
            "idUsuario": id_usuario,
            "correo": correo_obj,
            "rolAnterior": rol_anterior,
            "rolNuevo": rol_objetivo,
        }, None, 200
