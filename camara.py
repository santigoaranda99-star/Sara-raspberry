"""
camara.py - Captura de video con la Raspberry Pi Camera Module 2 (Sony IMX219).

Descripción para el informe:
    En Raspberry Pi OS (Bookworm y posteriores) la cámara CSI se gestiona con la
    pila libcamera. OpenCV no puede abrirla con cv2.VideoCapture(0), porque el
    sensor no entrega imágenes ya procesadas por un dispositivo V4L2 clásico:
    el procesamiento (balance de blancos, exposición, demosaico) lo hace el ISP
    de la Raspberry Pi a través de libcamera. Por eso la captura se hace con la
    biblioteca oficial Picamera2, que entrega cada frame como un arreglo NumPy
    listo para OpenCV e InsightFace.

Diseño:
    - Un hilo dedicado ("hilo de captura") es el ÚNICO que habla con la cámara.
      El resto del programa solo lee el último frame disponible con
      obtener_frame(). Así la interfaz nunca se congela esperando a la cámara.
    - Formato "RGB888": en Picamera2 significa bytes en orden B, G, R, que es
      el orden que usa OpenCV. No hace falta convertir color.
    - Robustez: si la cámara no existe, está ocupada o deja de entregar frames
      (timeout), el hilo la cierra, publica el estado DESCONECTADA con un
      mensaje claro y reintenta cada CAM_REINTENTO_S segundos. Ningún fallo de
      cámara detiene el programa.
    - Compensación de exposición: establecer_ev() cambia el ExposureValue de la
      exposición automática. La lógica que decide CUÁNDO cambiarlo (según el
      brillo facial, con histéresis) vive en equidad.py; este módulo solo
      aplica el valor, limitado al rango [EV_MIN, EV_MAX].
    - Privacidad (Ley 1581 de 2012): este módulo NUNCA escribe imágenes en
      disco. Los frames existen solo en memoria mientras se procesan.
"""

import logging
import os
import threading
import time
from enum import Enum

import numpy as np

import config

# Reduce los mensajes internos de libcamera en la consola (se puede
# sobreescribir exportando LIBCAMERA_LOG_LEVELS antes de ejecutar).
os.environ.setdefault("LIBCAMERA_LOG_LEVELS", "*:WARN")

try:
    from picamera2 import Picamera2
    _ERROR_IMPORTACION = None
except Exception as exc:  # ImportError u otro error de la pila libcamera
    Picamera2 = None
    _ERROR_IMPORTACION = exc

log = logging.getLogger("sara.camara")

# Metadatos de cada frame que se conservan (útiles para el análisis de equidad).
_CLAVES_METADATOS = (
    "ExposureTime",       # microsegundos
    "AnalogueGain",
    "DigitalGain",
    "Lux",                # estimación de iluminación de la escena
    "ColourTemperature",  # Kelvin
    "FrameDuration",      # microsegundos
)


class EstadoCamara(Enum):
    """Estados posibles de la cámara, consultables desde la interfaz."""
    DETENIDA = "DETENIDA"
    CONECTANDO = "CONECTANDO"
    ACTIVA = "ACTIVA"
    DESCONECTADA = "DESCONECTADA"


