(function () {
    const API_URL = window.NeuroPausaConfig
        ? window.NeuroPausaConfig.API_URL
        : (window.NeuroPausaSession
            ? window.NeuroPausaSession.API_URL
            : ((['127.0.0.1', 'localhost', '::1', '[::1]'].includes(window.location.hostname))
                ? 'http://127.0.0.1:5000'
                : 'https://neuropausa-backend-v2.onrender.com'));

    const TITULOS_TAB = {
        metricas: 'Métricas globales anonimizadas',
        especialistas: 'Gestión de especialistas',
        sedes: 'Sedes físicas de atención',
        auditoria: 'Auditoría de eventos y correos Brevo',
    };

    let tabActual = 'metricas';
    let cacheEspecialidades = [];
    let cacheSedes = [];
    let cacheEspecialistas = [];

    function esc(str) {
        return String(str ?? '')
            .replace(/&/g, '&amp;')
            .replace(/</g, '&lt;')
            .replace(/>/g, '&gt;')
            .replace(/"/g, '&quot;');
    }

    function fmtFecha(iso) {
        if (!iso) return '—';
        const d = window.NeuroPausaConfig
            ? window.NeuroPausaConfig.parsearFechaSegura(iso)
            : new Date(String(iso).replace(' ', 'T'));
        if (!d || isNaN(d)) return esc(iso);
        return d.toLocaleString('es-PE', {
            day: '2-digit',
            month: 'short',
            year: 'numeric',
            hour: '2-digit',
            minute: '2-digit',
        });
    }

    function mostrarToast(msg, tipo = 'ok') {
        const el = document.getElementById('admin-toast');
        if (!el) return;
        el.textContent = msg;
        el.className = `admin-toast ${tipo}`;
        setTimeout(() => {
            el.className = 'admin-toast';
        }, 4500);
    }

    async function apiAdmin(path, options = {}) {
        const res = await fetch(`${API_URL}${path}`, {
            credentials: 'include',
            headers: { 'Content-Type': 'application/json', ...(options.headers || {}) },
            ...options,
        });
        if (res.status === 401) {
            NeuroPausaSession.redirigirALogin();
            return null;
        }
        if (res.status === 403) {
            mostrarToast('Acceso restringido: esta sección es exclusiva para administradores.', 'err');
            setTimeout(() => { window.location.href = 'dashboard.html'; }, 1800);
            return null;
        }
        NeuroPausaSession.marcarSesionActiva();
        return res;
    }

    // ===========================================================
    // TAB 1: MÉTRICAS GLOBALES ANONIMIZADAS (RF-82)
    // ===========================================================
    async function cargarMetricas() {
        const res = await apiAdmin('/api/admin/metricas');
        if (!res || !res.ok) return;
        const data = await res.json();
        const k = data.kpis || {};
        document.getElementById('kpi-pacientes').textContent = k.totalPacientes ?? 0;
        document.getElementById('kpi-especialistas').textContent = k.especialistasActivos ?? 0;
        document.getElementById('kpi-sedes').textContent = k.sedesActivas ?? 0;
        document.getElementById('kpi-citas').textContent = k.totalCitas ?? 0;
        document.getElementById('kpi-diario').textContent = k.totalRegistrosDiario ?? 0;

        const boxMes = document.getElementById('grafico-citas-mes');
        const meses = data.citasPorMes || [];
        if (!meses.length) {
            boxMes.innerHTML = '<p style="color:#777;font-size:13.5px;">Aún no hay citas registradas en los últimos meses.</p>';
        } else {
            const maxCitas = Math.max(...meses.map(m => m.total), 1);
            boxMes.innerHTML = meses.map(m => {
                const pct = Math.round((m.total / maxCitas) * 100);
                return `
                    <div class="barra-row">
                        <div class="barra-row-head">
                            <strong>${esc(m.mes)}</strong>
                            <span>${m.total} citas (${m.canceladas} canceladas)</span>
                        </div>
                        <div class="barra-track"><div class="barra-fill" style="width:${Math.max(pct, 4)}%;"></div></div>
                    </div>
                `;
            }).join('');
        }

        const boxSint = document.getElementById('grafico-sintomas-global');
        const sints = data.sintomasFrecuentes || [];
        if (!sints.length) {
            boxSint.innerHTML = '<p style="color:#777;font-size:13.5px;">Aún no hay registros de síntomas para agregar.</p>';
        } else {
            boxSint.innerHTML = sints.map(s => `
                <div class="barra-row">
                    <div class="barra-row-head">
                        <span>${esc(s.nombre)}</span>
                        <span>${s.frecuencia} registros</span>
                    </div>
                    <div class="barra-track"><div class="barra-fill" style="width:${Math.max(s.porcentajeRelativo || 0, 5)}%;"></div></div>
                </div>
            `).join('');
        }
    }

    // ===========================================================
    // TAB 2: ESPECIALISTAS (RF-80)
    // ===========================================================
    async function cargarCatalogosAuxiliares() {
        const [resEsp, resSed] = await Promise.all([
            apiAdmin('/api/admin/especialidades'),
            apiAdmin('/api/admin/sedes'),
        ]);
        if (resEsp && resEsp.ok) cacheEspecialidades = await resEsp.json();
        if (resSed && resSed.ok) cacheSedes = await resSed.json();

        const selectSede = document.getElementById('esp-sede');
        if (selectSede) {
            selectSede.innerHTML = '<option value="">Sin sede específica</option>' +
                cacheSedes.map(s => `<option value="${s.id}">${esc(s.nombre)} (${esc(s.ciudad)})</option>`).join('');
        }

        const checksBox = document.getElementById('esp-especialidades-checks');
        if (checksBox) {
            checksBox.innerHTML = cacheEspecialidades.map(e => `
                <label class="check-chip">
                    <input type="checkbox" name="esp-check" value="${e.id}">
                    <span>${esc(e.nombre)}</span>
                </label>
            `).join('');
        }
    }

    async function cargarEspecialistas() {
        const res = await apiAdmin('/api/admin/especialistas');
        if (!res || !res.ok) return;
        cacheEspecialistas = await res.json();
        const tbody = document.getElementById('tbody-especialistas');

        if (!cacheEspecialistas.length) {
            tbody.innerHTML = '<tr><td colspan="7">No hay especialistas registrados.</td></tr>';
            return;
        }

        tbody.innerHTML = cacheEspecialistas.map(d => {
            const esps = (d.especialidades || []).map(e => e.nombre).join(', ') || 'Sin asignar';
            const badge = d.activo
                ? '<span class="badge badge-ok">Activo</span>'
                : '<span class="badge badge-off">Inactivo</span>';
            const btnEstado = d.activo
                ? `<button type="button" class="btn-peligro" data-toggle-esp="${esc(d.dni)}" data-activo="false">Desactivar</button>`
                : `<button type="button" class="btn-secundario" data-toggle-esp="${esc(d.dni)}" data-activo="true">Activar</button>`;
            return `
                <tr>
                    <td><strong>${esc(d.nombre)} ${esc(d.apellidos)}</strong></td>
                    <td>${esc(d.dni)}${d.cmp ? `<br><small style="color:#777;">${esc(d.cmp)}</small>` : ''}</td>
                    <td>${esc(d.correo || '—')}</td>
                    <td>${esc(esps)}</td>
                    <td>${esc(d.nombreSede || d.centroAfiliado || '—')}</td>
                    <td>${badge}</td>
                    <td class="acciones-fila">
                        <button type="button" class="btn-secundario" data-edit-esp="${esc(d.dni)}">Editar</button>
                        ${btnEstado}
                    </td>
                </tr>
            `;
        }).join('');
    }

    function abrirModalEspecialista(dni = null) {
        const modal = document.getElementById('modal-especialista');
        const modo = document.getElementById('esp-modo');
        const titulo = document.getElementById('modal-esp-titulo');
        const pwdWrap = document.getElementById('esp-password-wrap');
        const pwdInput = document.getElementById('esp-password');
        const dniInput = document.getElementById('esp-dni');

        document.getElementById('form-especialista').reset();
        document.querySelectorAll('input[name="esp-check"]').forEach(c => { c.checked = false; });

        if (!dni) {
            modo.value = 'crear';
            titulo.textContent = 'Nuevo especialista';
            dniInput.readOnly = false;
            pwdWrap.style.display = 'flex';
            pwdInput.required = true;
        } else {
            const doc = cacheEspecialistas.find(x => x.dni === dni);
            if (!doc) return;
            modo.value = 'editar';
            titulo.textContent = `Editar: ${doc.nombre} ${doc.apellidos}`;
            dniInput.value = doc.dni;
            dniInput.readOnly = true;
            document.getElementById('esp-cmp').value = doc.cmp || '';
            document.getElementById('esp-nombre').value = doc.nombre || '';
            document.getElementById('esp-apellidos').value = doc.apellidos || '';
            document.getElementById('esp-correo').value = doc.correo || '';
            document.getElementById('esp-telefono').value = doc.telefono || '';
            document.getElementById('esp-sede').value = doc.idSede || '';
            pwdWrap.style.display = 'none';
            pwdInput.required = false;

            const ids = new Set((doc.especialidades || []).map(e => String(e.id)));
            document.querySelectorAll('input[name="esp-check"]').forEach(c => {
                c.checked = ids.has(String(c.value));
            });
        }
        modal.classList.add('open');
    }

    // ===========================================================
    // TAB 3: SEDES FÍSICAS (RF-81)
    // ===========================================================
    async function cargarSedes() {
        const res = await apiAdmin('/api/admin/sedes');
        if (!res || !res.ok) return;
        cacheSedes = await res.json();
        const tbody = document.getElementById('tbody-sedes');

        if (!cacheSedes.length) {
            tbody.innerHTML = '<tr><td colspan="5">No hay sedes registradas.</td></tr>';
            return;
        }

        tbody.innerHTML = cacheSedes.map(s => {
            const badge = s.activo
                ? '<span class="badge badge-ok">Activa</span>'
                : '<span class="badge badge-off">Inactiva</span>';
            const btnEstado = s.activo
                ? `<button type="button" class="btn-peligro" data-toggle-sede="${s.id}" data-activo="false">Desactivar</button>`
                : `<button type="button" class="btn-secundario" data-toggle-sede="${s.id}" data-activo="true">Activar</button>`;
            return `
                <tr>
                    <td><strong>${esc(s.nombre)}</strong></td>
                    <td>${esc(s.direccion)}</td>
                    <td>${esc(s.ciudad)}</td>
                    <td>${badge}</td>
                    <td class="acciones-fila">
                        <button type="button" class="btn-secundario" data-edit-sede="${s.id}">Editar</button>
                        ${btnEstado}
                    </td>
                </tr>
            `;
        }).join('');
    }

    function abrirModalSede(id = null) {
        const modal = document.getElementById('modal-sede');
        const titulo = document.getElementById('modal-sede-titulo');
        document.getElementById('form-sede').reset();

        if (!id) {
            document.getElementById('sede-id').value = '';
            document.getElementById('sede-ciudad').value = 'Lima';
            document.getElementById('sede-activo').value = 'true';
            titulo.textContent = 'Nueva sede clínica';
        } else {
            const s = cacheSedes.find(x => String(x.id) === String(id));
            if (!s) return;
            document.getElementById('sede-id').value = s.id;
            document.getElementById('sede-nombre').value = s.nombre || '';
            document.getElementById('sede-direccion').value = s.direccion || '';
            document.getElementById('sede-ciudad').value = s.ciudad || 'Lima';
            document.getElementById('sede-activo').value = s.activo ? 'true' : 'false';
            titulo.textContent = `Editar sede: ${s.nombre}`;
        }
        modal.classList.add('open');
    }

    // ===========================================================
    // TAB 4: AUDITORÍA BREVO, RECORDATORIOS Y EVENTOS (RF-83, RF-84)
    // ===========================================================
    async function cargarAuditoria() {
        const tipoFiltro = document.getElementById('filtro-tipo-evento')?.value || '';
        const [resCorr, resEv] = await Promise.all([
            apiAdmin('/api/admin/auditoria-correos'),
            apiAdmin(`/api/admin/auditoria-eventos${tipoFiltro ? `?tipoEvento=${encodeURIComponent(tipoFiltro)}` : ''}`),
        ]);

        if (resCorr && resCorr.ok) {
            const data = await resCorr.json();
            const r = data.resumen || {};
            document.getElementById('kpi-correos-ok').textContent = r.totalEnviados ?? 0;
            document.getElementById('kpi-correos-err').textContent = r.totalErrores ?? 0;
            document.getElementById('kpi-correos-24h').textContent = r.erroresUltimas24h ?? 0;

            const tbRec = document.getElementById('tbody-recordatorios');
            const recs = data.recordatorios || [];
            tbRec.innerHTML = recs.length
                ? recs.map(c => `
                    <tr>
                        <td>#${c.idCita}</td>
                        <td>${fmtFecha(c.fechaHora)}</td>
                        <td>${esc(c.doctor)}</td>
                        <td>${esc(c.modalidad)}</td>
                        <td>${esc(c.estado)}</td>
                        <td>${c.recordatorio24hEnviado ? '<span class="badge badge-ok">Enviado</span>' : '<span class="badge badge-warn">Pendiente</span>'}</td>
                        <td>${c.recordatorio1hEnviado ? '<span class="badge badge-ok">Enviado</span>' : '<span class="badge badge-warn">Pendiente</span>'}</td>
                    </tr>
                `).join('')
                : '<tr><td colspan="7">No hay citas recientes o próximas en cola de recordatorios.</td></tr>';

            const tbLogs = document.getElementById('tbody-correos-log');
            const logs = data.logs || [];
            tbLogs.innerHTML = logs.length
                ? logs.map(l => `
                    <tr>
                        <td>${fmtFecha(l.fechaHora)}</td>
                        <td>${esc(l.destinatario)}</td>
                        <td>${esc(l.asunto)}</td>
                        <td>${esc(l.proveedor)}</td>
                        <td>${l.estado === 'enviado' ? '<span class="badge badge-ok">Enviado</span>' : '<span class="badge badge-off">Error</span>'}</td>
                        <td><small>${esc(l.errorDetalle || '—')}</small></td>
                    </tr>
                `).join('')
                : '<tr><td colspan="6">Aún no hay envíos registrados en CorreoLog.</td></tr>';
        }

        if (resEv && resEv.ok) {
            const data = await resEv.json();
            const eventos = data.eventos || [];
            const tbEv = document.getElementById('tbody-auditoria-eventos');
            tbEv.innerHTML = eventos.length
                ? eventos.map(e => `
                    <tr>
                        <td>${fmtFecha(e.fechaHora)}</td>
                        <td><span class="badge badge-ok">${esc(e.tipoEvento)}</span></td>
                        <td>${esc(e.usuarioCorreo)}<br><small style="color:#777;">${esc(e.rolUsuario)}</small></td>
                        <td>${esc(e.entidad)} ${e.entidadId ? `#${esc(e.entidadId)}` : ''}</td>
                        <td><small>${esc(e.detalle || '—')}</small></td>
                    </tr>
                `).join('')
                : '<tr><td colspan="5">No hay eventos registrados para este filtro.</td></tr>';
        }
    }

    // ===========================================================
    // NAVEGACIÓN Y EVENTOS
    // ===========================================================
    function cambiarTab(tab) {
        tabActual = tab;
        document.querySelectorAll('.nav-tab').forEach(b => b.classList.toggle('active', b.dataset.tab === tab));
        document.querySelectorAll('.panel-seccion').forEach(s => s.classList.toggle('active', s.id === `sec-${tab}`));
        document.getElementById('admin-titulo').textContent = TITULOS_TAB[tab] || 'Panel Administrador';
        document.getElementById('sidebar')?.classList.remove('active');
        document.documentElement.classList.remove('sidebar-open');
        document.body.classList.remove('sidebar-open');

        if (tab === 'metricas') cargarMetricas();
        if (tab === 'especialistas') cargarCatalogosAuxiliares().then(cargarEspecialistas);
        if (tab === 'sedes') cargarSedes();
        if (tab === 'auditoria') cargarAuditoria();
    }

    document.querySelectorAll('.nav-tab').forEach(btn => {
        btn.addEventListener('click', () => cambiarTab(btn.dataset.tab));
    });

    document.getElementById('btn-refrescar-admin')?.addEventListener('click', () => cambiarTab(tabActual));
    document.getElementById('btn-nuevo-especialista')?.addEventListener('click', () => abrirModalEspecialista(null));
    document.getElementById('btn-nueva-sede')?.addEventListener('click', () => abrirModalSede(null));
    document.getElementById('filtro-tipo-evento')?.addEventListener('change', cargarAuditoria);

    document.getElementById('btn-disparar-recordatorios')?.addEventListener('click', async (e) => {
        const btn = e.currentTarget;
        btn.disabled = true;
        try {
            const res = await apiAdmin('/api/notificaciones/procesar-recordatorios', { method: 'POST' });
            if (res && res.ok) {
                const data = await res.json();
                mostrarToast(`Barrido ejecutado: 24h=${data.enviados24h}, 1h=${data.enviados1h}`, 'ok');
                cargarAuditoria();
            }
        } finally {
            btn.disabled = false;
        }
    });

    document.querySelectorAll('[data-close]').forEach(btn => {
        btn.addEventListener('click', () => {
            document.getElementById(btn.dataset.close)?.classList.remove('open');
        });
    });

    document.getElementById('tbody-especialistas')?.addEventListener('click', async (e) => {
        const editDni = e.target.dataset.editEsp;
        if (editDni) {
            await cargarCatalogosAuxiliares();
            abrirModalEspecialista(editDni);
            return;
        }
        const toggleDni = e.target.dataset.toggleEsp;
        if (toggleDni) {
            const activo = e.target.dataset.activo === 'true';
            const res = await apiAdmin(`/api/admin/especialistas/${encodeURIComponent(toggleDni)}/estado`, {
                method: 'PATCH',
                body: JSON.stringify({ activo }),
            });
            if (res && res.ok) {
                mostrarToast(activo ? 'Especialista activado.' : 'Especialista desactivado.', 'ok');
                cargarEspecialistas();
            }
        }
    });

    document.getElementById('tbody-sedes')?.addEventListener('click', async (e) => {
        const editId = e.target.dataset.editSede;
        if (editId) {
            abrirModalSede(editId);
            return;
        }
        const toggleId = e.target.dataset.toggleSede;
        if (toggleId) {
            const activo = e.target.dataset.activo === 'true';
            const res = await apiAdmin(`/api/admin/sedes/${encodeURIComponent(toggleId)}/estado`, {
                method: 'PATCH',
                body: JSON.stringify({ activo }),
            });
            if (res && res.ok) {
                mostrarToast(activo ? 'Sede activada.' : 'Sede desactivada.', 'ok');
                cargarSedes();
            }
        }
    });

    document.getElementById('form-especialista')?.addEventListener('submit', async (e) => {
        e.preventDefault();
        const modo = document.getElementById('esp-modo').value;
        const dni = document.getElementById('esp-dni').value.trim();
        const especialidades = Array.from(document.querySelectorAll('input[name="esp-check"]:checked')).map(c => Number(c.value));
        const payload = {
            dni,
            cmp: document.getElementById('esp-cmp').value.trim(),
            nombre: document.getElementById('esp-nombre').value.trim(),
            apellidos: document.getElementById('esp-apellidos').value.trim(),
            correo: document.getElementById('esp-correo').value.trim(),
            telefono: document.getElementById('esp-telefono').value.trim(),
            idSede: document.getElementById('esp-sede').value ? Number(document.getElementById('esp-sede').value) : null,
            especialidades,
        };
        if (modo === 'crear') {
            payload.password = document.getElementById('esp-password').value;
        }

        const url = modo === 'crear' ? '/api/admin/especialistas' : `/api/admin/especialistas/${encodeURIComponent(dni)}`;
        const method = modo === 'crear' ? 'POST' : 'PUT';
        const res = await apiAdmin(url, { method, body: JSON.stringify(payload) });
        if (!res) return;
        const data = await res.json();
        if (res.ok) {
            document.getElementById('modal-especialista').classList.remove('open');
            mostrarToast(data.mensaje || 'Especialista guardado.', 'ok');
            cargarEspecialistas();
        } else {
            mostrarToast(data.error || 'Error al guardar especialista.', 'err');
        }
    });

    document.getElementById('form-sede')?.addEventListener('submit', async (e) => {
        e.preventDefault();
        const id = document.getElementById('sede-id').value;
        const payload = {
            nombre: document.getElementById('sede-nombre').value.trim(),
            direccion: document.getElementById('sede-direccion').value.trim(),
            ciudad: document.getElementById('sede-ciudad').value.trim(),
            activo: document.getElementById('sede-activo').value === 'true',
        };
        const url = id ? `/api/admin/sedes/${encodeURIComponent(id)}` : '/api/admin/sedes';
        const method = id ? 'PUT' : 'POST';
        const res = await apiAdmin(url, { method, body: JSON.stringify(payload) });
        if (!res) return;
        const data = await res.json();
        if (res.ok) {
            document.getElementById('modal-sede').classList.remove('open');
            mostrarToast(data.mensaje || 'Sede guardada.', 'ok');
            cargarSedes();
        } else {
            mostrarToast(data.error || 'Error al guardar sede.', 'err');
        }
    });

    document.getElementById('btn-logout')?.addEventListener('click', () => {
        NeuroPausaSession.cerrarSesion();
    });

    document.getElementById('menuToggle')?.addEventListener('click', () => {
        const sidebar = document.getElementById('sidebar');
        if (!sidebar) return;
        const abierto = sidebar.classList.toggle('active');
        document.documentElement.classList.toggle('sidebar-open', abierto);
        document.body.classList.toggle('sidebar-open', abierto);
    });

    cambiarTab('metricas');
})();
