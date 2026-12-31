(function (window, document) {
    const API_URL = window.NeuroPausaConfig
        ? window.NeuroPausaConfig.API_URL
        : ((['127.0.0.1', 'localhost', '::1', '[::1]'].includes(window.location.hostname))
            ? 'http://127.0.0.1:5000'
            : 'https://neuropausa-backend-v2.onrender.com');

    // Pure-JS SHA-256 fallback (for non-HTTPS local testing where crypto.subtle may be absent)
    function sha256BytesFallback(str) {
        const bytes = new TextEncoder().encode(str);
        const K = [
            0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5,
            0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174,
            0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da,
            0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967,
            0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85,
            0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
            0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
            0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2
        ];
        let H0 = 0x6a09e667, H1 = 0xbb67ae85, H2 = 0x3c6ef372, H3 = 0xa54ff53a;
        let H4 = 0x510e527f, H5 = 0x9b05688c, H6 = 0x1f83d9ab, H7 = 0x5be0cd19;

        const bitLen = bytes.length * 8;
        const paddedLen = Math.ceil((bytes.length + 9) / 64) * 64;
        const buf = new Uint8Array(paddedLen);
        buf.set(bytes);
        buf[bytes.length] = 0x80;
        const dv = new DataView(buf.buffer);
        dv.setUint32(paddedLen - 8, Math.floor(bitLen / 0x100000000), false);
        dv.setUint32(paddedLen - 4, bitLen >>> 0, false);

        const W = new Uint32Array(64);
        const rotr = (x, n) => (x >>> n) | (x << (32 - n));

        for (let offset = 0; offset < paddedLen; offset += 64) {
            for (let i = 0; i < 16; i++) W[i] = dv.getUint32(offset + i * 4, false);
            for (let i = 16; i < 64; i++) {
                const s0 = rotr(W[i - 15], 7) ^ rotr(W[i - 15], 18) ^ (W[i - 15] >>> 3);
                const s1 = rotr(W[i - 2], 17) ^ rotr(W[i - 2], 19) ^ (W[i - 2] >>> 10);
                W[i] = (W[i - 16] + s0 + W[i - 7] + s1) >>> 0;
            }
            let a = H0, b = H1, c = H2, d = H3, e = H4, f = H5, g = H6, h = H7;
            for (let i = 0; i < 64; i++) {
                const S1 = rotr(e, 6) ^ rotr(e, 11) ^ rotr(e, 25);
                const ch = (e & f) ^ ((~e) & g);
                const temp1 = (h + S1 + ch + K[i] + W[i]) >>> 0;
                const S0 = rotr(a, 2) ^ rotr(a, 13) ^ rotr(a, 22);
                const maj = (a & b) ^ (a & c) ^ (b & c);
                const temp2 = (S0 + maj) >>> 0;
                h = g; g = f; f = e; e = (d + temp1) >>> 0;
                d = c; c = b; b = a; a = (temp1 + temp2) >>> 0;
            }
            H0 = (H0 + a) >>> 0; H1 = (H1 + b) >>> 0; H2 = (H2 + c) >>> 0; H3 = (H3 + d) >>> 0;
            H4 = (H4 + e) >>> 0; H5 = (H5 + f) >>> 0; H6 = (H6 + g) >>> 0; H7 = (H7 + h) >>> 0;
        }
        const out = new Uint8Array(32);
        const odv = new DataView(out.buffer);
        [H0, H1, H2, H3, H4, H5, H6, H7].forEach((v, idx) => odv.setUint32(idx * 4, v, false));
        return out;
    }

    function hasLeadingZeroBits(bytes, bits) {
        const fullBytes = Math.floor(bits / 8);
        const remBits = bits % 8;
        for (let i = 0; i < fullBytes; i++) {
            if (bytes[i] !== 0) return false;
        }
        if (remBits > 0) {
            const mask = (0xFF << (8 - remBits)) & 0xFF;
            if ((bytes[fullBytes] & mask) !== 0) return false;
        }
        return true;
    }

    async function solvePow(nonce, difficulty) {
        const diff = Number(difficulty) || 12;
        for (let i = 0; i < 400000; i++) {
            const candidate = String(i);
            const digest = sha256BytesFallback(`${nonce}:${candidate}`);
            if (hasLeadingZeroBits(digest, diff)) {
                return candidate;
            }
            if (i > 0 && i % 2500 === 0) {
                await new Promise((r) => setTimeout(r, 0));
            }
        }
        return '0';
    }

    let pendingPromise = null;
    let cachedSolved = null;

    async function fetchAndSolveChallenge() {
        try {
            const res = await fetch(`${API_URL}/api/security/challenge`, {
                method: 'GET',
                cache: 'no-store'
            });
            if (!res.ok) return null;
            const data = await res.json();
            if (!data || !data.challengeToken || !data.nonce) return null;

            const powNonce = await solvePow(data.nonce, data.difficulty || 12);
            const solved = {
                challengeToken: data.challengeToken,
                powNonce,
                issuedAt: Date.now(),
                expiresAt: Date.now() + Math.max(60, (data.expiresIn || 900) - 60) * 1000
            };
            cachedSolved = solved;
            return solved;
        } catch (_) {
            return null;
        }
    }

    function preload() {
        if (!pendingPromise) {
            pendingPromise = fetchAndSolveChallenge().finally(() => {
                pendingPromise = null;
            });
        }
        return pendingPromise;
    }

    function attachHoneypot(formEl) {
        if (!formEl || formEl.querySelector('input[data-np-hp="1"]')) return;
        const wrap = document.createElement('div');
        wrap.setAttribute('aria-hidden', 'true');
        wrap.style.cssText = 'position:absolute;left:-9999px;top:-9999px;width:1px;height:1px;overflow:hidden;opacity:0;pointer-events:none;';
        const input = document.createElement('input');
        input.type = 'text';
        input.name = 'website';
        input.tabIndex = -1;
        input.autocomplete = 'off';
        input.setAttribute('data-np-hp', '1');
        wrap.appendChild(input);
        formEl.appendChild(wrap);
    }

    async function getPayload(formEl) {
        const hpInput = formEl ? formEl.querySelector('input[data-np-hp="1"]') : null;
        const hp = hpInput ? String(hpInput.value || '') : '';

        let solved = cachedSolved;
        if (!solved || Date.now() >= solved.expiresAt) {
            solved = await preload();
        }
        // Consumir el challenge actual y preparar uno nuevo en segundo plano para reintentos
        cachedSolved = null;
        setTimeout(() => { preload(); }, 150);

        const tsEl = formEl ? formEl.querySelector('input[name="cf-turnstile-response"]') : null;
        const turnstileToken = tsEl ? String(tsEl.value || '') : '';

        return {
            challengeToken: solved ? solved.challengeToken : '',
            powNonce: solved ? solved.powNonce : '',
            hp,
            turnstileToken
        };
    }

    function initForms() {
        document.querySelectorAll('form').forEach(attachHoneypot);
        preload();
    }

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', initForms);
    } else {
        initForms();
    }

    window.NeuroPausaAntiBot = {
        preload,
        attachHoneypot,
        getPayload
    };
})(window, document);
