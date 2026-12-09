"""
seguridad.py - Contraseñas y validaciones de las cuentas (port de Seguridad.cs).

Las contraseñas NUNCA se guardan en texto: se guarda un hash PBKDF2-SHA256 con sal aleatoria
con el mismo formato que la versión C# ("pbkdf2$iteraciones$sal$hash" en Base64), así una
base de datos creada por SARA.exe sigue funcionando aquí.
"""

import base64
import hashlib
import hmac
import os
import re

ITERACIONES = 120_000
TAM_SAL = 16
TAM_HASH = 32
LARGO_MINIMO_CLAVE = 8


def hash_clave(clave: str) -> str:
    sal = os.urandom(TAM_SAL)
    h = hashlib.pbkdf2_hmac("sha256", clave.encode("utf-8"), sal, ITERACIONES, TAM_HASH)
    return f"pbkdf2${ITERACIONES}${base64.b64encode(sal).decode()}${base64.b64encode(h).decode()}"


def verificar(clave: str, guardado: str | None) -> bool:
    if not guardado:
        return False
    p = guardado.split("$")
    if len(p) != 4 or p[0] != "pbkdf2" or not p[1].isdigit():
        return False
    try:
        sal = base64.b64decode(p[2])
        esperado = base64.b64decode(p[3])
    except ValueError:
        return False
    calculado = hashlib.pbkdf2_hmac("sha256", clave.encode("utf-8"), sal, int(p[1]), len(esperado))
    return hmac.compare_digest(calculado, esperado)


# ── Validaciones (devuelven "" si el dato es válido, o el mensaje de error) ──
def _nombre_valido(s: str) -> bool:
    # Igual que C#: ^[\p{L}][\p{L} '.-]{2,79}$
    return 3 <= len(s) <= 80 and s[0].isalpha() and all(c.isalpha() or c in " '.-" for c in s)


def validar_nombre(s: str) -> str:
    if not s:
        return "Ingresa tu nombre completo."
    if not _nombre_valido(s) or len(s.split()) < 2:
        return "Escribe tu nombre y apellido (solo letras)."
    return ""


def validar_documento(s: str) -> str:
    if not s:
        return "Ingresa tu número de documento."
    if not re.fullmatch(r"\d{6,11}", s):
        return "El número de documento debe tener entre 6 y 11 dígitos, sin puntos ni espacios."
    return ""


def validar_ficha(s: str) -> str:
    if not s:
        return "Ingresa tu número de ficha."
    if not re.fullmatch(r"\d{4,10}", s):
        return "El número de ficha solo lleva números (4 a 10 dígitos)."
    return ""


def validar_correo(s: str) -> str:
    if not s:
        return "Ingresa tu correo electrónico."
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]{2,}", s):
        return "El correo electrónico no es válido."
    return ""


def validar_usuario(s: str) -> str:
    if not s:
        return "Ingresa tu nombre de usuario."
    if not re.fullmatch(r"[A-Za-z0-9._-]{4,30}", s):
        return "El usuario debe tener de 4 a 30 caracteres (letras, números, punto, guion)."
    return ""


def validar_clave(clave: str, confirmacion: str) -> str:
    if len(clave) < LARGO_MINIMO_CLAVE:
        return f"La contraseña debe tener al menos {LARGO_MINIMO_CLAVE} caracteres."
    if not any(c.isalpha() for c in clave) or not any(c.isdigit() for c in clave):
        return "La contraseña debe combinar letras y números."
    if clave != confirmacion:
        return "Las contraseñas no coinciden."
    return ""
