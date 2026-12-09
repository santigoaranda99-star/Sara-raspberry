"""
vision.py - Detección (SCRFD) y reconocimiento facial (ArcFace) con onnxruntime.

Descripción para el informe:
    Se usan los modelos del paquete "buffalo_sc" de InsightFace:
      - det_500m.onnx (SCRFD-500M): detecta rostros y 5 puntos faciales
        (ojos, nariz, comisuras de la boca).
      - w600k_mbf.onnx (ArcFace con MobileFaceNet): convierte un rostro
        alineado de 112x112 en un vector ("embedding") de 512 números. Dos
        fotos de la misma persona dan vectores con similitud coseno alta.
    Se ejecutan directamente con onnxruntime (sin la librería insightface),
    lo que funciona igual en Windows y en la Raspberry Pi.

Privacidad (Ley 1581): este módulo no guarda imágenes; solo procesa en memoria.
"""

import logging
import time

import cv2
import numpy as np
import onnxruntime as ort

import config

log = logging.getLogger("sara.vision")

# Posición estándar de los 5 puntos en un rostro alineado de 112x112 (ArcFace).
_PLANTILLA_ARCFACE = np.array([
    [38.2946, 51.6963], [73.5318, 51.5014], [56.0252, 71.7366],
    [41.5493, 92.3655], [70.7299, 92.2041]], dtype=np.float32)


def _sesion(ruta):
    if not ruta.exists():
        raise FileNotFoundError(
            f"No se encuentra el modelo {ruta}. Descárguelo con: python descargar_modelos.py")
    opciones = ort.SessionOptions()
    opciones.log_severity_level = 3
    opciones.intra_op_num_threads = config.ONNX_HILOS
    opciones.inter_op_num_threads = 1
    # Sin "spinning": los hilos duermen al terminar en vez de consumir CPU esperando.
    opciones.add_session_config_entry("session.intra_op.allow_spinning", "0")
    opciones.add_session_config_entry("session.inter_op.allow_spinning", "0")
    return ort.InferenceSession(str(ruta), opciones, providers=["CPUExecutionProvider"])


class Rostro:
    """Un rostro detectado."""
    __slots__ = ("bbox", "puntos", "confianza")

    def __init__(self, bbox, puntos, confianza):
        self.bbox = bbox            # np.array [x1, y1, x2, y2] en píxeles del frame
        self.puntos = puntos        # np.array (5, 2)
        self.confianza = confianza  # 0-1

    @property
    def area(self):
        x1, y1, x2, y2 = self.bbox
        return max(0.0, x2 - x1) * max(0.0, y2 - y1)

    def como_xywh(self):
        x1, y1, x2, y2 = self.bbox.astype(int)
        return int(x1), int(y1), int(x2 - x1), int(y2 - y1)


