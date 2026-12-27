(function (window) {
    'use strict';

    function req(path, options) {
        return window.NeuroPausaConfig.apiRequest(path, options);
    }

    window.NeuroPausaNotificacionesDomain = {
        domain: 'notificaciones',
        obtenerPreferencias: function () {
            return req('/api/notificaciones/preferencias', { method: 'GET' });
        },
        guardarPreferencias: function (preferencias) {
            return req('/api/notificaciones/preferencias', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(preferencias || {})
            });
        }
    };
})(window);
