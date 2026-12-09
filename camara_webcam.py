"""
camara_webcam.py - Sustituto de CamaraPi para probar en un PC con webcam.

Solo para DESARROLLO mientras la Raspberry Pi no está conectada. Expone la
misma API pública que camara.CamaraPi (iniciar, detener, obtener_frame,
estado, mensaje, fps, ev, establecer_ev, ajustar_ev,
capturar_alta_resolucion), pero captura con cv2.VideoCapture.

Diferencias con la cámara real:
    - El EV se guarda pero se aplica como ajuste de brillo por software
      (la mayoría de webcams no permiten controlar la exposición de forma fiable).
    - No hay metadatos de exposición/ganancia (se muestran en 0).
    - La "alta resolución" es la máxima que acepte la webcam.

Privacidad (Ley 1581): este módulo tampoco escribe imágenes en disco.
"""

import logging
import os
import threading
import time

import cv2
import numpy as np

import config
from camara import EstadoCamara

log = logging.getLogger("sara.camara_webcam")


class CamaraWebcam:
    def __init__(self, indice=0, resolucion=None):
        self._indice = indice
        self._resolucion = tuple(resolucion or config.CAM_RESOLUCION_VIDEO)
        self._cap = None
        self._hilo = None
        self._parar = threading.Event()
        self._lock = threading.Lock()
        self._lock_cap = threading.Lock()
        self._frame = None
        self._numero_frame = 0
        self._t_ultimo = 0.0
        self._fps = 0.0
        self._estado = EstadoCamara.DETENIDA
        self._mensaje = ""
        self._ev = float(np.clip(config.EV_BASE, config.EV_MIN, config.EV_MAX))

    # ---------------- API pública (igual que CamaraPi) ----------------
    def iniciar(self):
        if self._hilo and self._hilo.is_alive():
            return
        self._parar.clear()
        self._hilo = threading.Thread(target=self._bucle, name="hilo-webcam", daemon=True)
        self._hilo.start()

    def detener(self):
        self._parar.set()
        if self._hilo:
            self._hilo.join(timeout=5)
        self._hilo = None

    def obtener_frame(self):
        with self._lock:
            return self._frame, self._numero_frame, {}

    @property
    def estado(self):
        with self._lock:
            return self._estado

    @property
    def mensaje(self):
        with self._lock:
            return self._mensaje

    @property
    def fps(self):
        with self._lock:
            return self._fps

    @property
    def resolucion(self):
        return self._resolucion

    @property
    def ev(self):
        with self._lock:
            return self._ev

    def establecer_ev(self, valor):
        valor = float(np.clip(float(valor), config.EV_MIN, config.EV_MAX))
        with self._lock:
            self._ev = valor
        return valor

    def ajustar_ev(self, delta):
        return self.establecer_ev(self.ev + delta)

    def capturar_alta_resolucion(self, cantidad=1, intervalo_s=0.0):
        if self.estado is not EstadoCamara.ACTIVA:
            return None
        frames = []
        with self._lock_cap:
            cap = self._cap
            cap.set(cv2.CAP_PROP_FRAME_WIDTH, config.CAM_RESOLUCION_REGISTRO[0])
            cap.set(cv2.CAP_PROP_FRAME_HEIGHT, config.CAM_RESOLUCION_REGISTRO[1])
            try:
                for i in range(max(1, int(cantidad))):
                    if i and intervalo_s:
                        time.sleep(intervalo_s)
                    ok, f = cap.read()
                    if not ok:
                        return None
                    frames.append(self._aplicar_ev(f))
            finally:
                cap.set(cv2.CAP_PROP_FRAME_WIDTH, self._resolucion[0])
                cap.set(cv2.CAP_PROP_FRAME_HEIGHT, self._resolucion[1])
        return frames

    def __enter__(self):
        self.iniciar()
        return self

    def __exit__(self, *exc):
        self.detener()
        return False

    # ---------------- Interno ----------------
    def _cambiar_estado(self, estado, mensaje):
        with self._lock:
            cambio = (estado, mensaje) != (self._estado, self._mensaje)
            self._estado, self._mensaje = estado, mensaje
        if cambio:
            log.info("Estado webcam: %s %s", estado.value, mensaje)

    def _abrir(self):
        self._cambiar_estado(EstadoCamara.CONECTANDO, "Buscando webcam...")
        backend = cv2.CAP_DSHOW if os.name == "nt" else cv2.CAP_ANY
        cap = cv2.VideoCapture(self._indice, backend)
        if not cap.isOpened():
            cap.release()
            self._cambiar_estado(EstadoCamara.DESCONECTADA,
                                 f"No se pudo abrir la webcam {self._indice}. "
                                 "¿Está conectada o la usa otro programa (Teams, Zoom)?")
            return False
        cap.set(cv2.CAP_PROP_FRAME_WIDTH, self._resolucion[0])
        cap.set(cv2.CAP_PROP_FRAME_HEIGHT, self._resolucion[1])
        self._cap = cap
        self._cambiar_estado(EstadoCamara.ACTIVA, "")
        return True

    def _aplicar_ev(self, frame):
        ev = self.ev
        if ev == 0:
            return frame
        # Simulación por software: cada +1 EV ~ duplica la luz (escala lineal aprox.)
        return cv2.convertScaleAbs(frame, alpha=2.0 ** ev, beta=0)

    def _bucle(self):
        while not self._parar.is_set():
            if self._cap is None and not self._abrir():
                self._parar.wait(config.CAM_REINTENTO_S)
                continue
            with self._lock_cap:
                ok, frame = self._cap.read()
            if not ok or frame is None:
                self._cap.release()
                self._cap = None
                with self._lock:
                    self._frame = None
                self._cambiar_estado(EstadoCamara.DESCONECTADA, "La webcam dejó de entregar imágenes.")
                self._parar.wait(config.CAM_REINTENTO_S)
                continue
            frame = self._aplicar_ev(frame)
            ahora = time.monotonic()
            with self._lock:
                if self._t_ultimo:
                    inst = 1.0 / max(ahora - self._t_ultimo, 1e-6)
                    self._fps = inst if self._fps == 0 else 0.9 * self._fps + 0.1 * inst
                self._t_ultimo = ahora
                self._frame = frame
                self._numero_frame += 1
        if self._cap is not None:
            self._cap.release()
            self._cap = None
        self._cambiar_estado(EstadoCamara.DETENIDA, "")
