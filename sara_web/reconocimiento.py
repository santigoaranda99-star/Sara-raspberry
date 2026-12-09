"""
reconocimiento.py - Rostro -> vector numérico (lo usan la página web y la Raspberry Pi).

  1. Detección con los Haar cascades de OpenCV (github.com/opencv/opencv/tree/4.x/data/haarcascades):
       haarcascade_frontalface_default.xml  -> dónde está la cara
       haarcascade_eye(_tree_eyeglasses).xml -> dónde están los ojos (para enderezar la cara)
     Los Haar cascades ya vienen entrenados: no hay que entrenarlos, solo cargarlos.
  2. Alineación: se gira y escala la cara para que los ojos queden en la posición estándar de 112x112.
  3. SFace (face_recognition_sface_2021dec.onnx) convierte la cara en un vector de 128 números.
     Ese vector es lo que se guarda en la base de datos. Dos vectores de la misma persona se parecen
     (similitud coseno alta); por eso una persona nueva funciona al instante, sin reentrenar.

IMPORTANTE: la página (registro) y la Raspberry (reconocimiento) usan EXACTAMENTE este mismo código,
así los vectores se pueden comparar.
"""

import threading
from pathlib import Path

import cv2
import numpy as np
import onnxruntime as ort

CARPETA = Path(__file__).resolve().parent / "modelos"
HAAR_CARA = CARPETA / "haarcascades" / "haarcascade_frontalface_default.xml"
HAAR_OJOS = CARPETA / "haarcascades" / "haarcascade_eye.xml"
HAAR_OJOS_GAFAS = CARPETA / "haarcascades" / "haarcascade_eye_tree_eyeglasses.xml"
MODELO_SFACE = CARPETA / "face_recognition_sface_2021dec.onnx"

ANCHO = 640                 # toda imagen se reduce a este ancho antes de analizar
# >= este valor: es la misma persona. SFace recomienda 0,363; se usa 0,55 (más estricto) porque en las
# pruebas del 2026-12-09 las personas registradas dieron entre 62 % y 83 % de coincidencia.
UMBRAL_SIMILITUD = 0.55

# Posición estándar de los ojos en la cara alineada de 112x112 (la que espera SFace).
OJOS_REFERENCIA = np.array([[38.2946, 51.6963], [73.5318, 51.5014]], dtype=np.float32)
# Si no se encuentran los ojos, posición típica dentro del recuadro de Haar (fracción del ancho/alto).
OJOS_ESTIMADOS = np.array([[0.31, 0.38], [0.69, 0.38]], dtype=np.float32)


class Rostro:
    __slots__ = ("caja", "ojos", "ojos_reales")

    def __init__(self, caja, ojos, ojos_reales):
        self.caja = tuple(int(v) for v in caja)   # x, y, ancho, alto
        self.ojos = ojos                           # [[x, y] ojo izquierdo de la imagen, [x, y] derecho]
        self.ojos_reales = ojos_reales             # False = posición estimada

    @property
    def ancho(self):
        return self.caja[2]


def _cargar_cascade(ruta):
    if not hasattr(cv2, "CascadeClassifier"):
        raise RuntimeError(f"OpenCV {cv2.__version__} no trae CascadeClassifier: instala opencv-python<5")
    c = cv2.CascadeClassifier(str(ruta))
    if c.empty():
        raise FileNotFoundError(f"No se pudo cargar {ruta}")
    return c


def reducir(bgr):
    """Imagen a 640 px de ancho (las fotos grandes se analizan igual que el video)."""
    h, w = bgr.shape[:2]
    if w == ANCHO:
        return bgr
    return cv2.resize(bgr, (ANCHO, int(h * ANCHO / w)), interpolation=cv2.INTER_AREA)


def brillo(bgr, caja):
    x, y, w, h = caja
    b, g, r = cv2.mean(bgr[y:y + h, x:x + w])[:3]
    return b * 0.114 + g * 0.587 + r * 0.299


def nitidez(bgr, caja):
    x, y, w, h = caja
    gris = cv2.cvtColor(bgr[y:y + h, x:x + w], cv2.COLOR_BGR2GRAY)
    return float(cv2.Laplacian(gris, cv2.CV_64F).var())


def similitud(a, b):
    return float(np.dot(a, b))


