"""
camara.py - Lee la cámara en un hilo aparte y deja siempre disponible el último cuadro (BGR).

  · En la Raspberry Pi usa Picamera2 (Camera Module 2 por el conector CSI).
    El formato "RGB888" de Picamera2 entrega los bytes en orden B, G, R: justo lo que usa OpenCV.
  · Si Picamera2 no está (por ejemplo en Windows) o falla, usa cv2.VideoCapture (webcam USB).
  · Si la cámara se desconecta, reintenta cada 3 s sin cerrar el programa.
"""

import logging
import os
import threading
import time

import cv2

os.environ.setdefault("LIBCAMERA_LOG_LEVELS", "*:WARN")
log = logging.getLogger("sara.camara")


class Camara:
    # 640x480: es el tamaño con que se analiza todo (reconocimiento.ANCHO = 640), así que
    # pedir más resolución solo obliga a reducir cada cuadro y vuelve lenta la Raspberry.
    def __init__(self, fuente="auto", indice=0, resolucion=(640, 480)):
        self.fuente = fuente            # "auto" | "pi" | "webcam"
        self.indice = indice
        self.resolucion = tuple(resolucion)
        self.estado = "Encendiendo cámara…"
        self.tipo = ""
        self.fps = 0.0
        self._frame = None
        self._n = 0
        self._lock = threading.Lock()
        self._parar = threading.Event()
        self._hilo = None

    # ── API ──
    def iniciar(self):
        self._hilo = threading.Thread(target=self._bucle, name="camara", daemon=True)
        self._hilo.start()
        return self

    def leer(self):
        """(numero_de_cuadro, cuadro BGR) del último cuadro, o (n, None) si aún no hay."""
        with self._lock:
            return self._n, self._frame

    def detener(self):
        self._parar.set()
        if self._hilo:
            self._hilo.join(timeout=3)

    # ── Interno ──
    def _publicar(self, frame):
        with self._lock:
            self._frame = frame
            self._n += 1

    def _bucle(self):
        while not self._parar.is_set():
            abierta = False
            if self.fuente in ("auto", "pi"):
                abierta = self._usar_picamera2()
            if not abierta and not self._parar.is_set() and self.fuente in ("auto", "webcam"):
                abierta = self._usar_webcam()
            if not self._parar.is_set():
                if not abierta:
                    self.estado = self.estado if self.estado.startswith("Sin cámara") else "Sin cámara: revisa la conexión"
                self._parar.wait(3)

    def _usar_picamera2(self):
        try:
            from picamera2 import Picamera2
        except Exception as exc:
            if self.fuente == "pi":
                self.estado = f"Sin cámara: Picamera2 no está instalado ({exc})"
            return False
        cam = None
        try:
            cam = Picamera2()
            main = {"size": self.resolucion, "format": "RGB888"}
            try:
                # Modo 1640x1232 del sensor IMX219: campo de visión completo (binning 2x2).
                # Sin esto, al pedir 640x480 libcamera elige un modo recortado (ve menos).
                cfg = cam.create_video_configuration(main=main, raw={"size": (1640, 1232)}, buffer_count=4)
                cam.configure(cfg)
            except Exception as exc:
                log.info("Modo 1640x1232 no disponible (%s); se usa el modo por defecto", exc)
                cam.configure(cam.create_video_configuration(main=main, buffer_count=4))
            cam.start()
            self.tipo = "Raspberry Pi Camera (Picamera2)"
            self.estado = "Cámara activa"
            log.info("Cámara Picamera2 iniciada %s", self.resolucion)
            self._contar(lambda: cam.capture_array("main"))
            return True
        except Exception as exc:
            self.estado = f"Sin cámara: {exc}"
            log.warning("Picamera2 falló: %s", exc)
            return False
        finally:
            if cam is not None:
                try:
                    cam.stop()
                    cam.close()
                except Exception:
                    pass

    def _usar_webcam(self):
        backend = cv2.CAP_DSHOW if os.name == "nt" else cv2.CAP_ANY
        cap = cv2.VideoCapture(self.indice, backend)
        if not cap.isOpened():
            cap.release()
            self.estado = f"Sin cámara: no se pudo abrir la cámara {self.indice}"
            return False
        cap.set(cv2.CAP_PROP_FRAME_WIDTH, self.resolucion[0])
        cap.set(cv2.CAP_PROP_FRAME_HEIGHT, self.resolucion[1])
        self.tipo = f"Webcam {self.indice} (OpenCV)"
        self.estado = "Cámara activa"

        def leer():
            ok, f = cap.read()
            if not ok:
                raise RuntimeError("la webcam dejó de entregar imágenes")
            return f
        try:
            self._contar(leer)
            return True
        except Exception as exc:
            self.estado = f"Sin cámara: {exc}"
            return False
        finally:
            cap.release()

    def _contar(self, leer):
        """Lee cuadros hasta que se pida parar (o falle la cámara, que lanza excepción)."""
        t0, n = time.time(), 0
        while not self._parar.is_set():
            self._publicar(leer())
            n += 1
            if time.time() - t0 >= 1:
                self.fps, t0, n = n / (time.time() - t0), time.time(), 0
