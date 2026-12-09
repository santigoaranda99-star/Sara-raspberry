"""
equidad.py - Medición del brillo facial y corrección para equidad en tono de piel.

Descripción para el informe:
    La exposición automática de la cámara mide la escena completa. Con fondo
    claro o contraluz, el rostro queda subexpuesto, y esto afecta más a las
    pieles que reflejan menos luz. Por eso se mide el brillo (canal L del
    espacio LAB) SOLO en la zona central del rostro y, si sale de rango, se
    corrige el rostro antes de calcular el embedding:
        L < L_UMBRAL_BAJO  -> CLAHE sobre L + gamma < 1 (aclara)
        L > L_UMBRAL_ALTO  -> gamma > 1 (oscurece)

    PENDIENTE (módulo posterior): ajuste automático del EV con histéresis y
    modo de calibración en el punto de acceso real.
"""

import math

import cv2
import numpy as np

import config

NINGUNA, ACLARAR, OSCURECER = "ninguna", "CLAHE+gamma", "gamma inverso"

_LUTS = {}


def _lut_gamma(gamma):
    if gamma not in _LUTS:
        x = np.arange(256, dtype=np.float32) / 255.0
        _LUTS[gamma] = np.clip((x ** gamma) * 255.0, 0, 255).astype(np.uint8)
    return _LUTS[gamma]


def region_piel(bbox_xywh, forma, factor=config.FACTOR_ROI_PIEL):
    """Parte central del bounding box (piel), sin fondo ni cabello."""
    x, y, w, h = bbox_xywh
    alto, ancho = forma[:2]
    nw, nh = w * factor, h * factor
    x0 = int(max(0, x + (w - nw) / 2))
    y0 = int(max(0, y + (h - nh) / 2))
    return x0, y0, int(min(ancho, x0 + nw)), int(min(alto, y0 + nh))


def medir_l(frame_bgr, rect=None):
    """L medio (0-255) en la región dada o en todo el frame (reducido)."""
    if rect is not None:
        x0, y0, x1, y1 = rect
        region = frame_bgr[y0:y1, x0:x1]
    else:
        region = cv2.resize(frame_bgr, None, fx=0.25, fy=0.25, interpolation=cv2.INTER_AREA)
    if region.size == 0:
        return math.nan
    return float(cv2.cvtColor(region, cv2.COLOR_BGR2LAB)[:, :, 0].mean())


def decidir_correccion(l_facial):
    if math.isnan(l_facial):
        return NINGUNA
    if l_facial < config.L_UMBRAL_BAJO:
        return ACLARAR
    if l_facial > config.L_UMBRAL_ALTO:
        return OSCURECER
    return NINGUNA


def corregir(imagen_bgr, tipo):
    """Aplica la corrección a una imagen (normalmente el rostro alineado 112x112)."""
    if tipo == ACLARAR:
        lab = cv2.cvtColor(imagen_bgr, cv2.COLOR_BGR2LAB)
        clahe = cv2.createCLAHE(clipLimit=config.CLAHE_LIMITE,
                                tileGridSize=config.CLAHE_CUADRICULA)
        lab[:, :, 0] = clahe.apply(lab[:, :, 0])
        salida = cv2.cvtColor(lab, cv2.COLOR_LAB2BGR)
        return cv2.LUT(salida, _lut_gamma(config.GAMMA_BAJO))
    if tipo == OSCURECER:
        return cv2.LUT(imagen_bgr, _lut_gamma(config.GAMMA_ALTO))
    return imagen_bgr
