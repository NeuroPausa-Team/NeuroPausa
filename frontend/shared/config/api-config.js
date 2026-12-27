(function (window) {
    'use strict';

    var PROD_API_URL = 'https://neuropausa-backend-v2.onrender.com';
    var LOCAL_API_URL = 'http://127.0.0.1:5000';
    var LOCAL_HOSTS = ['127.0.0.1', 'localhost', '::1', '[::1]'];

    function esEntornoLocal(loc) {
        var target = loc || (typeof window !== 'undefined' && window.location) || { hostname: '' };
        var host = String(target.hostname || '').toLowerCase();
        return LOCAL_HOSTS.indexOf(host) !== -1;
    }

    function resolverApiUrl(loc) {
        return esEntornoLocal(loc) ? LOCAL_API_URL : PROD_API_URL;
    }

    var API_URL = resolverApiUrl(typeof window !== 'undefined' ? window.location : null);

    /**
     * Parsea fechas ISO y formatos con espacio ("YYYY-MM-DD HH:mm:ss")
     * de forma compatible con Safari, Firefox, Chrome y Edge (RNF-22).
     */
    function parsearFechaSegura(valor) {
        if (!valor) return null;
        if (valor instanceof Date) {
            return isNaN(valor.getTime()) ? null : valor;
        }
        var texto = String(valor).trim();
        if (!texto) return null;
        if (/^\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}/.test(texto)) {
            texto = texto.replace(' ', 'T');
        }
        var fecha = new Date(texto);
        return isNaN(fecha.getTime()) ? null : fecha;
    }

    function apiRequest(path, options) {
        var opts = options ? Object.assign({}, options) : {};
        if (typeof opts.credentials === 'undefined') {
            opts.credentials = 'include';
        }
        var ruta = String(path || '');
        if (ruta && ruta.charAt(0) !== '/') {
            ruta = '/' + ruta;
        }
        return fetch(API_URL + ruta, opts);
    }

    window.NeuroPausaConfig = {
        PROD_API_URL: PROD_API_URL,
        LOCAL_API_URL: LOCAL_API_URL,
        LOCAL_HOSTS: LOCAL_HOSTS,
        API_URL: API_URL,
        esEntornoLocal: esEntornoLocal,
        resolverApiUrl: resolverApiUrl,
        parsearFechaSegura: parsearFechaSegura,
        apiRequest: apiRequest
    };
})(typeof window !== 'undefined' ? window : globalThis);
