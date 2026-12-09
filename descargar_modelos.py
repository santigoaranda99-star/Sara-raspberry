"""
descargar_modelos.py - Descarga los modelos buffalo_sc de InsightFace en ./modelos.

Uso:  python descargar_modelos.py
"""

import io
import ssl
import urllib.request
import zipfile

import config

URL = "https://github.com/deepinsight/insightface/releases/download/v0.7/buffalo_sc.zip"
NECESARIOS = (config.MODELO_DETECTOR.name, config.MODELO_RECONOCEDOR.name)


def main():
    config.DIRECTORIO_MODELOS.mkdir(parents=True, exist_ok=True)
    if all((config.DIRECTORIO_MODELOS / n).exists() for n in NECESARIOS):
        print("Los modelos ya están descargados en", config.DIRECTORIO_MODELOS)
        return
    print("Descargando", URL, "(~15 MB)...")
    with urllib.request.urlopen(URL, context=ssl.create_default_context(), timeout=120) as r:
        datos = r.read()
    with zipfile.ZipFile(io.BytesIO(datos)) as z:
        for nombre in NECESARIOS:
            destino = config.DIRECTORIO_MODELOS / nombre
            destino.write_bytes(z.read(nombre))
            print("  ->", destino)
    print("Listo.")


if __name__ == "__main__":
    main()
