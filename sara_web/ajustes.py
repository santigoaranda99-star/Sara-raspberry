"""
ajustes.py - Valores configurables del servidor de SARA.

Variables de entorno (opcionales):
    SARA_DATOS    carpeta de la base de datos (por defecto: sara_web/datos)
    SARA_PUERTO   puerto de la página web (por defecto 5000)
"""

import os
from pathlib import Path

BASE = Path(__file__).resolve().parent

CARPETA_DATOS = Path(os.environ.get("SARA_DATOS") or (BASE / "datos"))
RUTA_BD = CARPETA_DATOS / "sara.db"
CLAVE_SESION_ARCHIVO = CARPETA_DATOS / "clave_sesion.txt"
# Fotos del registro biométrico (una carpeta por persona), por si luego se quiere entrenar otro modelo.
CARPETA_FOTOS = CARPETA_DATOS / "fotos_registro"
GUARDAR_FOTOS = True

PUERTO = int(os.environ.get("SARA_PUERTO", "5000"))

# Registro biométrico: entre 4 y 6 fotos de la persona.
FOTOS_MINIMAS = 4
FOTOS_MAXIMAS = 6
# Las fotos del registro deben parecerse entre sí (misma persona)...
SIMILITUD_MISMA_PERSONA = 0.30
# ...y no parecerse a las de otra cuenta (rostro ya registrado).
SIMILITUD_DUPLICADO = 0.50
