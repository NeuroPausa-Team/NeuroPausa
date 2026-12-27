(function (window) {
    'use strict';

    function req(path, options) {
        return window.NeuroPausaConfig.apiRequest(path, options);
    }

    window.NeuroPausaDiarioDomain = {
        domain: 'diario',
        catalogoSintomas: function () {
            return req('/api/catalogo-sintomas', { method: 'GET' });
        },
        registrar: function (entrada) {
            return req('/api/registrar-diario', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(entrada || {})
            });
        },
        editar: function (idDiario, entrada) {
            return req('/api/diario/' + encodeURIComponent(idDiario), {
                method: 'PUT',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(entrada || {})
            });
        },
        eliminar: function (idDiario) {
            return req('/api/diario/' + encodeURIComponent(idDiario), {
                method: 'DELETE'
            });
        },
        reciente: function (query) {
            var q = query ? (String(query).charAt(0) === '?' ? query : '?' + query) : '';
            return req('/api/diario-reciente' + q, { method: 'GET' });
        },
        insights: function () {
            return req('/api/diario-insights', { method: 'GET' });
        },
        toggleMicrohabito: function (payload) {
            return req('/api/microhabitos/toggle', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(payload || {})
            });
        }
    };
})(window);