class Reconocedor:
    def __init__(self):
        if not MODELO_SFACE.exists():
            raise FileNotFoundError(f"Falta el modelo {MODELO_SFACE}")
        self._cara = _cargar_cascade(HAAR_CARA)
        self._ojos = _cargar_cascade(HAAR_OJOS)
        self._ojos_gafas = _cargar_cascade(HAAR_OJOS_GAFAS) if HAAR_OJOS_GAFAS.exists() else None
        op = ort.SessionOptions()
        op.log_severity_level = 3
        # 2 hilos y sin "spinning": deja núcleos libres en la Raspberry Pi (sin esto se satura al 100 %).
        op.intra_op_num_threads = 2
        op.inter_op_num_threads = 1
        op.add_session_config_entry("session.intra_op.allow_spinning", "0")
        op.add_session_config_entry("session.inter_op.allow_spinning", "0")
        self._sface = ort.InferenceSession(str(MODELO_SFACE), op, providers=["CPUExecutionProvider"])
        self._entrada = self._sface.get_inputs()[0].name
        self._lock = threading.Lock()
        self.descripcion = f"OpenCV {cv2.__version__} · Haar cascades + SFace"

    # ── 1. Detección ──
    def detectar(self, bgr, rapido=False):
        """Rostros (más grande primero) en una imagen de 640 px de ancho.

        rapido=True (video de la Raspberry): busca la cara en una copia a la mitad del tamaño
        con pasos más grandes (unas 3-4 veces más rápido) y solo devuelve la cara más grande.
        Los ojos se siguen buscando en la imagen completa, así la cara alineada y el vector
        salen igual que en el registro. El registro web usa rapido=False (más preciso).
        """
        gris = cv2.equalizeHist(cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY))
        minimo = max(60, bgr.shape[1] // 10)
        if not rapido:
            cajas = self._cara.detectMultiScale(gris, scaleFactor=1.1, minNeighbors=6, minSize=(minimo, minimo))
            rostros = [self._con_ojos(gris, tuple(c)) for c in (cajas if len(cajas) else [])]
            return sorted(rostros, key=lambda r: r.caja[2] * r.caja[3], reverse=True)

        h, w = gris.shape
        chico = cv2.resize(gris, (w // 2, h // 2), interpolation=cv2.INTER_AREA)
        cajas = self._cara.detectMultiScale(chico, scaleFactor=1.2, minNeighbors=5,
                                            minSize=(minimo // 2, minimo // 2))
        if not len(cajas):
            return []
        x, y, cw, ch = max(cajas, key=lambda c: c[2] * c[3])
        caja = (2 * x, 2 * y, min(2 * cw, w - 2 * x), min(2 * ch, h - 2 * y))
        return [self._con_ojos(gris, caja)]

    def _con_ojos(self, gris, caja):
        x, y, w, h = caja
        zona = gris[y + int(h * 0.15):y + int(h * 0.58), x:x + w]
        tam = max(12, w // 9)
        ojos = []
        for c in (self._ojos, self._ojos_gafas):
            if c is None:
                continue
            ojos = c.detectMultiScale(zona, scaleFactor=1.1, minNeighbors=5, minSize=(tam, tam), maxSize=(w // 2, w // 2))
            if len(ojos) >= 2:
                break
        izq = [o for o in ojos if o[0] + o[2] / 2 < w / 2]
        der = [o for o in ojos if o[0] + o[2] / 2 >= w / 2]
        if izq and der:
            a = max(izq, key=lambda o: o[2])
            b = max(der, key=lambda o: o[2])
            pa = [x + a[0] + a[2] / 2, y + int(h * 0.15) + a[1] + a[3] / 2]
            pb = [x + b[0] + b[2] / 2, y + int(h * 0.15) + b[1] + b[3] / 2]
            distancia = pb[0] - pa[0]
            # Ojos razonables: separados entre 25 % y 70 % del ancho de la cara y casi a la misma altura.
            if 0.25 * w < distancia < 0.7 * w and abs(pa[1] - pb[1]) < 0.25 * distancia:
                return Rostro(caja, np.array([pa, pb], np.float32), True)
        estimados = OJOS_ESTIMADOS * np.array([w, h], np.float32) + np.array([x, y], np.float32)
        return Rostro(caja, estimados, False)

    # ── 2. Alineación ──
    @staticmethod
    def alinear(bgr, r: Rostro):
        m, _ = cv2.estimateAffinePartial2D(r.ojos, OJOS_REFERENCIA)
        if m is None:
            x, y, w, h = r.caja
            return cv2.resize(bgr[y:y + h, x:x + w], (112, 112))
        return cv2.warpAffine(bgr, m, (112, 112), borderMode=cv2.BORDER_REPLICATE)

    # ── 3. Vector de 128 números ──
    def vector(self, bgr, r: Rostro):
        cara = self.alinear(bgr, r)
        blob = cv2.dnn.blobFromImage(cara, 1.0, (112, 112), (0, 0, 0), swapRB=True, crop=False)
        with self._lock:
            v = self._sface.run(None, {self._entrada: blob})[0].reshape(-1).astype(np.float32)
        n = np.linalg.norm(v)
        return v / n if n > 0 else v

    def revisar_foto(self, bgr):
        """Para el registro: (rostro, vector, problema). problema = "" si la foto sirve."""
        img = reducir(bgr)
        rostros = self.detectar(img)
        if not rostros:
            return None, None, "No se encontró un rostro"
        if len(rostros) > 1 and rostros[1].ancho > rostros[0].ancho * 0.6:
            return None, None, "Aparece más de una persona"
        r = rostros[0]
        if r.ancho < img.shape[1] * 0.15:
            return None, None, "La cara está muy lejos: acércate a la cámara"
        if brillo(img, r.caja) < 55:
            return None, None, "Hay poca luz: busca luz de frente"
        if nitidez(img, r.caja) < 20:
            return None, None, "La foto salió movida"
        return r, self.vector(img, r), ""
