(function () {
    const API_URL = window.NeuroPausaConfig
        ? window.NeuroPausaConfig.API_URL
        : (window.NeuroPausaSession
            ? window.NeuroPausaSession.API_URL
            : ((['127.0.0.1', 'localhost', '::1', '[::1]'].includes(window.location.hostname))
                ? 'http://127.0.0.1:5000'
                : 'https://neuropausa-backend-v2.onrender.com'));

    const DIAS_SEMANA = ['Lunes', 'Martes', 'Miércoles', 'Jueves', 'Viernes', 'Sábado', 'Domingo'];

    const state = {
        perfil: null,
        vista: 'diaria',
        fechaBase: obtenerFechaHoyISO(),
        estadoFiltro: 'todas',
        citas: [],
        horarios: [],
        bloqueos: [],
        sedes: [],
        pacientes: [],
    };

    function obtenerFechaHoyISO() {
        const ahora = new Date();
        const y = ahora.getFullYear();
        const m = String(ahora.getMonth() + 1).padStart(2, '0');
        const d = String(ahora.getDate()).padStart(2, '0');
        return `${y}-${m}-${d}`;
    }

    function escaparHtml(texto) {
        return String(texto ?? '')
            .replace(/&/g, '&amp;')
            .replace(/</g, '&lt;')
            .replace(/>/g, '&gt;')
            .replace(/"/g, '&quot;')
            .replace(/'/g, '&#39;');
    }

    function mostrarToast(mensaje, tipo = 'ok') {
        const el = document.getElementById('toast-global');
        if (!el) return;
        el.textContent = mensaje;
        el.className = `toast-global ${tipo}`;
        el.hidden = false;
        clearTimeout(mostrarToast._timer);
        mostrarToast._timer = setTimeout(() => {
            el.hidden = true;
        }, 4500);
    }

    function formatearFechaLarga(isoDate) {
        if (!isoDate) return '';
        const [y, m, d] = isoDate.split('-').map(Number);
        const dt = new Date(y, m - 1, d);
        return dt.toLocaleDateString('es-PE', {
            weekday: 'long',
            day: 'numeric',
            month: 'long',
            year: 'numeric',
        });
    }

    function sumarDiasISO(isoDate, delta) {
        const [y, m, d] = isoDate.split('-').map(Number);
        const dt = new Date(y, m - 1, d);
        dt.setDate(dt.getDate() + delta);
        return `${dt.getFullYear()}-${String(dt.getMonth() + 1).padStart(2, '0')}-${String(dt.getDate()).padStart(2, '0')}`;
    }

    function generarOpcionesHoras() {
        const opciones = [];
        for (let h = 6; h <= 22; h++) {
            for (const min of [0, 30]) {
                if (h === 22 && min === 30) continue;
                opciones.push(`${String(h).padStart(2, '0')}:${String(min).padStart(2, '0')}`);
            }
        }
        return opciones;
    }

    const OPCIONES_HORA = generarOpcionesHoras();

    // =====================================================
    // NAVEGACIÓN Y MODALES
    // =====================================================

    function cambiarSeccion(nombre) {
        document.querySelectorAll('.menu-item[data-seccion]').forEach((btn) => {
            const activa = btn.dataset.seccion === nombre;
            btn.classList.toggle('active', activa);
            btn.setAttribute('aria-selected', String(activa));
        });
        document.querySelectorAll('.panel-seccion').forEach((sec) => {
            const visible = sec.id === `seccion-${nombre}`;
            sec.hidden = !visible;
            sec.classList.toggle('active', visible);
        });
        document.getElementById('sidebar')?.classList.remove('abierto');
        document.documentElement.classList.remove('sidebar-open');
        document.body.classList.remove('sidebar-open');

        if (nombre === 'disponibilidad') {
            cargarDisponibilidad();
        } else if (nombre === 'pacientes') {
            cargarPacientes();
        } else if (nombre === 'agenda') {
            cargarAgenda();
        }
    }

    function abrirModal(id) {
        const el = document.getElementById(id);
        if (el) el.hidden = false;
    }

    function cerrarModal(id) {
        const el = document.getElementById(id);
        if (el) el.hidden = true;
    }

    // =====================================================
    // PERFIL DOCTOR (RF-73)
    // =====================================================

    async function cargarPerfilDoctor() {
        const res = await fetch(`${API_URL}/api/doctor/perfil`, { credentials: 'include' });
        if (!window.NeuroPausaSession.manejarRespuestaDoctor(res)) {
            return false;
        }
        const data = await res.json();
        state.perfil = data;

        const nombreCompleto = `${data.nombre || ''} ${data.apellidos || ''}`.trim() || 'Especialista';
        const iniciales = ((data.nombre || 'D')[0] + (data.apellidos || 'R')[0]).toUpperCase();

        document.getElementById('doc-avatar').textContent = iniciales;
        document.getElementById('doc-nombre-sidebar').textContent = nombreCompleto;
        document.getElementById('doc-especialidad-sidebar').textContent = data.especialidad || 'Especialista';
        document.getElementById('doc-titulo').textContent = `Bienvenido/a, ${nombreCompleto}`;
        document.getElementById('doc-fecha-hoy').textContent = formatearFechaLarga(obtenerFechaHoyISO());
        return true;
    }

    // =====================================================
    // AGENDA DIARIA Y SEMANAL (RF-74, RF-76, RF-79)
    // =====================================================

    async function cargarAgenda() {
        const cont = document.getElementById('agenda-contenedor');
        cont.innerHTML = '<div class="empty-state">Cargando citas...</div>';

        const params = new URLSearchParams({
            vista: state.vista,
            fecha: state.fechaBase,
        });
        if (state.estadoFiltro && state.estadoFiltro !== 'todas') {
            params.set('estado', state.estadoFiltro);
        }

        try {
            const res = await fetch(`${API_URL}/api/doctor/agenda?${params.toString()}`, {
                credentials: 'include',
            });
            if (!window.NeuroPausaSession.manejarRespuestaDoctor(res)) return;

            const data = await res.json();
            state.citas = data.citas || [];

            const resumen = data.resumen || {};
            document.getElementById('kpi-total').textContent = resumen.total ?? 0;
            document.getElementById('kpi-confirmadas').textContent = resumen.confirmadas ?? 0;
            document.getElementById('kpi-realizadas').textContent = resumen.realizadas ?? 0;
            document.getElementById('kpi-canceladas').textContent =
                (resumen.canceladas ?? 0) + (resumen.noAsistio ?? 0);

            const rangoEl = document.getElementById('agenda-rango-label');
            if (state.vista === 'semanal') {
                rangoEl.textContent = `Semana del ${formatearFechaLarga(data.fechaInicio)} al ${formatearFechaLarga(data.fechaFin)}`;
            } else {
                rangoEl.textContent = `Agenda del ${formatearFechaLarga(data.fechaInicio)}`;
            }

            renderizarAgenda(state.citas);
        } catch (err) {
            console.error('Error al cargar agenda:', err);
            cont.innerHTML = '<div class="empty-state">No se pudo cargar la agenda. Intenta nuevamente.</div>';
        }
    }

    function claseEstado(estado) {
        const norm = (estado || '').toLowerCase();
        if (norm === 'realizada') return { card: 'cita-card--realizada', pill: 'pill--realizada' };
        if (norm === 'cancelada') return { card: 'cita-card--cancelada', pill: 'pill--cancelada' };
        if (norm === 'no asistió' || norm === 'no asistio') return { card: 'cita-card--no-asistio', pill: 'pill--no-asistio' };
        return { card: '', pill: 'pill--confirmada' };
    }

    function renderizarTarjetaCita(c) {
        const cls = claseEstado(c.estado);
        const modPill = c.modalidad === 'Virtual' ? 'pill--virtual' : 'pill--presencial';
        const detalleLugar = c.modalidad === 'Virtual'
            ? (c.enlaceVirtual
                ? `Enlace: <a href="${escaparHtml(c.enlaceVirtual)}" target="_blank" rel="noopener">${escaparHtml(c.enlaceVirtual)}</a>`
                : 'Enlace de videollamada pendiente de configurar')
            : `Sede: ${escaparHtml(c.sede || 'Sede NeuroPausa')}${c.direccionSede ? ` — ${escaparHtml(c.direccionSede)}` : ''}`;

        const notasHtml = c.notasClinicas
            ? `<div class="cita-notas-preview"><strong>Notas clínicas:</strong> ${escaparHtml(c.notasClinicas)}</div>`
            : '';

        const btnSeguimiento = c.puedeRegistrarSeguimiento
            ? `<button type="button" class="btn-primario btn-abrir-seguimiento" data-id="${c.idCita}">Seguimiento / Notas</button>`
            : '';

        const btnEnlace = c.puedeEditarEnlace
            ? `<button type="button" class="btn-secundario btn-abrir-enlace" data-id="${c.idCita}">Enlace Meet / Zoom</button>`
            : '';

        const btnDiario = c.puedeVerDiario
            ? `<button type="button" class="btn-secundario btn-ver-diario" data-dni="${escaparHtml(c.dniPaciente)}" data-nombre="${escaparHtml(c.pacienteNombre)}">Ver Diario</button>`
            : `<button type="button" class="btn-secundario" disabled title="Requiere cita activa y consentimiento de privacidad de la paciente">Diario privado</button>`;

        return `
            <article class="cita-card ${cls.card}">
                <div class="cita-hora-col">
                    <strong>${escaparHtml(c.hora)}</strong>
                    <span>${escaparHtml(c.codigoReserva)}</span>
                </div>
                <div class="cita-info">
                    <div class="cita-top-badges">
                        <span class="cita-paciente">${escaparHtml(c.pacienteNombre)}</span>
                        <span class="pill ${cls.pill}">${escaparHtml(c.estado)}</span>
                        <span class="pill ${modPill}">${escaparHtml(c.modalidad)}</span>
                    </div>
                    <p class="cita-detalles">
                        Etapa: <strong>${escaparHtml(c.pacienteEtapa)}</strong>
                        ${c.pacienteTelefono ? ` · Tel: ${escaparHtml(c.pacienteTelefono)}` : ''}
                    </p>
                    <p class="cita-detalles">${detalleLugar}</p>
                    ${notasHtml}
                </div>
                <div class="cita-acciones">
                    ${btnSeguimiento}
                    ${btnEnlace}
                    ${btnDiario}
                </div>
            </article>
        `;
    }

    function renderizarAgenda(citas) {
        const cont = document.getElementById('agenda-contenedor');
        if (!citas.length) {
            cont.innerHTML = '<div class="empty-state">No hay citas registradas para este periodo con el filtro seleccionado.</div>';
            return;
        }

        const porFecha = new Map();
        for (const c of citas) {
            const key = c.fecha || 'Sin fecha';
            if (!porFecha.has(key)) porFecha.set(key, []);
            porFecha.get(key).push(c);
        }

        let html = '';
        for (const [fecha, lista] of porFecha.entries()) {
            html += `<div class="agenda-dia-grupo">`;
            if (state.vista === 'semanal') {
                html += `<h3 class="agenda-dia-titulo">${escaparHtml(formatearFechaLarga(fecha))} (${lista.length})</h3>`;
            }
            html += lista.map(renderizarTarjetaCita).join('');
            html += `</div>`;
        }
        cont.innerHTML = html;

        cont.querySelectorAll('.btn-abrir-seguimiento').forEach((btn) => {
            btn.addEventListener('click', () => abrirModalSeguimiento(Number(btn.dataset.id)));
        });
        cont.querySelectorAll('.btn-abrir-enlace').forEach((btn) => {
            btn.addEventListener('click', () => abrirModalEnlace(Number(btn.dataset.id)));
        });
        cont.querySelectorAll('.btn-ver-diario').forEach((btn) => {
            btn.addEventListener('click', () => abrirModalDiario(btn.dataset.dni, btn.dataset.nombre));
        });
    }

    // =====================================================
    // RF-76: SEGUIMIENTO Y NOTAS CLÍNICAS
    // =====================================================

    function abrirModalSeguimiento(idCita) {
        const cita = state.citas.find((c) => c.idCita === idCita);
        if (!cita) return;
        document.getElementById('seg-id-cita').value = String(cita.idCita);
        document.getElementById('modal-seg-sub').textContent =
            `${cita.pacienteNombre} · ${cita.fecha} ${cita.hora} (${cita.modalidad})`;
        document.getElementById('seg-estado').value =
            cita.estado === 'No asistió' ? 'No asistió' : 'Realizada';
        const notasEl = document.getElementById('seg-notas');
        notasEl.value = cita.notasClinicas || '';
        document.getElementById('seg-notas-count').textContent = String(notasEl.value.length);
        abrirModal('modal-seguimiento');
    }

    async function guardarSeguimiento(event) {
        event.preventDefault();
        const idCita = document.getElementById('seg-id-cita').value;
        const estado = document.getElementById('seg-estado').value;
        const notasClinicas = document.getElementById('seg-notas').value;

        try {
            const res = await fetch(`${API_URL}/api/doctor/citas/${idCita}/seguimiento`, {
                method: 'PUT',
                headers: { 'Content-Type': 'application/json' },
                credentials: 'include',
                body: JSON.stringify({ estado, notasClinicas }),
            });
            const data = await res.json();
            if (!res.ok) {
                mostrarToast(data.error || 'No se pudo guardar el seguimiento.', 'err');
                return;
            }
            cerrarModal('modal-seguimiento');
            mostrarToast(data.mensaje || 'Seguimiento guardado correctamente.', 'ok');
            cargarAgenda();
        } catch (err) {
            mostrarToast('Error de conexión al guardar seguimiento.', 'err');
        }
    }

    // =====================================================
    // RF-79: ENLACE DE VIDEOLLAMADA (GOOGLE MEET / ZOOM)
    // =====================================================

    function abrirModalEnlace(idCita) {
        const cita = state.citas.find((c) => c.idCita === idCita);
        if (!cita) return;
        document.getElementById('enlace-id-cita').value = String(cita.idCita);
        document.getElementById('modal-enlace-sub').textContent =
            `Cita virtual con ${cita.pacienteNombre} · ${cita.fecha} ${cita.hora}`;
        document.getElementById('enlace-url').value = cita.enlaceVirtual || '';
        abrirModal('modal-enlace');
    }

    async function guardarEnlaceVirtual(event) {
        event.preventDefault();
        const idCita = document.getElementById('enlace-id-cita').value;
        const enlaceVirtual = document.getElementById('enlace-url').value.trim();

        try {
            const res = await fetch(`${API_URL}/api/doctor/citas/${idCita}/enlace-virtual`, {
                method: 'PUT',
                headers: { 'Content-Type': 'application/json' },
                credentials: 'include',
                body: JSON.stringify({ enlaceVirtual }),
            });
            const data = await res.json();
            if (!res.ok) {
                mostrarToast(data.error || 'No se pudo actualizar el enlace.', 'err');
                return;
            }
            cerrarModal('modal-enlace');
            mostrarToast(data.mensaje || 'Enlace actualizado correctamente.', 'ok');
            cargarAgenda();
        } catch (err) {
            mostrarToast('Error de conexión al guardar el enlace.', 'err');
        }
    }

    // =====================================================
    // RF-75: DISPONIBILIDAD POR SEDE Y BLOQUEOS
    // =====================================================

    async function cargarDisponibilidad() {
        try {
            const res = await fetch(`${API_URL}/api/doctor/disponibilidad`, { credentials: 'include' });
            if (!window.NeuroPausaSession.manejarRespuestaDoctor(res)) return;
            const data = await res.json();
            state.horarios = data.horarios || [];
            state.bloqueos = data.bloqueos || [];
            state.sedes = data.sedes || [];
            renderizarEditorHorarios();
            renderizarBloqueos();
        } catch (err) {
            mostrarToast('No se pudo cargar tu disponibilidad.', 'err');
        }
    }

    function renderizarEditorHorarios() {
        const cont = document.getElementById('lista-horarios-editor');
        if (!state.horarios.length) {
            cont.innerHTML = '<div class="empty-state">Aún no has configurado horarios personalizados. Se usan los horarios generales hasta que agregues franjas aquí.</div>';
            return;
        }

        cont.innerHTML = state.horarios.map((h, idx) => {
            const diasOpts = DIAS_SEMANA.map((d, i) =>
                `<option value="${i}" ${Number(h.diaSemana) === i ? 'selected' : ''}>${d}</option>`
            ).join('');

            const sedesOpts = [
                '<option value="">Seleccionar sede...</option>',
                ...state.sedes.map((s) =>
                    `<option value="${s.id}" ${Number(h.idSede) === Number(s.id) ? 'selected' : ''}>${escaparHtml(s.nombre)}</option>`
                ),
            ].join('');

            const iniOpts = OPCIONES_HORA.map((hh) =>
                `<option value="${hh}" ${h.horaInicio === hh ? 'selected' : ''}>${hh}</option>`
            ).join('');
            const finOpts = OPCIONES_HORA.map((hh) =>
                `<option value="${hh}" ${h.horaFin === hh ? 'selected' : ''}>${hh}</option>`
            ).join('');

            const esVirtual = h.modalidad === 'Virtual';

            return `
                <div class="franja-row" data-idx="${idx}">
                    <select class="franja-dia" aria-label="Día">${diasOpts}</select>
                    <select class="franja-mod" aria-label="Modalidad">
                        <option value="Presencial" ${!esVirtual ? 'selected' : ''}>Presencial</option>
                        <option value="Virtual" ${esVirtual ? 'selected' : ''}>Virtual</option>
                    </select>
                    <select class="franja-sede" aria-label="Sede" ${esVirtual ? 'disabled' : ''}>
                        ${esVirtual ? '<option value="">Atención en línea</option>' : sedesOpts}
                    </select>
                    <select class="franja-ini" aria-label="Hora inicio">${iniOpts}</select>
                    <select class="franja-fin" aria-label="Hora fin">${finOpts}</select>
                    <button type="button" class="btn-peligro-sm btn-quitar-franja" data-idx="${idx}" aria-label="Eliminar franja">✕</button>
                </div>
            `;
        }).join('');

        cont.querySelectorAll('.franja-row').forEach((row) => {
            const idx = Number(row.dataset.idx);
            row.querySelector('.franja-dia').addEventListener('change', (e) => {
                state.horarios[idx].diaSemana = Number(e.target.value);
            });
            row.querySelector('.franja-mod').addEventListener('change', (e) => {
                state.horarios[idx].modalidad = e.target.value;
                if (e.target.value === 'Virtual') {
                    state.horarios[idx].idSede = null;
                } else if (!state.horarios[idx].idSede && state.sedes.length) {
                    state.horarios[idx].idSede = state.sedes[0].id;
                }
                renderizarEditorHorarios();
            });
            row.querySelector('.franja-sede').addEventListener('change', (e) => {
                state.horarios[idx].idSede = e.target.value ? Number(e.target.value) : null;
            });
            row.querySelector('.franja-ini').addEventListener('change', (e) => {
                state.horarios[idx].horaInicio = e.target.value;
            });
            row.querySelector('.franja-fin').addEventListener('change', (e) => {
                state.horarios[idx].horaFin = e.target.value;
            });
            row.querySelector('.btn-quitar-franja').addEventListener('click', () => {
                state.horarios.splice(idx, 1);
                renderizarEditorHorarios();
            });
        });
    }

    async function guardarHorarios() {
        try {
            const res = await fetch(`${API_URL}/api/doctor/disponibilidad`, {
                method: 'PUT',
                headers: { 'Content-Type': 'application/json' },
                credentials: 'include',
                body: JSON.stringify({ horarios: state.horarios }),
            });
            const data = await res.json();
            if (!res.ok) {
                mostrarToast(data.error || 'No se pudieron guardar los horarios.', 'err');
                return;
            }
            state.horarios = data.horarios || [];
            renderizarEditorHorarios();
            mostrarToast(data.mensaje || 'Horarios guardados correctamente.', 'ok');
        } catch (err) {
            mostrarToast('Error de conexión al guardar horarios.', 'err');
        }
    }

    function renderizarBloqueos() {
        const cont = document.getElementById('lista-bloqueos');
        if (!state.bloqueos.length) {
            cont.innerHTML = '<div class="empty-state">No tienes días bloqueados registrados.</div>';
            return;
        }
        cont.innerHTML = state.bloqueos.map((b) => `
            <div class="bloqueo-item">
                <div>
                    <strong>${escaparHtml(b.tipo)}: ${escaparHtml(b.fechaInicio)}${b.fechaFin !== b.fechaInicio ? ` al ${escaparHtml(b.fechaFin)}` : ''}</strong>
                    <span>${escaparHtml(b.motivo || 'Sin motivo adicional')}</span>
                </div>
                <button type="button" class="btn-peligro-sm btn-del-bloqueo" data-id="${b.idBloqueo}">Eliminar</button>
            </div>
        `).join('');

        cont.querySelectorAll('.btn-del-bloqueo').forEach((btn) => {
            btn.addEventListener('click', () => eliminarBloqueo(Number(btn.dataset.id)));
        });
    }

    async function crearBloqueo(event) {
        event.preventDefault();
        const payload = {
            fechaInicio: document.getElementById('bloq-inicio').value,
            fechaFin: document.getElementById('bloq-fin').value,
            tipo: document.getElementById('bloq-tipo').value,
            motivo: document.getElementById('bloq-motivo').value.trim(),
        };
        try {
            const res = await fetch(`${API_URL}/api/doctor/bloqueos`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                credentials: 'include',
                body: JSON.stringify(payload),
            });
            const data = await res.json();
            if (!res.ok) {
                mostrarToast(data.error || 'No se pudo registrar el bloqueo.', 'err');
                return;
            }
            document.getElementById('form-nuevo-bloqueo').reset();
            mostrarToast(data.mensaje || 'Bloqueo registrado.', 'ok');
            cargarDisponibilidad();
        } catch (err) {
            mostrarToast('Error de conexión al registrar bloqueo.', 'err');
        }
    }

    async function eliminarBloqueo(idBloqueo) {
        try {
            const res = await fetch(`${API_URL}/api/doctor/bloqueos/${idBloqueo}`, {
                method: 'DELETE',
                credentials: 'include',
            });
            const data = await res.json();
            if (!res.ok) {
                mostrarToast(data.error || 'No se pudo eliminar el bloqueo.', 'err');
                return;
            }
            mostrarToast('Bloqueo eliminado.', 'ok');
            cargarDisponibilidad();
        } catch (err) {
            mostrarToast('Error de conexión al eliminar bloqueo.', 'err');
        }
    }

    // =====================================================
    // RF-77: PACIENTES Y HISTORIAL RESUMIDO DEL DIARIO
    // =====================================================

    async function cargarPacientes() {
        const cont = document.getElementById('lista-pacientes');
        cont.innerHTML = '<div class="empty-state">Cargando pacientes...</div>';
        try {
            const res = await fetch(`${API_URL}/api/doctor/pacientes`, { credentials: 'include' });
            if (!window.NeuroPausaSession.manejarRespuestaDoctor(res)) return;
            const data = await res.json();
            state.pacientes = data.pacientes || [];

            if (!state.pacientes.length) {
                cont.innerHTML = '<div class="empty-state">Aún no tienes pacientes registradas en tu agenda.</div>';
                return;
            }

            cont.innerHTML = state.pacientes.map((p) => {
                const badgeActiva = p.tieneCitaActiva
                    ? '<span class="pill pill--confirmada">Cita activa</span>'
                    : '<span class="pill pill--privado">Sin cita activa</span>';
                const badgeConsent = p.consentimientoDiario
                    ? '<span class="pill pill--presencial">Diario autorizado</span>'
                    : '<span class="pill pill--privado">Sin consentimiento</span>';

                return `
                    <article class="paciente-card">
                        <h3>${escaparHtml(p.nombre)}</h3>
                        <div class="cita-top-badges">${badgeActiva} ${badgeConsent}</div>
                        <p class="paciente-meta">Etapa: <strong>${escaparHtml(p.etapa)}</strong> · Total citas: ${p.totalCitas}</p>
                        ${p.telefono ? `<p class="paciente-meta">Teléfono: ${escaparHtml(p.telefono)}</p>` : ''}
                        <button type="button" class="btn-secundario btn-ver-diario-pac"
                            data-dni="${escaparHtml(p.dniPaciente)}"
                            data-nombre="${escaparHtml(p.nombre)}"
                            ${p.puedeVerDiario ? '' : 'disabled'}>
                            ${p.puedeVerDiario ? 'Ver resumen del Diario' : 'Diario restringido por privacidad'}
                        </button>
                    </article>
                `;
            }).join('');

            cont.querySelectorAll('.btn-ver-diario-pac:not([disabled])').forEach((btn) => {
                btn.addEventListener('click', () => abrirModalDiario(btn.dataset.dni, btn.dataset.nombre));
            });
        } catch (err) {
            cont.innerHTML = '<div class="empty-state">Error al cargar pacientes.</div>';
        }
    }

    async function abrirModalDiario(dniPaciente, nombrePaciente) {
        document.getElementById('modal-diario-sub').textContent =
            `Paciente: ${nombrePaciente} · Últimos 30 días (acceso autorizado por cita activa y consentimiento)`;
        const body = document.getElementById('modal-diario-body');
        body.innerHTML = '<div class="empty-state">Cargando resumen del Diario...</div>';
        abrirModal('modal-diario');

        try {
            const res = await fetch(`${API_URL}/api/doctor/pacientes/${encodeURIComponent(dniPaciente)}/historial-diario?dias=30`, {
                credentials: 'include',
            });
            const data = await res.json();
            if (!res.ok) {
                body.innerHTML = `<div class="empty-state">${escaparHtml(data.error || 'No tienes permiso para ver este Diario.')}</div>`;
                return;
            }

            const r = data.resumen || {};
            const chips = (data.sintomasFrecuentes || []).map((s) =>
                `<span class="sintoma-chip">${escaparHtml(s.nombre)} · ${s.frecuencia}x (intensidad ${s.intensidadPromedio}/5)</span>`
            ).join('') || '<span class="texto-ayuda">Sin síntomas registrados en este periodo.</span>';

            const entradas = (data.entradasRecientes || []).map((e) => {
                const sintomasTxt = (e.sintomas || []).map((s) => `${escaparHtml(s.nombre)} (${s.intensidad}/5)`).join(', ') || 'Sin síntomas marcados';
                return `
                    <div class="diario-entrada">
                        <strong>${escaparHtml((e.fecha || '').slice(0, 10))}</strong>
                        ${e.estadoAnimo ? ` · Ánimo: ${escaparHtml(e.estadoAnimo)}` : ''}
                        ${e.horasSueno != null ? ` · Sueño: ${e.horasSueno} h` : ''}
                        ${e.nivelEnergia != null ? ` · Energía: ${e.nivelEnergia}/5` : ''}
                        <div style="margin-top:4px;color:#4a5a50;">Síntomas: ${sintomasTxt}</div>
                    </div>
                `;
            }).join('') || '<div class="empty-state">Sin entradas recientes en el Diario.</div>';

            body.innerHTML = `
                <div class="diario-resumen-kpis">
                    <div class="diario-kpi"><span>Registros (30d)</span><strong>${r.totalRegistros ?? 0}</strong></div>
                    <div class="diario-kpi"><span>Racha actual</span><strong>${r.racha ?? 0} d</strong></div>
                    <div class="diario-kpi"><span>Sueño promedio</span><strong>${r.promedioSueno != null ? `${r.promedioSueno} h` : '—'}</strong></div>
                    <div class="diario-kpi"><span>Energía promedio</span><strong>${r.promedioEnergia != null ? `${r.promedioEnergia}/5` : '—'}</strong></div>
                </div>
                <h3 class="subtitulo-bloque">Síntomas más frecuentes</h3>
                <div class="sintoma-chip-list">${chips}</div>
                <h3 class="subtitulo-bloque">Entradas recientes resumidas</h3>
                ${entradas}
            `;
        } catch (err) {
            body.innerHTML = '<div class="empty-state">Error de conexión al consultar el Diario.</div>';
        }
    }

    // =====================================================
    // EVENTOS E INICIALIZACIÓN
    // =====================================================

    function enlazarEventos() {
        document.getElementById('menuToggle')?.addEventListener('click', () => {
            const sidebar = document.getElementById('sidebar');
            if (!sidebar) return;
            const abierto = sidebar.classList.toggle('abierto');
            document.documentElement.classList.toggle('sidebar-open', abierto);
            document.body.classList.toggle('sidebar-open', abierto);
        });

        document.querySelectorAll('.menu-item[data-seccion]').forEach((btn) => {
            btn.addEventListener('click', () => cambiarSeccion(btn.dataset.seccion));
        });

        document.getElementById('btn-logout')?.addEventListener('click', () => {
            window.NeuroPausaSession.cerrarSesion();
        });

        document.getElementById('btn-vista-diaria')?.addEventListener('click', () => {
            state.vista = 'diaria';
            document.getElementById('btn-vista-diaria').classList.add('active');
            document.getElementById('btn-vista-semanal').classList.remove('active');
            cargarAgenda();
        });

        document.getElementById('btn-vista-semanal')?.addEventListener('click', () => {
            state.vista = 'semanal';
            document.getElementById('btn-vista-semanal').classList.add('active');
            document.getElementById('btn-vista-diaria').classList.remove('active');
            cargarAgenda();
        });

        const inputFecha = document.getElementById('input-fecha-agenda');
        inputFecha.value = state.fechaBase;
        inputFecha.addEventListener('change', (e) => {
            if (e.target.value) {
                state.fechaBase = e.target.value;
                cargarAgenda();
            }
        });

        document.getElementById('btn-fecha-anterior')?.addEventListener('click', () => {
            state.fechaBase = sumarDiasISO(state.fechaBase, state.vista === 'semanal' ? -7 : -1);
            inputFecha.value = state.fechaBase;
            cargarAgenda();
        });

        document.getElementById('btn-fecha-siguiente')?.addEventListener('click', () => {
            state.fechaBase = sumarDiasISO(state.fechaBase, state.vista === 'semanal' ? 7 : 1);
            inputFecha.value = state.fechaBase;
            cargarAgenda();
        });

        document.getElementById('btn-fecha-hoy')?.addEventListener('click', () => {
            state.fechaBase = obtenerFechaHoyISO();
            inputFecha.value = state.fechaBase;
            cargarAgenda();
        });

        document.getElementById('select-filtro-estado')?.addEventListener('change', (e) => {
            state.estadoFiltro = e.target.value;
            cargarAgenda();
        });

        document.getElementById('btn-agregar-franja')?.addEventListener('click', () => {
            state.horarios.push({
                diaSemana: 0,
                modalidad: 'Presencial',
                idSede: state.sedes.length ? state.sedes[0].id : null,
                horaInicio: '09:00',
                horaFin: '13:00',
                activo: true,
            });
            renderizarEditorHorarios();
        });

        document.getElementById('btn-guardar-horarios')?.addEventListener('click', guardarHorarios);
        document.getElementById('form-nuevo-bloqueo')?.addEventListener('submit', crearBloqueo);
        document.getElementById('form-seguimiento')?.addEventListener('submit', guardarSeguimiento);
        document.getElementById('form-enlace')?.addEventListener('submit', guardarEnlaceVirtual);

        document.getElementById('seg-notas')?.addEventListener('input', (e) => {
            document.getElementById('seg-notas-count').textContent = String(e.target.value.length);
        });

        document.querySelectorAll('[data-cerrar-modal]').forEach((btn) => {
            btn.addEventListener('click', () => cerrarModal(btn.dataset.cerrarModal));
        });
    }

    async function init() {
        enlazarEventos();
        try {
            const ok = await cargarPerfilDoctor();
            if (ok) {
                await cargarAgenda();
            }
        } catch (err) {
            console.error('Error al inicializar Panel Médico:', err);
            window.NeuroPausaSession.manejarErrorRedAuth();
        }
    }

    document.addEventListener('DOMContentLoaded', init);
})();
