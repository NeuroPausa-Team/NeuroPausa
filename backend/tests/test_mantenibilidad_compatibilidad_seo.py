import importlib
import json
import os
import re
import shutil
import subprocess
import sys
import unittest
import xml.etree.ElementTree as ET

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ROOT_DIR = os.path.dirname(BACKEND_DIR)
FRONTEND_DIR = os.path.join(ROOT_DIR, "frontend")
LANDING_PAGES_DIR = os.path.join(FRONTEND_DIR, "landingpage", "presentation", "pages")
AUTH_PAGES_DIR = os.path.join(FRONTEND_DIR, "auth", "presentation", "pages")
DASHBOARD_PAGES_DIR = os.path.join(FRONTEND_DIR, "dashboard", "presentation", "pages")
SHARED_CONFIG_PATH = os.path.join(FRONTEND_DIR, "shared", "config", "api-config.js")
SHARED_DOMAINS_DIR = os.path.join(FRONTEND_DIR, "shared", "domains")
A11Y_CSS_PATH = os.path.join(FRONTEND_DIR, "shared", "styles", "neuropausa-a11y.css")

PROD_API_URL = "https://neuropausa-backend-v2.onrender.com"
GITHUB_PAGES_BASE = "https://neuropausa-team.github.io/NeuroPausa/"

if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)


def _leer(path):
    with open(path, "r", encoding="utf-8") as f:
        return f.read()


def _leer_texto_escaneo(path):
    with open(path, "rb") as f:
        raw = f.read()
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw.decode("utf-16", errors="ignore")
    return raw.decode("utf-8", errors="ignore")


def _iter_files(base_dir, exts):
    for dirpath, dirnames, filenames in os.walk(base_dir):
        dirnames[:] = [d for d in dirnames if d not in {".git", "node_modules", "__pycache__", ".vs"}]
        for fname in filenames:
            if fname.lower().endswith(exts):
                yield os.path.join(dirpath, fname)


