(function (window) {
    'use strict';

    function cfg() {
        return window.NeuroPausaConfig;
    }

    function req(path, options) {
        return cfg().apiRequest(path, options);
    }

    window.NeuroPausaAuthDomain = {
        domain: 'auth',
        login: function (credenciales) {
            return req('/api/login', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(credenciales || {})
            });
        },
        registrar: function (datos) {
            return req('/api/registrar', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(datos || {})
            });
        },
        logout: function () {
            return req('/api/logout', { method: 'POST', cache: 'no-store' });
        },
        solicitarRecuperacion: function (correo, resetBaseUrl) {
            return req('/api/solicitar-recuperacion', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ correo: correo, resetBaseUrl: resetBaseUrl })
            });
        },
        restablecerContrasena: function (payload) {
            return req('/api/restablecer-contrasena', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(payload || {})
            });
        },
        completarOnboarding: function (datos) {
            return req('/api/completar-onboarding', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(datos || {})
            });
        },
        usuarioActual: function () {
            return req('/api/usuario-actual', { method: 'GET' });
        }
    };
})(window);
