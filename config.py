"""
config.py - Parámetros de configuración centralizados del sistema SARA.

Proyecto formativo SENA: control de acceso por reconocimiento facial.

Todos los valores ajustables del sistema viven en este archivo para que
puedan modificarse sin tocar la lógica de los demás módulos. Este archivo
irá creciendo módulo por módulo; por ahora contiene la sección de cámara,
los valores iniciales de equidad (brillo facial / EV) y el logging.

Los valores de la sección de EQUIDAD son valores de partida: el modo de
calibración (equidad.py, módulo posterior) los medirá en el punto de acceso
real y los guardará en un archivo de calibración que tendrá prioridad.
"""

import logging
from pathlib import Path

# ---------------------------------------------------------------------------
# Rutas
# ---------------------------------------------------------------------------
DIRECTORIO_BASE = Path(__file__).resolve().parent
ARCHIVO_LOG = DIRECTORIO_BASE / "debug.log"

# ---------------------------------------------------------------------------
# Cámara (Raspberry Pi Camera Module 2 - Sony IMX219, enfoque fijo)
# ---------------------------------------------------------------------------
CAM_INDICE = 0

# Resolución del flujo de video que recibe el programa. Se usa 4:3 para
# conservar el campo de visión completo del sensor. 640x480 porque en la
# Raspberry Pi 4 a 1280x960 se saturaban los 4 núcleos (copiar, reducir y
# dibujar cada cuadro). Si sobra CPU y se necesita más detalle: (1280, 960).
CAM_RESOLUCION_VIDEO = (640, 480)

# Modo del sensor IMX219: 1640x1232 es el modo "binning 2x2", que usa todo el
# campo de visión y reúne la luz de 4 píxeles en 1 (menos ruido en poca luz,
# lo que beneficia directamente a rostros que reflejan menos luz).
CAM_MODO_SENSOR = (1640, 1232)

# Resolución máxima del sensor, usada solo en el registro de usuarios.
CAM_RESOLUCION_REGISTRO = (3280, 2464)

# "RGB888" en Picamera2 = bytes en orden B, G, R -> compatible directo con OpenCV.
CAM_FORMATO = "RGB888"

# Límites de duración de frame en microsegundos (mín, máx).
# 33333 us = 30 FPS; 66666 us = 15 FPS. Permitir bajar hasta 15 FPS deja que la
# exposición automática use tiempos de exposición más largos en poca luz en vez
# de subir solo la ganancia (que agrega ruido y degrada el embedding).
CAM_LIMITES_DURACION_FRAME_US = (33333, 66666)

# Modo de medición de la exposición automática (AeMeteringMode de libcamera):
# 0 = CentreWeighted (ponderado al centro), 1 = Spot, 2 = Matrix.
# Ponderado al centro reduce (no elimina) la subexposición del rostro en contraluz.
CAM_MEDICION_AE = 0

CAM_BUFFERS = 4                 # buffers del flujo de video
CAM_TIMEOUT_FRAME_S = 3.0       # sin frame en este tiempo -> cámara caída
CAM_TIMEOUT_CAPTURA_ALTA_S = 8.0
CAM_REINTENTO_S = 5.0           # espera entre intentos de reconexión

# ---------------------------------------------------------------------------
# Equidad en tono de piel (valores iniciales; la calibración los sobreescribe)
# ---------------------------------------------------------------------------
# Escala de L: OpenCV con imágenes de 8 bits entrega L en 0-255 (no 0-100).
L_UMBRAL_BAJO = 90      # L facial < 90  -> CLAHE + gamma 0.7-0.8 en el rostro
L_UMBRAL_ALTO = 200     # L facial > 200 -> gamma inverso + reducir EV

# Fracción central del bounding box usada para medir el brillo de la PIEL.
# Los bordes del bounding box incluyen fondo y cabello: en contraluz el fondo
# claro inflaría el valor medido y ocultaría la subexposición del rostro.
FACTOR_ROI_PIEL = 0.6

EV_BASE = 0.0
EV_MIN = -3.0
EV_MAX = 3.0
EV_PASO = 0.5

# Corrección aplicada al rostro según su brillo (módulo equidad.py)
GAMMA_BAJO = 0.75           # gamma < 1 aclara (rostro subexpuesto)
GAMMA_ALTO = 1.3            # gamma > 1 oscurece (rostro sobreexpuesto)
CLAHE_LIMITE = 2.0          # clipLimit de CLAHE
CLAHE_CUADRICULA = (8, 8)   # tileGridSize de CLAHE

# ---------------------------------------------------------------------------
# Modelos de visión (InsightFace "buffalo_sc", ejecutados con onnxruntime)
# ---------------------------------------------------------------------------
DIRECTORIO_MODELOS = DIRECTORIO_BASE / "modelos"
MODELO_DETECTOR = DIRECTORIO_MODELOS / "det_500m.onnx"      # SCRFD-500M
MODELO_RECONOCEDOR = DIRECTORIO_MODELOS / "w600k_mbf.onnx"  # ArcFace MobileFaceNet

