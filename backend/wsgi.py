"""
Punto de entrada WSGI de producción para NeuroPausa (RNF-04).

Uso en Render / producción:
    gunicorn --chdir backend -c backend/gunicorn.conf.py wsgi:app
"""

from app import app

__all__ = ["app"]
