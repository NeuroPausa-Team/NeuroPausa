(function (window) {
    const API_URL = window.NeuroPausaConfig
        ? window.NeuroPausaConfig.API_URL
        : ((['127.0.0.1', 'localhost', '::1', '[::1]'].includes(window.location.hostname))
            ? 'http://127.0.0.1:5000'
            : 'https://neuropausa-backend-v2.onrender.com');

    const DEFAULT_LOGIN_URL = '../../../auth/presentation/pages/login.html';
    const AUTH_FLAG_KEY = 'np_auth_ok';
    const ROLE_KEY = 'np_user_rol';
    const PENDING_STRIPE_SESSION_KEY = 'np_pending_stripe_session';
    const PENDING_STRIPE_PLAN_KEY = 'np_pending_stripe_plan';
    const PENDING_STRIPE_RETURN_TOKEN_KEY = 'np_pending_stripe_return_token';
    const DOCTOR_PANEL_URL = 'panel-medico.html';
    const PATIENT_PANEL_URL = 'dashboard.html';

    function guardarPagoPendiente(sessionId, plan, returnToken) {
        try {
            if (sessionId) {
                sessionStorage.setItem(PENDING_STRIPE_SESSION_KEY, String(sessionId).trim());
                if (plan) {
                    sessionStorage.setItem(PENDING_STRIPE_PLAN_KEY, String(plan).trim());
                }
                if (returnToken) {
                    sessionStorage.setItem(PENDING_STRIPE_RETURN_TOKEN_KEY, String(returnToken).trim());
                }
            }
        } catch (_) {}
    }

    function obtenerPagoPendiente() {
        try {
            const sessionId = (sessionStorage.getItem(PENDING_STRIPE_SESSION_KEY) || '').trim();
            const plan = (sessionStorage.getItem(PENDING_STRIPE_PLAN_KEY) || '').trim();
            const returnToken = (sessionStorage.getItem(PENDING_STRIPE_RETURN_TOKEN_KEY) || '').trim();
            return sessionId ? { sessionId, plan, returnToken } : null;
        } catch (_) {
            return null;
        }
    }

    function limpiarPagoPendiente() {
        try {
            sessionStorage.removeItem(PENDING_STRIPE_SESSION_KEY);
            sessionStorage.removeItem(PENDING_STRIPE_PLAN_KEY);
            sessionStorage.removeItem(PENDING_STRIPE_RETURN_TOKEN_KEY);
        } catch (_) {}
    }

    // RF-08: Ocultar contenido protegido mientras se valida acceso directo sin sesión previa en la pestaña
    function ocultarSiSinBandera() {
        try {
            if (sessionStorage.getItem(AUTH_FLAG_KEY) !== '1') {
                document.documentElement.style.visibility = 'hidden';
            }
        } catch (_) {
            document.documentElement.style.visibility = 'hidden';
        }
    }

    function revelarPagina() {
        document.documentElement.style.visibility = '';
    }

    function marcarSesionActiva() {
        try {
            sessionStorage.setItem(AUTH_FLAG_KEY, '1');
        } catch (_) {}
        revelarPagina();
    }

    function tieneSesionMarcada() {
        try {
            return sessionStorage.getItem(AUTH_FLAG_KEY) === '1';
        } catch (_) {
            return false;
        }
    }

    // RF-07: Limpieza exhaustiva de localStorage, sessionStorage y cookies accesibles desde el navegador
    function limpiarDatosLocales() {
        try { localStorage.clear(); } catch (_) {}
        try { sessionStorage.clear(); } catch (_) {}

        try {
            const cookies = document.cookie ? document.cookie.split(';') : [];
            const hostname = window.location.hostname;
            const pathParts = window.location.pathname.split('/').filter(Boolean);
            const paths = ['/'];
            let acc = '';
            for (const part of pathParts) {
                acc += '/' + part;
                paths.push(acc);
            }

            for (const cookie of cookies) {
                const eqPos = cookie.indexOf('=');
                const name = (eqPos > -1 ? cookie.slice(0, eqPos) : cookie).trim();
                if (!name) continue;
                for (const p of paths) {
                    document.cookie = `${name}=; expires=Thu, 01 Jan 1970 00:00:00 GMT; path=${p}`;
                    if (hostname) {
                        document.cookie = `${name}=; expires=Thu, 01 Jan 1970 00:00:00 GMT; path=${p}; domain=${hostname}`;
                    }
                }
            }
        } catch (_) {}
    }

    function redirigirALogin(loginUrl) {
        let pendingSessionId = '';
        try {
            const params = new URLSearchParams(window.location.search || '');
            if (params.get('pago') === 'exito' && params.get('session_id')) {
                pendingSessionId = params.get('session_id').trim();
            } else {
                const guardado = obtenerPagoPendiente();
                if (guardado && guardado.sessionId) {
                    pendingSessionId = guardado.sessionId;
                }
            }
        } catch (_) {}

        limpiarDatosLocales();

        let destino = loginUrl || DEFAULT_LOGIN_URL;
        if (pendingSessionId) {
            const sep = destino.includes('?') ? '&' : '?';
            destino = `${destino}${sep}pago=exito&session_id=${encodeURIComponent(pendingSessionId)}`;
        }
        window.location.replace(destino);
    }

    async function cerrarSesion(loginUrl) {
        try {
            await fetch(`${API_URL}/api/logout`, {
                method: 'POST',
                credentials: 'include',
                cache: 'no-store'
            });
        } catch (error) {
            console.error('Error al cerrar sesión en el servidor:', error);
        } finally {
            redirigirALogin(loginUrl);
        }
    }

    // RF-06 + RF-08: Maneja respuestas de endpoints protegidos sin expulsar ante errores transitorios 5xx
    function manejarRespuestaAuth(respuesta, loginUrl) {
        if (respuesta && respuesta.status === 401) {
            redirigirALogin(loginUrl);
            return false;
        }
        if (respuesta && respuesta.ok) {
            marcarSesionActiva();
            return true;
        }
        if (!tieneSesionMarcada()) {
            redirigirALogin(loginUrl);
            return false;
        }
        revelarPagina();
        return false;
    }

    function manejarErrorRedAuth(loginUrl) {
        if (!tieneSesionMarcada()) {
            redirigirALogin(loginUrl);
            return false;
        }
        revelarPagina();
        return true;
    }

    function guardarRol(rol) {
        try {
            sessionStorage.setItem(ROLE_KEY, rol || 'Paciente');
        } catch (_) {}
    }

    function obtenerRol() {
        try {
            return sessionStorage.getItem(ROLE_KEY) || 'Paciente';
        } catch (_) {
            return 'Paciente';
        }
    }

    function esDoctor() {
        return obtenerRol() === 'Doctor';
    }

    // RF-73: Protege el Panel Médico redirigiendo 401 a login y 403 (paciente) a dashboard
    function manejarRespuestaDoctor(respuesta, loginUrl) {
        if (respuesta && respuesta.status === 401) {
            redirigirALogin(loginUrl);
            return false;
        }
        if (respuesta && respuesta.status === 403) {
            window.location.replace(PATIENT_PANEL_URL);
            return false;
        }
        if (respuesta && respuesta.ok) {
            guardarRol('Doctor');
            marcarSesionActiva();
            return true;
        }
        if (!tieneSesionMarcada()) {
            redirigirALogin(loginUrl);
            return false;
        }
        revelarPagina();
        return false;
    }

    // Ejecutar protección visual anti-flash al cargar el script en páginas internas
    ocultarSiSinBandera();

    window.NeuroPausaSession = {
        API_URL,
        DEFAULT_LOGIN_URL,
        AUTH_FLAG_KEY,
        ROLE_KEY,
        DOCTOR_PANEL_URL,
        PATIENT_PANEL_URL,
        limpiarDatosLocales,
        marcarSesionActiva,
        tieneSesionMarcada,
        guardarRol,
        obtenerRol,
        esDoctor,
        guardarPagoPendiente,
        obtenerPagoPendiente,
        limpiarPagoPendiente,
        revelarPagina,
        redirigirALogin,
        cerrarSesion,
        manejarRespuestaAuth,
        manejarRespuestaDoctor,
        manejarErrorRedAuth
    };
})(window);