class DetectorSCRFD:
    def __init__(self, ruta=None, tam_entrada=None, umbral=None):
        self._sesion = _sesion(ruta or config.MODELO_DETECTOR)
        self._entrada = self._sesion.get_inputs()[0].name
        self._salidas = [o.name for o in self._sesion.get_outputs()]
        n = len(self._salidas)
        if n not in (6, 9, 10, 15):
            raise RuntimeError(f"Modelo SCRFD con {n} salidas no soportado")
        self._fmc = 3 if n in (6, 9) else 5
        self._pasos = [8, 16, 32] if self._fmc == 3 else [8, 16, 32, 64, 128]
        self._anclas = 2 if self._fmc == 3 else 1
        self._con_puntos = n in (9, 15)
        self.tam_entrada = tuple(tam_entrada or config.DET_TAM_ENTRADA)
        self.umbral = umbral if umbral is not None else config.DET_UMBRAL
        self._centros = {}

    def detectar(self, frame_bgr):
        """Devuelve la lista de Rostro ordenada de mayor a menor tamaño."""
        ancho_in, alto_in = self.tam_entrada
        alto, ancho = frame_bgr.shape[:2]
        # Redimensiona conservando proporción y rellena con negro (letterbox)
        if alto / ancho > alto_in / ancho_in:
            nuevo_alto, nuevo_ancho = alto_in, int(alto_in * ancho / alto)
        else:
            nuevo_ancho, nuevo_alto = ancho_in, int(ancho_in * alto / ancho)
        escala = nuevo_alto / alto
        lienzo = np.zeros((alto_in, ancho_in, 3), np.uint8)
        lienzo[:nuevo_alto, :nuevo_ancho] = cv2.resize(frame_bgr, (nuevo_ancho, nuevo_alto))
        blob = cv2.dnn.blobFromImage(lienzo, 1.0 / 128, (ancho_in, alto_in),
                                     (127.5, 127.5, 127.5), swapRB=True)
        salidas = self._sesion.run(self._salidas, {self._entrada: blob})

        puntajes, cajas, puntos = [], [], []
        for i, paso in enumerate(self._pasos):
            p = salidas[i].reshape(-1)
            d_caja = salidas[i + self._fmc].reshape(-1, 4) * paso
            clave = (alto_in // paso, ancho_in // paso, paso)
            centros = self._centros.get(clave)
            if centros is None:
                filas, columnas = clave[0], clave[1]
                centros = np.stack(np.mgrid[:filas, :columnas][::-1], axis=-1)
                centros = (centros * paso).reshape(-1, 2).astype(np.float32)
                if self._anclas > 1:
                    centros = np.repeat(centros, self._anclas, axis=0)
                self._centros[clave] = centros
            sel = np.where(p >= self.umbral)[0]
            if sel.size == 0:
                continue
            c = centros[sel]
            d = d_caja[sel]
            cajas.append(np.stack([c[:, 0] - d[:, 0], c[:, 1] - d[:, 1],
                                   c[:, 0] + d[:, 2], c[:, 1] + d[:, 3]], axis=-1))
            puntajes.append(p[sel])
            if self._con_puntos:
                d_pt = salidas[i + 2 * self._fmc].reshape(-1, 10)[sel] * paso
                pts = np.empty((sel.size, 5, 2), np.float32)
                pts[:, :, 0] = c[:, 0:1] + d_pt[:, 0::2]
                pts[:, :, 1] = c[:, 1:2] + d_pt[:, 1::2]
                puntos.append(pts)
        if not puntajes:
            return []
        puntajes = np.concatenate(puntajes)
        cajas = np.concatenate(cajas) / escala
        puntos = np.concatenate(puntos) / escala if puntos else None

        xywh = [[float(x1), float(y1), float(x2 - x1), float(y2 - y1)] for x1, y1, x2, y2 in cajas]
        indices = cv2.dnn.NMSBoxes(xywh, puntajes.tolist(), self.umbral, config.DET_UMBRAL_NMS)
        rostros = [Rostro(cajas[k], puntos[k] if puntos is not None else None, float(puntajes[k]))
                   for k in np.array(indices).reshape(-1)]
        return sorted(rostros, key=lambda r: r.area, reverse=True)


class ReconocedorArcFace:
    def __init__(self, ruta=None):
        self._sesion = _sesion(ruta or config.MODELO_RECONOCEDOR)
        self._entrada = self._sesion.get_inputs()[0].name

    @staticmethod
    def alinear(frame_bgr, puntos):
        """Recorta y endereza el rostro a 112x112 usando los 5 puntos faciales."""
        matriz, _ = cv2.estimateAffinePartial2D(puntos.astype(np.float32), _PLANTILLA_ARCFACE,
                                                method=cv2.LMEDS)
        return cv2.warpAffine(frame_bgr, matriz, (112, 112), borderValue=0)

    def embedding(self, rostro_alineado_bgr):
        """Vector de 512 dimensiones normalizado (norma 1)."""
        blob = cv2.dnn.blobFromImage(rostro_alineado_bgr, 1.0 / 127.5, (112, 112),
                                     (127.5, 127.5, 127.5), swapRB=True)
        v = self._sesion.run(None, {self._entrada: blob})[0][0]
        return v / (np.linalg.norm(v) + 1e-9)


def estimar_pose(puntos):
    """Estimación aproximada del giro de la cabeza a partir de los 5 puntos.

    Returns:
        (giro, inclinacion)
        - giro (yaw): 0 de frente; crece en valor absoluto al girar a un lado
          (aprox. 0.3 = 17 grados, 0.6 = 30 grados, 1.0 = 45 grados). El signo
          indica hacia qué lado.
        - inclinacion (pitch): posición vertical de la nariz entre ojos y boca
          (~0.5 de frente). Cambia al mirar arriba/abajo; se compara contra el
          valor de frente de la misma persona.
    """
    ojo_i, ojo_d, nariz, boca_i, boca_d = puntos
    dist_i = nariz[0] - ojo_i[0]
    dist_d = ojo_d[0] - nariz[0]
    giro = float((dist_i - dist_d) / max(abs(dist_i) + abs(dist_d), 1e-6))
    y_ojos = (ojo_i[1] + ojo_d[1]) / 2
    y_boca = (boca_i[1] + boca_d[1]) / 2
    inclinacion = float((nariz[1] - y_ojos) / max(y_boca - y_ojos, 1e-6))
    return giro, inclinacion


def nitidez(imagen_bgr):
    """Varianza del Laplaciano: valores bajos = imagen borrosa (movimiento)."""
    gris = cv2.cvtColor(imagen_bgr, cv2.COLOR_BGR2GRAY)
    return float(cv2.Laplacian(gris, cv2.CV_64F).var())


def similitud(a, b):
    """Similitud coseno entre embeddings normalizados (-1 a 1)."""
    return float(np.dot(a, b))


def medir_tiempo(funcion, *args):
    t0 = time.perf_counter()
    r = funcion(*args)
    return r, (time.perf_counter() - t0) * 1000.0
