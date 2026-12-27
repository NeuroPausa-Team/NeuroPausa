(function (window) {
    'use strict';

    function req(path, options) {
        return window.NeuroPausaConfig.apiRequest(path, options);
    }

    window.NeuroPausaPerfilDomain = {
        domain: 'perfil',
        obtenerDatos: function () {
            return req('/api/perfil-datos', { method: 'GET' });
        },
        actualizar: function (datos) {
            return req('/api/actualizar-perfil', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(datos || {})
            });
        },
        cambiarContrasena: function (payload) {
            return req('/api/cambiar-contrasena', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(payload || {})
            });
        },
        guardarPreferenciasIa: function (preferencias) {
            return req('/api/preferencias-ia', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(preferencias || {})
            });
        },
        obtenerConsentimientos: function () {
            return Promise.all([
                req('/api/privacidad/consentimiento-salud', { method: 'GET' }),
                req('/api/privacidad/consentimiento-medico', { method: 'GET' })
            ]);
        },
        guardarConsentimientoSalud: function (payload) {
            return req('/api/privacidad/consentimiento-salud', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(payload || {})
            });
        },
        guardarConsentimientoMedico: function (payload) {
            return req('/api/privacidad/consentimiento-medico', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(payload || {})
            });
        },
        exportarDatos: function (formato) {
            return req('/api/exportar-datos?formato=' + encodeURIComponent(formato || 'json'), {
                method: 'GET'
            });
        },
        eliminarCuenta: function (payload) {
            return req('/api/eliminar-cuenta', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(payload || {})
            });
        },
        soporteFaq: function () {
            return req('/api/soporte-faq', { method: 'GET' });
        },
        enviarSoporte: function (payload) {
            return req('/api/soporte-contacto', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(payload || {})
            });
        }
    };
})(window);
