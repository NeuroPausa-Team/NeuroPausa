(function (window) {
    'use strict';

    function req(path, options) {
        return window.NeuroPausaConfig.apiRequest(path, options);
    }

    window.NeuroPausaSaludDomain = {
        domain: 'salud',
        indicadores: function (rango) {
            var r = encodeURIComponent(rango || '7d');
            return req('/api/indicadores-salud?rango=' + r, { method: 'GET' });
        },
        resumenPdf: function (rango) {
            var r = encodeURIComponent(rango || '7d');
            return req('/api/resumen-salud-pdf?rango=' + r, { method: 'GET' });
        }
    };
})(window);