class RNFMantenibilidadCompatibilidadSEOTests(unittest.TestCase):
    def test_rnf21_modularizacion_backend_y_frontend_por_dominio(self):
        import services

        dominios_requeridos = [
            "auth",
            "diario",
            "salud",
            "especialistas",
            "citas",
            "notificaciones",
            "perfil",
        ]
        self.assertEqual(list(services.CORE_DOMAINS), dominios_requeridos)

        for dominio in dominios_requeridos:
            self.assertIn(dominio, services.DOMAIN_SERVICES)
            modulo_path = services.DOMAIN_SERVICES[dominio]
            archivo_py = os.path.join(BACKEND_DIR, *modulo_path.split(".")) + ".py"
            self.assertTrue(os.path.exists(archivo_py), f"Falta módulo backend para '{dominio}': {archivo_py}")
            mod = importlib.import_module(modulo_path)
            self.assertIsNotNone(mod)

        # Configuración centralizada y 7 módulos de dominio en frontend
        self.assertTrue(os.path.exists(SHARED_CONFIG_PATH), "Falta frontend/shared/config/api-config.js")
        cfg_src = _leer(SHARED_CONFIG_PATH)
        self.assertIn("window.NeuroPausaConfig", cfg_src)

        esperados_frontend = {
            "auth": "NeuroPausaAuthDomain",
            "diario": "NeuroPausaDiarioDomain",
            "salud": "NeuroPausaSaludDomain",
            "especialistas": "NeuroPausaEspecialistasDomain",
            "citas": "NeuroPausaCitasDomain",
            "notificaciones": "NeuroPausaNotificacionesDomain",
            "perfil": "NeuroPausaPerfilDomain",
        }
        for dominio, global_name in esperados_frontend.items():
            js_path = os.path.join(SHARED_DOMAINS_DIR, f"{dominio}.domain.js")
            self.assertTrue(os.path.exists(js_path), f"Falta módulo frontend para '{dominio}': {js_path}")
            self.assertIn(f"window.{global_name}", _leer(js_path))

        # Verificar que las vistas carguen api-config.js y su(s) módulo(s) de dominio
        for fname in ["login.html", "register.html", "recuperar.html", "onboarding.html"]:
            html = _leer(os.path.join(AUTH_PAGES_DIR, fname))
            self.assertIn("shared/config/api-config.js", html, f"Falta api-config.js en {fname}")
            self.assertIn("shared/domains/auth.domain.js", html, f"Falta auth.domain.js en {fname}")

        mapeo_dashboard = {
            "dashboard.html": ["citas.domain.js"],
            "diario.html": ["diario.domain.js"],
            "salud.html": ["salud.domain.js"],
            "especialistas.html": ["especialistas.domain.js", "citas.domain.js"],
            "perfil.html": ["perfil.domain.js", "notificaciones.domain.js"],
            "panel-medico.html": [],
            "panel-admin.html": [],
        }
        for fname, dominios_js in mapeo_dashboard.items():
            html = _leer(os.path.join(DASHBOARD_PAGES_DIR, fname))
            self.assertIn("shared/config/api-config.js", html, f"Falta api-config.js en {fname}")
            for djs in dominios_js:
                self.assertIn(f"shared/domains/{djs}", html, f"Falta {djs} en {fname}")

    def test_rnf22_compatibilidad_cross_browser_chrome_edge_firefox_safari(self):
        # 1. Prefijos WebKit obligatorios en bloques CSS con backdrop-filter o position: sticky
        for css_path in _iter_files(FRONTEND_DIR, (".css",)):
            css = _leer(css_path)
            rel = os.path.relpath(css_path, ROOT_DIR)
            for block in css.split("}"):
                if re.search(r"(?<!-webkit-)backdrop-filter\s*:", block):
                    self.assertIn(
                        "-webkit-backdrop-filter:",
                        block,
                        f"Falta -webkit-backdrop-filter junto a backdrop-filter en {rel}",
                    )
                if re.search(r"position\s*:\s*sticky\b", block):
                    self.assertIn(
                        "position: -webkit-sticky",
                        block,
                        f"Falta position: -webkit-sticky junto a position: sticky en {rel}",
                    )

        # 2. Normalización base en neuropausa-a11y.css
        a11y_css = _leer(A11Y_CSS_PATH)
        for token in ("text-size-adjust: 100%", "-webkit-text-size-adjust: 100%", "-webkit-appearance: none", "appearance: none"):
            self.assertIn(token, a11y_css, f"Falta '{token}' en neuropausa-a11y.css")

        # 3. Estándar HTML5, idioma, charset y viewport en todas las páginas
        html_files = list(_iter_files(FRONTEND_DIR, (".html",))) + [
            os.path.join(ROOT_DIR, "index.html"),
            os.path.join(ROOT_DIR, "404.html"),
        ]
        for html_path in html_files:
            html = _leer(html_path)
            rel = os.path.relpath(html_path, ROOT_DIR)
            self.assertTrue(html.lstrip().lower().startswith("<!doctype html>"), f"Falta <!DOCTYPE html> en {rel}")
            self.assertRegex(html, r'<html[^>]+lang="es"', f'Falta lang="es" en {rel}')
            self.assertRegex(html, r'<meta\s+charset=["\']UTF-8["\']', f"Falta meta charset UTF-8 en {rel}")
            self.assertIn('name="viewport"', html, f"Falta meta viewport en {rel}")

        # 4. Evitar regex lookbehind problemáticos para versiones previas de Safari y verificar parseo seguro de fechas
        for code_path in _iter_files(FRONTEND_DIR, (".js", ".html")):
            content = _leer(code_path)
            rel = os.path.relpath(code_path, ROOT_DIR)
            self.assertNotRegex(content, r"\(\?<[=!]", f"Regex lookbehind incompatible detectado en {rel}")

        cfg_src = _leer(SHARED_CONFIG_PATH)
        self.assertIn("parsearFechaSegura", cfg_src)
        self.assertIn(".replace(' ', 'T')", cfg_src)

        # 5. Verificación en runtime con Node.js si está disponible
        node_bin = shutil.which("node")
        if node_bin:
            script = (
                "const fs = require('fs');"
                f"const code = fs.readFileSync({json.dumps(SHARED_CONFIG_PATH)}, 'utf8');"
                "const ctx = { location: { hostname: 'localhost' } };"
                "ctx.window = ctx;"
                "new Function('window', code)(ctx);"
                "const c = ctx.window.NeuroPausaConfig;"
                "if (c.resolverApiUrl({ hostname: 'localhost' }) !== 'http://127.0.0.1:5000') process.exit(1);"
                "if (c.resolverApiUrl({ hostname: '127.0.0.1' }) !== 'http://127.0.0.1:5000') process.exit(2);"
                "if (c.resolverApiUrl({ hostname: '::1' }) !== 'http://127.0.0.1:5000') process.exit(3);"
                f"if (c.resolverApiUrl({{ hostname: 'neuropausa-team.github.io' }}) !== '{PROD_API_URL}') process.exit(4);"
                "const d = c.parsearFechaSegura('2026-12-27 15:30:00');"
                "if (!d || isNaN(d.getTime())) process.exit(5);"
                "if (c.parsearFechaSegura('no-es-fecha') !== null) process.exit(6);"
                "console.log('NODE_OK');"
            )
            res = subprocess.run([node_bin, "-e", script], capture_output=True, text=True)
            self.assertEqual(res.returncode, 0, f"Fallo prueba runtime Node.js: {res.stderr or res.stdout}")
            self.assertIn("NODE_OK", res.stdout)

        # 6. 404.html debe resolver rutas heredadas incluyendo panel-medico y panel-admin
        html_404 = _leer(os.path.join(ROOT_DIR, "404.html"))
        self.assertIn("panel-medico.html", html_404)
        self.assertIn("panel-admin.html", html_404)

    def test_rnf23_compatibilidad_url_produccion_y_deteccion_local(self):
        cfg_src = _leer(SHARED_CONFIG_PATH)
        self.assertIn(PROD_API_URL, cfg_src)
        self.assertIn("http://127.0.0.1:5000", cfg_src)
        for host in ("127.0.0.1", "localhost", "::1"):
            self.assertIn(host, cfg_src)

        session_src = _leer(os.path.join(FRONTEND_DIR, "dashboard", "application", "scripts", "session.js"))
        self.assertIn(PROD_API_URL, session_src)
        self.assertIn("NeuroPausaConfig", session_src)

        render_yaml = _leer(os.path.join(ROOT_DIR, "render.yaml"))
        self.assertIn("neuropausa-backend-v2", render_yaml)
        self.assertIn("gunicorn -c gunicorn.conf.py wsgi:app", render_yaml)
        self.assertIn("healthCheckPath: /health", render_yaml)

        keep_alive = _leer(os.path.join(ROOT_DIR, ".github", "workflows", "keep-alive.yml"))
        self.assertIn(f"{PROD_API_URL}/health", keep_alive)

        procfile = _leer(os.path.join(BACKEND_DIR, "Procfile"))
        self.assertIn("gunicorn -c gunicorn.conf.py wsgi:app", procfile)
        self.assertTrue(os.path.exists(os.path.join(BACKEND_DIR, "wsgi.py")))
        self.assertTrue(os.path.exists(os.path.join(BACKEND_DIR, "gunicorn.conf.py")))

        from services.security_privacy_service import ALLOWED_ORIGINS
        for origin in (
            "https://neuropausa-team.github.io",
            "http://127.0.0.1:5500",
            "http://127.0.0.1:5501",
            "http://127.0.0.1:8000",
            "http://localhost:8000",
        ):
            self.assertIn(origin, ALLOWED_ORIGINS)

        # Ningún archivo frontend debe hardcodear localhost:5000 sin respaldo de producción o NeuroPausaConfig
        for path in _iter_files(FRONTEND_DIR, (".js", ".html")):
            content = _leer(path)
            if "http://127.0.0.1:5000" in content:
                rel = os.path.relpath(path, ROOT_DIR)
                self.assertTrue(
                    (PROD_API_URL in content) or ("NeuroPausaConfig" in content),
                    f"URL local hardcodeada sin detección de producción en {rel}",
                )

    def test_rnf24_integridad_repositorio_sin_env_ni_credenciales(self):
        gitignore = _leer(os.path.join(ROOT_DIR, ".gitignore"))
        for rule in (".env", "backend/.env", "*.pem", "*.key", "tempCodeRunnerFile.*"):
            self.assertIn(rule, gitignore, f"Falta regla '{rule}' en .gitignore")

        # Verificar ramas develop, main y gh-pages sin archivos sensibles
        for branch in ("develop", "main", "gh-pages"):
            tracked = subprocess.check_output(
                ["git", "ls-tree", "-r", "--name-only", branch], cwd=ROOT_DIR, text=True
            ).splitlines()
            for prohibido in (".env", "backend/.env", "backend/tempCodeRunnerFile.py"):
                self.assertNotIn(prohibido, tracked, f"Archivo prohibido '{prohibido}' rastreado en rama {branch}")

        # Escanear archivos rastreados no-test y no-example buscando credenciales reales
        secret_patterns = [
            r"xkeysib-[A-Za-z0-9]{20,}",
            r"sk_live_[A-Za-z0-9]{16,}",
            r"sk_test_[A-Za-z0-9]{16,}",
            r"ghp_[A-Za-z0-9]{20,}",
            r"AIza[0-9A-Za-z\-_]{20,}",
        ]
        tracked_files = subprocess.check_output(["git", "ls-files"], cwd=ROOT_DIR, text=True).splitlines()
        for rel in tracked_files:
            lower = rel.lower()
            if lower.endswith(".example") or "test_" in lower or "/tests/" in lower:
                continue
            if not lower.endswith((".py", ".js", ".html", ".css", ".yml", ".yaml", ".json", ".md", ".txt", ".xml")):
                continue
            abs_path = os.path.join(ROOT_DIR, rel)
            if not os.path.isfile(abs_path):
                continue
            texto = _leer_texto_escaneo(abs_path)
            for pat in secret_patterns:
                self.assertIsNone(re.search(pat, texto), f"Posible credencial expuesta ({pat}) en {rel}")

        # Sincronización exacta de contenido entre develop, main y gh-pages
        diff_dm = subprocess.check_output(
            ["git", "diff", "--name-only", "develop", "main"], cwd=ROOT_DIR, text=True
        ).strip()
        diff_mg = subprocess.check_output(
            ["git", "diff", "--name-only", "main", "gh-pages"], cwd=ROOT_DIR, text=True
        ).strip()
        self.assertEqual(diff_dm, "", f"Diferencias entre develop y main:\n{diff_dm}")
        self.assertEqual(diff_mg, "", f"Diferencias entre main y gh-pages:\n{diff_mg}")

    def test_rnf25_seo_paginas_publicas_sitemap_robots_y_search_console(self):
        # 1. sitemap.xml válido y con todas las páginas públicas reales
        sitemap_path = os.path.join(ROOT_DIR, "sitemap.xml")
        self.assertTrue(os.path.exists(sitemap_path))
        tree = ET.parse(sitemap_path)
        ns = {"sm": "http://www.sitemaps.org/schemas/sitemap/0.9"}
        locs = [el.text.strip() for el in tree.findall(".//sm:url/sm:loc", ns) if el.text]
        self.assertGreaterEqual(len(locs), 10)

        for loc in locs:
            self.assertTrue(loc.startswith(GITHUB_PAGES_BASE), f"URL inesperada en sitemap: {loc}")
            rel = loc[len(GITHUB_PAGES_BASE):]
            target = os.path.join(ROOT_DIR, "index.html") if not rel else os.path.join(ROOT_DIR, *rel.split("/"))
            self.assertTrue(os.path.exists(target), f"URL de sitemap no existe en disco: {loc}")

        for obligatoria in ("index.html", "recursos.html", "contacto.html", "privacidad.html"):
            self.assertTrue(any(loc.endswith(obligatoria) for loc in locs), f"Falta {obligatoria} en sitemap.xml")

        # 2. robots.txt
        robots = _leer(os.path.join(ROOT_DIR, "robots.txt"))
        for linea in ("Allow: /", "Disallow: /backend/", "Disallow: /frontend/dashboard/", "Disallow: /frontend/auth/", f"Sitemap: {GITHUB_PAGES_BASE}sitemap.xml"):
            self.assertIn(linea, robots)

        # 3. Verificación Google Search Console preservada
        gsc_path = os.path.join(ROOT_DIR, "googlec0bf69e0983c05d7.html")
        self.assertTrue(os.path.exists(gsc_path), "Falta archivo de verificación de Google Search Console")
        self.assertEqual(_leer(gsc_path).strip(), "google-site-verification: googlec0bf69e0983c05d7.html")

        # 4. manifest.webmanifest válido y con icono existente
        manifest = json.loads(_leer(os.path.join(ROOT_DIR, "manifest.webmanifest")))
        self.assertIn("icons", manifest)
        self.assertGreaterEqual(len(manifest["icons"]), 1)
        icon_rel = manifest["icons"][0]["src"]
        self.assertTrue(os.path.exists(os.path.join(ROOT_DIR, *icon_rel.split("/"))))

        # 5. Metadatos SEO y JSON-LD en todas las páginas públicas
        paginas_publicas = [
            os.path.join(ROOT_DIR, "index.html"),
            os.path.join(LANDING_PAGES_DIR, "index.html"),
            os.path.join(LANDING_PAGES_DIR, "recursos.html"),
            os.path.join(LANDING_PAGES_DIR, "contacto.html"),
            os.path.join(LANDING_PAGES_DIR, "privacidad.html"),
            os.path.join(LANDING_PAGES_DIR, "proposito.html"),
            os.path.join(LANDING_PAGES_DIR, "funciones.html"),
            os.path.join(LANDING_PAGES_DIR, "biblioteca.html"),
            os.path.join(LANDING_PAGES_DIR, "cita.html"),
            os.path.join(LANDING_PAGES_DIR, "terminos.html"),
        ]
        marcadores_seo = [
            "<title>",
            'name="description"',
            'name="keywords"',
            'name="robots"',
            'rel="canonical"',
            'hreflang="es-PE"',
            'hreflang="es"',
            'hreflang="x-default"',
            'property="og:title"',
            'property="og:description"',
            'property="og:url"',
            'property="og:image"',
            'property="og:image:alt"',
            'name="twitter:card"',
            'name="twitter:title"',
            'name="twitter:description"',
            'name="twitter:image"',
        ]
        for page_path in paginas_publicas:
            html = _leer(page_path)
            rel = os.path.relpath(page_path, ROOT_DIR)
            for marker in marcadores_seo:
                self.assertIn(marker, html, f"Falta marcador SEO {marker} en {rel}")

            json_ld_blocks = re.findall(
                r'<script[^>]+type=["\']application/ld\+json["\'][^>]*>(.*?)</script>',
                html,
                flags=re.DOTALL | re.IGNORECASE,
            )
            self.assertGreaterEqual(len(json_ld_blocks), 1, f"Falta bloque JSON-LD en {rel}")
            for raw_json in json_ld_blocks:
                parsed = json.loads(raw_json.strip())
                self.assertIn("@context", parsed, f"JSON-LD inválido en {rel}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