class CamaraPi:
    """Cámara CSI de la Raspberry Pi con captura en segundo plano y reconexión.

    Uso típico:
        cam = CamaraPi()
        cam.iniciar()
        frame, numero, metadatos = cam.obtener_frame()   # frame BGR o None
        ...
        cam.detener()

    También funciona como gestor de contexto: ``with CamaraPi() as cam: ...``
    """

    def __init__(self, resolucion=None, modo_sensor=None):
        """
        Args:
            resolucion: (ancho, alto) del flujo de video. Por defecto
                config.CAM_RESOLUCION_VIDEO.
            modo_sensor: (ancho, alto) del modo del sensor. Por defecto
                config.CAM_MODO_SENSOR (binning 2x2, campo de visión completo).
        """
        self._resolucion = tuple(resolucion or config.CAM_RESOLUCION_VIDEO)
        self._modo_sensor = tuple(modo_sensor or config.CAM_MODO_SENSOR)

        self._picam2 = None
        self._config_video = None
        self._hilo = None
        self._parar = threading.Event()
        self._lock = threading.Lock()  # protege los datos compartidos con otros hilos

        # Último frame disponible y sus datos
        self._frame = None
        self._metadatos = {}
        self._numero_frame = 0
        self._t_ultimo_frame = 0.0
        self._fps = 0.0

        self._estado = EstadoCamara.DETENIDA
        self._mensaje = ""

        # Compensación de exposición (EV)
        self._ev_pendiente = self._limitar_ev(config.EV_BASE)
        self._ev_aplicado = None

        # Captura de alta resolución (se atiende dentro del hilo de captura)
        self._lock_alta = threading.Lock()
        self._solicitud_alta = None          # dict con parámetros o None
        self._resultado_alta = None
        self._alta_lista = threading.Event()

        # Algunas versiones antiguas de Picamera2 no admiten wait=False
        self._soporta_wait = True

    # ------------------------------------------------------------------
    # API pública
    # ------------------------------------------------------------------
    def iniciar(self) -> None:
        """Arranca el hilo de captura. La conexión con la cámara se hace
        dentro del hilo, así que este método nunca bloquea ni falla."""
        if self._hilo and self._hilo.is_alive():
            return
        self._parar.clear()
        self._hilo = threading.Thread(target=self._bucle_captura,
                                      name="hilo-captura", daemon=True)
        self._hilo.start()
        log.info("Hilo de captura iniciado (video %dx%d, sensor %dx%d)",
                 *self._resolucion, *self._modo_sensor)

    def detener(self) -> None:
        """Detiene el hilo de captura y libera la cámara."""
        self._parar.set()
        if self._hilo:
            self._hilo.join(timeout=config.CAM_TIMEOUT_FRAME_S + 2)
        self._hilo = None
        log.info("Cámara detenida")

    def obtener_frame(self):
        """Devuelve el último frame capturado.

        Returns:
            (frame, numero_frame, metadatos)
            - frame: np.ndarray BGR (alto, ancho, 3) uint8, o None si no hay
              cámara activa. El hilo crea un arreglo nuevo por cada frame, así
              que el llamador puede dibujar sobre él sin afectar a nadie.
            - numero_frame: contador creciente; sirve para saber si el frame
              es nuevo respecto a la consulta anterior.
            - metadatos: dict con ExposureTime, AnalogueGain, Lux, etc.
        """
        with self._lock:
            return self._frame, self._numero_frame, dict(self._metadatos)

    @property
    def estado(self) -> EstadoCamara:
        with self._lock:
            return self._estado

    @property
    def mensaje(self) -> str:
        """Mensaje legible del último problema de cámara (vacío si todo va bien)."""
        with self._lock:
            return self._mensaje

    @property
    def fps(self) -> float:
        """Cuadros por segundo reales entregados por la cámara (promedio móvil)."""
        with self._lock:
            return self._fps

    @property
    def resolucion(self) -> tuple:
        return self._resolucion

    @property
    def ev(self) -> float:
        """Compensación de exposición solicitada actualmente."""
        with self._lock:
            return self._ev_pendiente

    def establecer_ev(self, valor: float) -> float:
        """Fija la compensación de exposición (ExposureValue de libcamera).

        EV positivo = imagen más clara; cada +1 duplica aproximadamente la
        exposición. El valor se limita a [EV_MIN, EV_MAX] y se aplica en el
        siguiente frame.

        Returns:
            El valor efectivamente aceptado (tras limitar al rango).
        """
        valor = self._limitar_ev(valor)
        with self._lock:
            self._ev_pendiente = valor
        return valor

    def ajustar_ev(self, delta: float) -> float:
        """Suma ``delta`` al EV actual (p. ej. +EV_PASO o -EV_PASO)."""
        return self.establecer_ev(self.ev + delta)

    def capturar_alta_resolucion(self, cantidad: int = 1, intervalo_s: float = 0.0):
        """Captura ``cantidad`` frames a resolución máxima (3280x2464).

        Se usa en el registro de usuarios. Mientras dura la captura el flujo de
        video se pausa (la cámara cambia de modo y luego vuelve al de video).
        Los frames NO se guardan en disco: se devuelven en memoria para extraer
        el embedding y luego se descartan (Ley 1581).

        Args:
            cantidad: número de frames a capturar.
            intervalo_s: pausa entre frames (para pedir un leve movimiento de
                cabeza entre capturas).

        Returns:
            Lista de np.ndarray BGR, o None si la cámara no está activa o falló.
        """
        if self.estado is not EstadoCamara.ACTIVA:
            log.warning("Captura de alta resolución pedida sin cámara activa")
            return None
        espera = (config.CAM_TIMEOUT_CAPTURA_ALTA_S
                  + cantidad * (intervalo_s + config.CAM_TIMEOUT_FRAME_S))
        with self._lock_alta:  # una solicitud a la vez
            self._alta_lista.clear()
            self._resultado_alta = None
            with self._lock:
                self._solicitud_alta = {"cantidad": max(1, int(cantidad)),
                                        "intervalo_s": max(0.0, float(intervalo_s))}
            if not self._alta_lista.wait(timeout=espera):
                log.error("Timeout esperando la captura de alta resolución")
                return None
            return self._resultado_alta

    def __enter__(self):
        self.iniciar()
        return self

    def __exit__(self, *exc):
        self.detener()
        return False

    # ------------------------------------------------------------------
    # Hilo de captura
    # ------------------------------------------------------------------
    def _bucle_captura(self) -> None:
        """Bucle principal del hilo: conectar, capturar, reconectar si falla."""
        while not self._parar.is_set():
            if self._picam2 is None:
                if not self._abrir():
                    log.info("Nuevo intento de conexión en %.0f s", config.CAM_REINTENTO_S)
                    self._parar.wait(config.CAM_REINTENTO_S)
                    continue
            try:
                self._aplicar_ev_pendiente()
                with self._lock:
                    solicitud = self._solicitud_alta
                    self._solicitud_alta = None
                if solicitud:
                    self._atender_captura_alta(**solicitud)
                self._capturar_un_frame()
            except TimeoutError:
                self._fallo("La cámara dejó de entregar imágenes (timeout). "
                            "Revise el cable plano CSI.")
            except Exception as exc:
                log.exception("Error en el hilo de captura")
                self._fallo(self._explicar_error(exc))
        self._cerrar()
        self._cambiar_estado(EstadoCamara.DETENIDA, "")

    def _abrir(self) -> bool:
        """Intenta abrir y configurar la cámara. Devuelve True si quedó activa."""
        self._cambiar_estado(EstadoCamara.CONECTANDO, "Buscando cámara...")
        if Picamera2 is None:
            self._cambiar_estado(
                EstadoCamara.DESCONECTADA,
                f"Picamera2 no está disponible ({_ERROR_IMPORTACION}). "
                "Instale python3-picamera2 por apt y use un entorno virtual "
                "creado con --system-site-packages.")
            return False

        picam2 = None
        try:
            camaras = Picamera2.global_camera_info()
            if not camaras:
                raise RuntimeError("SIN_CAMARA")
            ev_inicial = self.ev
            picam2 = Picamera2(config.CAM_INDICE)
            cfg = picam2.create_video_configuration(
                main={"size": self._resolucion, "format": config.CAM_FORMATO},
                raw={"size": self._modo_sensor},
                buffer_count=config.CAM_BUFFERS,
                controls=self._controles_base(ev_inicial),
            )
            picam2.configure(cfg)
            picam2.start()

            self._picam2 = picam2
            self._config_video = cfg
            self._ev_aplicado = ev_inicial
            self._t_ultimo_frame = 0.0
            modelo = camaras[config.CAM_INDICE].get("Model", "desconocido")
            log.info("Cámara conectada: sensor %s, modo sensor %s, video %s",
                     modelo, cfg.get("raw", {}).get("size"), cfg["main"]["size"])
            self._cambiar_estado(EstadoCamara.ACTIVA, "")
            return True
        except Exception as exc:
            if picam2 is not None:
                try:
                    picam2.close()
                except Exception:
                    pass
            self._cambiar_estado(EstadoCamara.DESCONECTADA, self._explicar_error(exc))
            return False

    def _controles_base(self, ev: float) -> dict:
        """Controles de libcamera comunes a los modos de video y de registro."""
        return {
            "AeEnable": True,
            "AwbEnable": True,
            "AeMeteringMode": config.CAM_MEDICION_AE,
            "FrameDurationLimits": config.CAM_LIMITES_DURACION_FRAME_US,
            "ExposureValue": ev,
        }

    def _ejecutar(self, funcion, *args, timeout: float):
        """Ejecuta una operación de Picamera2 con límite de tiempo.

        Picamera2 permite lanzar la operación con wait=False (devuelve un
        "job") y esperar su resultado con timeout. Así, si la cámara se cuelga,
        se detecta en vez de bloquear el hilo para siempre.
        """
        if self._soporta_wait:
            try:
                job = funcion(*args, wait=False)
            except TypeError:
                self._soporta_wait = False
                log.warning("Esta versión de Picamera2 no admite wait=False: "
                            "la detección de cámara colgada queda desactivada. "
                            "Actualice con: sudo apt install --only-upgrade python3-picamera2")
            else:
                return job.get_result(timeout=timeout)
        return funcion(*args)

    def _capturar_un_frame(self) -> None:
        """Captura un frame con sus metadatos y lo publica para los demás hilos."""
        request = self._ejecutar(self._picam2.capture_request,
                                 timeout=config.CAM_TIMEOUT_FRAME_S)
        try:
            frame = request.make_array("main")   # copia propia en memoria
            meta = request.get_metadata()
        finally:
            request.release()  # devuelve el buffer a la cámara (obligatorio)

        ahora = time.monotonic()
        with self._lock:
            if self._t_ultimo_frame:
                dt = ahora - self._t_ultimo_frame
                if dt > 0:
                    instantaneo = 1.0 / dt
                    self._fps = (instantaneo if self._fps == 0
                                 else 0.9 * self._fps + 0.1 * instantaneo)
            self._t_ultimo_frame = ahora
            self._frame = frame
            self._metadatos = {k: meta[k] for k in _CLAVES_METADATOS if k in meta}
            self._numero_frame += 1

    def _aplicar_ev_pendiente(self) -> None:
        """Envía a la cámara el EV solicitado si cambió."""
        with self._lock:
            ev = self._ev_pendiente
        if ev != self._ev_aplicado:
            self._picam2.set_controls({"ExposureValue": ev})
            self._ev_aplicado = ev
            log.info("Compensación de exposición aplicada: EV %+.1f", ev)

    def _atender_captura_alta(self, cantidad: int, intervalo_s: float) -> None:
        """Cambia a modo de máxima resolución, captura y vuelve al modo video."""
        frames = None
        t0 = time.monotonic()
        try:
            cfg_alta = self._picam2.create_still_configuration(
                main={"size": config.CAM_RESOLUCION_REGISTRO, "format": config.CAM_FORMATO},
                buffer_count=1,
                controls=self._controles_base(self._ev_aplicado),
            )
            self._picam2.switch_mode(cfg_alta)
            try:
                frames = []
                for i in range(cantidad):
                    if i and intervalo_s:
                        time.sleep(intervalo_s)
                    frames.append(self._ejecutar(self._picam2.capture_array, "main",
                                                 timeout=config.CAM_TIMEOUT_CAPTURA_ALTA_S))
            finally:
                self._picam2.switch_mode(self._config_video)
            log.info("Captura alta resolución: %d frame(s) %s en %.2f s",
                     len(frames), frames[0].shape if frames else "-",
                     time.monotonic() - t0)
        except Exception:
            frames = None
            raise  # el bucle principal reconectará la cámara
        finally:
            self._resultado_alta = frames
            self._alta_lista.set()

    def _fallo(self, mensaje: str) -> None:
        """Marca la cámara como desconectada, la libera y espera para reintentar."""
        self._cerrar()
        with self._lock:
            self._frame = None
            self._fps = 0.0
        self._cambiar_estado(EstadoCamara.DESCONECTADA, mensaje)
        log.info("Nuevo intento de conexión en %.0f s", config.CAM_REINTENTO_S)
        self._parar.wait(config.CAM_REINTENTO_S)

    def _cerrar(self) -> None:
        """Libera la cámara sin propagar errores."""
        picam2, self._picam2 = self._picam2, None
        if picam2 is None:
            return
        for metodo in (picam2.stop, picam2.close):
            try:
                metodo()
            except Exception as exc:
                log.debug("Error al liberar la cámara (%s): %s", metodo.__name__, exc)

    # ------------------------------------------------------------------
    # Utilidades
    # ------------------------------------------------------------------
    def _cambiar_estado(self, estado: EstadoCamara, mensaje: str) -> None:
        with self._lock:
            cambio = (estado != self._estado) or (mensaje != self._mensaje)
            self._estado, self._mensaje = estado, mensaje
        if cambio:
            nivel = logging.WARNING if estado is EstadoCamara.DESCONECTADA else logging.INFO
            log.log(nivel, "Estado de cámara: %s %s", estado.value,
                    f"- {mensaje}" if mensaje else "")

    @staticmethod
    def _limitar_ev(valor: float) -> float:
        return float(np.clip(float(valor), config.EV_MIN, config.EV_MAX))

    @staticmethod
    def _explicar_error(exc: Exception) -> str:
        """Traduce errores técnicos frecuentes a mensajes claros en español."""
        texto = str(exc)
        if texto == "SIN_CAMARA" or isinstance(exc, IndexError):
            return ("No se detecta ninguna cámara CSI. Revise el cable plano "
                    "(contactos metálicos hacia el conector correcto) y ejecute "
                    "'rpicam-hello --list-cameras'.")
        if "busy" in texto.lower():
            return ("La cámara está ocupada por otro programa. Cierre "
                    "rpicam-hello u otra instancia de este sistema.")
        return f"Error de cámara: {type(exc).__name__}: {texto}"
