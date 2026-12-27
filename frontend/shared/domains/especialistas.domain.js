(function (window) {
    'use strict';

    function req(path, options) {
        return window.NeuroPausaConfig.apiRequest(path, options);
    }

    window.NeuroPausaEspecialistasDomain = {
        domain: 'especialistas',
        bootstrap: function () {
            return req('/api/especialistas-bootstrap', { method: 'GET' });
        },
        horariosDisponibles: function (params) {
            var qs = params instanceof URLSearchParams
                ? params.toString()
                : new URLSearchParams(params || {}).toString();
            return req('/api/horarios-disponibles' + (qs ? '?' + qs : ''), { method: 'GET' });
        }
    };
})(window);
