-- =====================================================================
-- Migración: Integridad de Datos y Concurrencia (RNF-13, RNF-14, RNF-15)
-- Motor: PostgreSQL / Supabase
-- =====================================================================

-- RNF-15: Consistencia de zona horaria de sesión a Perú (UTC-5)
SET TIME ZONE 'America/Lima';

-- RNF-13: Índice único case-insensitive para correos de Usuario
-- Impide cuentas duplicadas incluso ante solicitudes concurrentes en el mismo milisegundo.
CREATE UNIQUE INDEX IF NOT EXISTS idx_usuario_correo_lower
ON Usuario (LOWER(Correo));

-- RNF-13: Índice único parcial para citas activas por doctor y fecha/hora
-- Impide doble reserva simultánea con el mismo especialista mientras la cita no esté Cancelada.
CREATE UNIQUE INDEX IF NOT EXISTS idx_cita_doctor_fecha_activa
ON Cita (DNIDoctor, FechaHoraCita)
WHERE COALESCE(Estado, 'Programada') <> 'Cancelada';

-- Protección complementaria: impide doble reserva simultánea para la misma paciente
CREATE UNIQUE INDEX IF NOT EXISTS idx_cita_paciente_fecha_activa
ON Cita (DNIPaciente, FechaHoraCita)
WHERE COALESCE(Estado, 'Programada') <> 'Cancelada';

-- Verificación rápida de índices creados:
-- SELECT indexname, indexdef
-- FROM pg_indexes
-- WHERE indexname IN (
--     'idx_usuario_correo_lower',
--     'idx_cita_doctor_fecha_activa',
--     'idx_cita_paciente_fecha_activa'
-- );
