(function (window) {
    'use strict';

    function cfg() {
        return window.NeuroPausaConfig;
    }

    function req(path, options) {
        return cfg().apiRequest(path, options);
    }

    window.NeuroPausaCitasDomain = {
        domain: 'citas',
        misCitas: function () {
            return req('/api/mis-citas', { method: 'GET' });
        },
        agendar: function (payload) {
            return req('/api/agendar-cita', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(payload || {})
            });
        },
        reprogramar: function (idCita, payload) {
            return req('/api/citas/' + encodeURIComponent(idCita) + '/reprogramar', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(payload || {})
            });
        },
        cancelar: function (idCita, payload) {
            return req('/api/citas/' + encodeURIComponent(idCita) + '/cancelar', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(payload || {})
            });
        },
        resena: function (idCita, payload) {
            return req('/api/citas/' + encodeURIComponent(idCita) + '/resena', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(payload || {})
            });
        },
        icsUrl: function (idCita) {
            return cfg().API_URL + '/api/citas/' + encodeURIComponent(idCita) + '/ics';
        }
    };
})(window);
