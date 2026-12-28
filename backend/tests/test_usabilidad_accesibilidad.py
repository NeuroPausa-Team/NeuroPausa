import os
import re
import unittest

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
AUTH_PAGES_DIR = os.path.join(ROOT_DIR, "frontend", "auth", "presentation", "pages")
DASHBOARD_PAGES_DIR = os.path.join(ROOT_DIR, "frontend", "dashboard", "presentation", "pages")
A11Y_CSS_PATH = os.path.join(ROOT_DIR, "frontend", "shared", "styles", "neuropausa-a11y.css")

AUTH_PAGES = ["login.html", "register.html", "recuperar.html", "onboarding.html"]
DASHBOARD_PAGES = ["dashboard.html", "diario.html", "salud.html", "especialistas.html", "perfil.html"]


def _leer(path):
    with open(path, "r", encoding="utf-8") as f:
        return f.read()


class RNFUsabilidadAccesibilidadTests(unittest.TestCase):
    def test_rnf16_responsividad_mobile_first_y_prevencion_overflow_360px(self):
        css = _leer(A11Y_CSS_PATH)
        self.assertIn("overflow-x: hidden", css)
        self.assertIn("@media (max-width: 400px)", css)

        for fname in AUTH_PAGES:
            html = _leer(os.path.join(AUTH_PAGES_DIR, fname))
            self.assertIn('name="viewport"', html, f"Falta meta viewport en {fname}")
            self.assertIn("neuropausa-a11y.css", html, f"Falta hoja a11y en {fname}")

        for fname in DASHBOARD_PAGES:
            html = _leer(os.path.join(DASHBOARD_PAGES_DIR, fname))
            self.assertIn('name="viewport"', html, f"Falta meta viewport en {fname}")
            self.assertIn("neuropausa-a11y.css", html, f"Falta hoja a11y en {fname}")

    def test_rnf17_identidad_visual_neuropausa_paleta_calmada(self):
        css = _leer(A11Y_CSS_PATH)
        self.assertIn("#162B22", css)
        self.assertIn("#EFEAE1", css)
        self.assertIn("#F5F0E8", css)

    def test_rnf18_accesibilidad_teclado_focus_visible_y_botones_semanticos(self):
        css = _leer(A11Y_CSS_PATH)
        self.assertIn(":focus-visible", css)
        self.assertIn("prefers-reduced-motion", css)
        self.assertIn(".skip-link", css)

        for fname in DASHBOARD_PAGES:
            html = _leer(os.path.join(DASHBOARD_PAGES_DIR, fname))
            self.assertIn('class="skip-link"', html, f"Falta skip-link en {fname}")
            self.assertIn('id="contenido-principal"', html, f"Falta id contenido-principal en {fname}")
            # El botón hamburguesa debe ser <button>, no <div>
            self.assertRegex(
                html,
                r'<button[^>]+id="menuToggle"[^>]+aria-label=',
                f"menuToggle debe ser un <button> accesible en {fname}",
            )

    def test_rnf19_mensajes_claros_empaticos_sin_codigos_tecnicos(self):
        patrones_tecnicos = [r"ERROR\s+23505", r"Error desconocido", r"SQLSTATE", r"Traceback"]
        todas = (
            [os.path.join(AUTH_PAGES_DIR, f) for f in AUTH_PAGES]
            + [os.path.join(DASHBOARD_PAGES_DIR, f) for f in DASHBOARD_PAGES]
        )
        for path in todas:
            html = _leer(path)
            for pat in patrones_tecnicos:
                self.assertIsNone(
                    re.search(pat, html, flags=re.IGNORECASE),
                    f"Mensaje técnico '{pat}' detectado en {os.path.basename(path)}",
                )

    def test_rnf20_indicadores_visuales_de_carga_en_pantallas_clave(self):
        # Auth: spinners inline y aria-busy
        for fname in AUTH_PAGES:
            html = _leer(os.path.join(AUTH_PAGES_DIR, fname))
            self.assertIn("np-spinner", html, f"Falta spinner de carga en {fname}")
            self.assertIn("aria-busy", html, f"Falta aria-busy en {fname}")

        # Dashboard: skeletons y/o spinners en diario, especialistas, salud y dashboard
        for fname in ["diario.html", "especialistas.html", "salud.html"]:
            html = _leer(os.path.join(DASHBOARD_PAGES_DIR, fname))
            tiene_indicador = ("skeleton" in html) or ("np-spinner" in html)
            self.assertTrue(tiene_indicador, f"Falta indicador de carga (skeleton/spinner) en {fname}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