# Tamaño de entrada del detector. 640 detecta rostros más lejanos; en la
# Raspberry Pi, si el FPS es bajo, usar (320, 320) (rostros más cercanos).
DET_TAM_ENTRADA = (320, 320)   # 4 veces menos cálculo que (640, 640); detecta hasta ~1,5 m

# Hilos de onnxruntime por modelo. Por defecto usa todos los núcleos y los deja
# "girando en vacío" esperando trabajo, lo que dejaba la Raspberry al 100 % y sin
# CPU para la cámara, la ventana y el VNC. 2 hilos deja núcleos libres.
ONNX_HILOS = 2

# Video y análisis van por separado: la ventana muestra el video en vivo (~20 cuadros/s)
# y el reconocimiento analiza como máximo PROC_FPS_MAX cuadros/s del mismo video.
# Analizar más seguido no mejora el resultado y satura la Raspberry Pi.
PROC_FPS_MAX = 8
INTERFAZ_REPINTAR_MS = 50
DET_UMBRAL = 0.5            # confianza mínima de detección
DET_UMBRAL_NMS = 0.4

# Similitud coseno mínima para aceptar una identidad (0-1). Se ajusta con las
# pruebas reales: subir reduce falsos aceptados, bajar reduce falsos rechazos.
REC_UMBRAL_SIMILITUD = 0.40
# Frames consecutivos con la misma identidad para conceder el acceso.
REC_FRAMES_CONSECUTIVOS = 3
# Registro guiado por poses. Se guarda un embedding por muestra (no se
# promedian): al reconocer se usa la muestra más parecida, así un rostro de
# 3/4 de perfil se compara contra las muestras de 3/4 de perfil.
# (paso, instrucción, muestras). "lado" y "vertical" aceptan cualquier
# sentido en la primera vuelta y exigen el sentido contrario en la segunda.
REG_PASOS = (
    ("frente", "Mire de FRENTE a la camara", 4),
    ("lado1", "Gire la cabeza hacia UN LADO (3/4 de perfil)", 3),
    ("lado2", "Ahora gire hacia el OTRO LADO", 3),
    ("vertical1", "Levante un poco la barbilla (mire ARRIBA)", 2),
    ("vertical2", "Ahora baje la barbilla (mire ABAJO)", 2),
)
REG_INTERVALO_S = 0.4         # pausa mínima entre muestras de un mismo paso
REG_TIEMPO_PASO_S = 25.0      # si no se logra la pose, el paso se omite
# Zonas de pose (ver vision.estimar_pose). El giro se mide respecto al de frente.
REG_GIRO_FRENTE_MAX = 0.15    # |giro| <= 0.15 (~8 grados) cuenta como de frente
REG_GIRO_LADO_MIN = 0.30      # ~17 grados
REG_GIRO_LADO_MAX = 0.95      # ~45 grados; más allá los puntos faciales fallan
REG_INCLINACION_MIN = 0.07    # cambio mínimo respecto a la inclinación de frente
REG_INCLINACION_MAX = 0.35
# Calidad mínima de cada muestra
REG_CONFIANZA_MIN = 0.60
REG_ANCHO_ROSTRO_MIN_PX = 80
REG_NITIDEZ_MIN = 25.0        # varianza del Laplaciano del rostro alineado
REG_SIMILITUD_MIN = 0.25      # una muestra de perfil debe parecerse a las de frente

# ---------------------------------------------------------------------------
# Datos de prueba (interfaz_pruebas.py)
# ---------------------------------------------------------------------------
DIRECTORIO_DATOS_PRUEBA = DIRECTORIO_BASE / "datos_prueba"
ARCHIVO_USUARIOS_PRUEBA = DIRECTORIO_DATOS_PRUEBA / "usuarios_prueba.npz"
ARCHIVO_RESULTADOS_PRUEBA = DIRECTORIO_DATOS_PRUEBA / "resultados_pruebas.csv"
PRUEBA_DURACION_S = 5.0

# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------
NIVEL_LOG_ARCHIVO = logging.DEBUG
NIVEL_LOG_CONSOLA = logging.INFO
FORMATO_LOG = "%(asctime)s [%(levelname)s] %(name)s: %(message)s"


def configurar_logging() -> None:
    """Configura el registro de eventos en debug.log y en la consola.

    Se llama una sola vez al inicio de cada programa ejecutable (main.py,
    scripts de prueba). Es seguro llamarla más de una vez.
    """
    raiz = logging.getLogger()
    if getattr(raiz, "_sara_configurado", False):
        return
    raiz.setLevel(logging.DEBUG)
    formato = logging.Formatter(FORMATO_LOG)

    archivo = logging.FileHandler(ARCHIVO_LOG, encoding="utf-8")
    archivo.setLevel(NIVEL_LOG_ARCHIVO)
    archivo.setFormatter(formato)
    raiz.addHandler(archivo)

    consola = logging.StreamHandler()
    consola.setLevel(NIVEL_LOG_CONSOLA)
    consola.setFormatter(formato)
    raiz.addHandler(consola)

    # Picamera2 es muy verbosa en nivel INFO.
    logging.getLogger("picamera2").setLevel(logging.WARNING)
    raiz._sara_configurado = True
