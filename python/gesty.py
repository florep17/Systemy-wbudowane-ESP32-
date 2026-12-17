"""
Rozpoznawanie gestów dłoni w czasie rzeczywistym (MVP) z prostym GUI do przełączania źródła:
  - Tryb 1 ("Kamera MacBook"): obraz z kamery MacBooka (30 FPS, 0 ms laga)
                              + sterowanie ESP32 po kablu USB (Serial) lub Wi-Fi
  - Tryb 2 ("Kamera ESP32"):   obraz z kamery OV3660 na ESP32 (:81/stream)
                              + sterowanie ESP32 po Wi-Fi (/gesture?type=...)

Przełączanie trybu: kliknij przycisk na górnym pasku okna albo naciśnij klawisz '1' / '2'.
Wyjście: 'q' lub ESC.
"""

import glob
import math
import os
import termios
import threading
import time
import urllib.request
from pathlib import Path

import cv2
import mediapipe as mp
import numpy as np
import requests
from mediapipe.tasks import python as mp_python
from mediapipe.tasks.python import vision

# ============================================================
# 1. KONFIGURACJA
# ============================================================
START_WITH_MAC_WEBCAM = True    # Domyślny tryb przy starcie (True = MacBook, False = ESP32)
ESP32_IP = "192.168.4.1"        # IP ESP32 w trybie SoftAP (sieć: ESP32-GESTY)
STABLE_FRAMES = 2               # Debounce: szybsza reakcja również na strumieniu z ESP32

GESTURE_TIMEOUT = 1.5           # Timeout wysyłania gestu po HTTP [s]

MODEL_PATH = Path(__file__).resolve().parent / "hand_landmarker.task"
MODEL_URL = (
    "https://storage.googleapis.com/mediapipe-models/hand_landmarker/"
    "hand_landmarker/float16/1/hand_landmarker.task"
)

GESTURE_LABELS = {
    "a": "LITERA A",
    "b": "LITERA B",
    "c": "LITERA C",
    "d": "LITERA D",
    "e": "LITERA E",
    "f": "LITERA F",
    "none": "BRAK LITERY",
}

GESTURE_COLORS = {
    "a": (0, 220, 100),
    "b": (0, 220, 100),
    "c": (0, 220, 100),
    "d": (0, 220, 100),
    "e": (0, 220, 100),
    "f": (0, 220, 100),
    "none": (180, 180, 180),
}

HAND_CONNECTIONS = vision.HandLandmarksConnections.HAND_CONNECTIONS
WINDOW_NAME = "ESP32 Gesture Recognition MVP"

# Obszary klikalnych przycisków GUI: (x1, y1, x2, y2)
BTN_MAC_RECT = (10, 8, 250, 46)
BTN_ESP_RECT = (262, 8, 502, 46)


# ============================================================
# 2. KOMUNIKACJA USB SERIAL Z ESP32 (bez dodatkowych bibliotek)
# ============================================================
class Esp32SerialBridge:
    """Wysyła komendy gestów (open/fist/peace/none) bezpośrednio po kablu USB."""

    def __init__(self):
        self.fd = None
        self.port_name = None

    def connect(self) -> bool:
        if self.fd is not None:
            return True
        ports = sorted(glob.glob("/dev/cu.usbserial*"))
        if not ports:
            return False
        port = ports[0]
        try:
            fd = os.open(port, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
            attrs = termios.tcgetattr(fd)
            attrs[4] = attrs[5] = termios.B115200
            attrs[0] = attrs[1] = attrs[3] = 0
            attrs[2] = termios.CS8 | termios.CREAD | termios.CLOCAL
            termios.tcsetattr(fd, termios.TCSANOW, attrs)
            self.fd = fd
            self.port_name = port
            print(f"[USB] Połączono z ESP32 na porcie {port}")
            return True
        except OSError as exc:
            print(f"[USB] Nie udało się otworzyć {port}: {exc}")
            return False

    def send_gesture(self, gesture: str) -> bool:
        if self.fd is None and not self.connect():
            return False
        try:
            os.write(self.fd, f"{gesture}\n".encode("ascii"))
            print(f"[USB] Wysłano gest: {gesture}")
            return True
        except OSError as exc:
            print(f"[USB] Błąd zapisu ({exc}), rozłączam...")
            self.close()
            return False

    def close(self):
        if self.fd is not None:
            try:
                os.close(self.fd)
            except OSError:
                pass
            self.fd = None
            self.port_name = None


# ============================================================
# 3. MODEL I RYSOWANIE LANDMARKÓW
# ============================================================
def ensure_model_exists() -> Path:
    """Pobiera plik hand_landmarker.task, jeśli nie istnieje lokalnie."""
    if not MODEL_PATH.exists():
        print(f"[MODEL] Pobieram {MODEL_PATH.name}...")
        urllib.request.urlretrieve(MODEL_URL, MODEL_PATH)
        print(f"[MODEL] Zapisano: {MODEL_PATH}")
    return MODEL_PATH


def draw_hand_landmarks(frame: np.ndarray, landmarks) -> None:
    """Rysuje punkty i połączenia dłoni na klatce BGR za pomocą OpenCV."""
    h, w = frame.shape[:2]
    pts = [(int(lm.x * w), int(lm.y * h)) for lm in landmarks]

    for conn in HAND_CONNECTIONS:
        cv2.line(frame, pts[conn.start], pts[conn.end], (240, 240, 240), 2, cv2.LINE_AA)

    for idx, pt in enumerate(pts):
        color = (0, 220, 0) if idx in (4, 8, 12, 16, 20) else (0, 140, 255)
        cv2.circle(frame, pt, 4, color, -1, cv2.LINE_AA)


# ============================================================
# 4. KLASYFIKJA GESTÓW (MediaPipe Hand Landmarks)
# ============================================================
def _dist(p1, p2) -> float:
    return math.hypot(p1.x - p2.x, p1.y - p2.y)


def classify_gesture(landmarks) -> str:
    """
    Klasyfikuje litery alfabetu PJM: A, B, C, D, E, F
    na podstawie znormalizowanych odległości punktów dłoni MediaPipe.
    """
    wrist = landmarks[0]
    palm_size = _dist(wrist, landmarks[9])
    if palm_size < 1e-5:
        return "none"

    finger_pairs = [
        (8, 6),    # wskazujący
        (12, 10),  # środkowy
        (16, 14),  # serdeczny
        (20, 18),  # mały
    ]

    extended = []
    for tip_idx, pip_idx in finger_pairs:
        tip_dist = _dist(landmarks[tip_idx], wrist)
        pip_dist = _dist(landmarks[pip_idx], wrist)
        extended.append(tip_dist > pip_dist * 1.12)

    index_up, middle_up, ring_up, pinky_up = extended
    up_count = sum(extended)

    # Odległości pomocnicze znormalizowane rozmiarem dłoni
    thumb_to_index = _dist(landmarks[4], landmarks[8]) / palm_size
    thumb_to_middle = _dist(landmarks[4], landmarks[12]) / palm_size
    index_open = _dist(landmarks[8], landmarks[5]) / palm_size
    middle_open = _dist(landmarks[12], landmarks[9]) / palm_size
    index_wrist = _dist(landmarks[8], wrist) / palm_size
    middle_wrist = _dist(landmarks[12], wrist) / palm_size

    # F: środkowy, serdeczny, mały wyprostowane; wskazujący zgięty / złączony z kciukiem
    if middle_up and ring_up and pinky_up and (not index_up or thumb_to_index < 0.45):
        return "f"

    # B: wszystkie 4 palce wyprostowane w górę
    if up_count == 4:
        return "b"

    # D: tylko palec wskazujący wyprostowany
    if index_up and not middle_up and not ring_up and not pinky_up:
        return "d"

    # A / C / E: żaden z 4 palców nie jest wyprostowany pionowo w górę
    if up_count == 0:
        # C: palce tworzą otwarty łuk w bok (przerwa między kciukiem a wskazującym)
        if 0.38 < thumb_to_index < 1.35 and index_open > 0.42 and middle_open > 0.42:
            return "c"
        # E: palce złączone płasko z przodu przy kciuku (daszek)
        if thumb_to_index <= 0.38 and thumb_to_middle <= 0.55 and index_wrist > 0.85 and middle_wrist > 0.85:
            return "e"
        # A: zamknięta pięść
        return "a"

    return "none"


# ============================================================
# 5. KOMUNIKACJA Z ESP32 PO WI-FI
# ============================================================
class Esp32StreamReader:
    """
    Czyta strumień MJPEG (:81/stream) w osobnym wątku i zawsze przechowuje
    wyłącznie najnowszą klatkę (stare klatki w buforze są odrzucane).
    """

    def __init__(self, stream_url: str):
        self.stream_url = stream_url
        self._lock = threading.Lock()
        self._latest_frame = None
        self._frame_seq = 0
        self._connected = False
        self._stop_event = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self):
        while not self._stop_event.is_set():
            try:
                with requests.get(
                    self.stream_url, stream=True, timeout=(2.5, 4.0)
                ) as resp:
                    if resp.status_code != 200:
                        with self._lock:
                            self._connected = False
                        time.sleep(0.3)
                        continue
                    with self._lock:
                        self._connected = True
                    buf = bytearray()
                    for chunk in resp.iter_content(chunk_size=8192):
                        if self._stop_event.is_set():
                            break
                        if not chunk:
                            continue
                        buf.extend(chunk)
                        # Wyciągnij NAJNOWSZY kompletny JPEG z bufora (odrzuć starsze)
                        last_jpg = None
                        while True:
                            start = buf.find(b"\xff\xd8")
                            if start == -1:
                                break
                            end = buf.find(b"\xff\xd9", start + 2)
                            if end == -1:
                                if start > 0:
                                    del buf[:start]
                                break
                            last_jpg = bytes(buf[start : end + 2])
                            del buf[: end + 2]
                        if last_jpg is not None:
                            frame = cv2.imdecode(
                                np.frombuffer(last_jpg, dtype=np.uint8),
                                cv2.IMREAD_COLOR,
                            )
                            if frame is not None:
                                with self._lock:
                                    self._latest_frame = frame
                                    self._frame_seq += 1
                        elif len(buf) > 512 * 1024:
                            buf.clear()
            except requests.RequestException:
                with self._lock:
                    self._connected = False
                    self._latest_frame = None
                time.sleep(0.25)

    def get_latest(self, last_seq: int):
        with self._lock:
            if not self._connected or self._latest_frame is None:
                return None, last_seq, False
            is_new = self._frame_seq != last_seq
            return self._latest_frame.copy(), self._frame_seq, is_new

    def stop(self):
        self._stop_event.set()


def send_gesture_http(session: requests.Session, gesture_url: str, gesture: str) -> bool:
    """Wysyła rozpoznany i ustabilizowany gest na endpoint /gesture?type=..."""
    try:
        resp = session.get(
            gesture_url,
            params={"type": gesture},
            headers={"Connection": "close"},
            timeout=GESTURE_TIMEOUT,
        )
        if resp.status_code == 200:
            print(f"[WiFi] Wysłano gest: {gesture} -> {resp.text}")
            return True
        return False
    except requests.RequestException as exc:
        print(f"[WiFi] Błąd wysyłania gestu '{gesture}': {exc}")
        return False


# ============================================================
# 6. RYSOWANIE GUI I OBSŁUGA PRZYCISKÓW
# ============================================================
def _point_in_rect(x: int, y: int, rect: tuple[int, int, int, int]) -> bool:
    x1, y1, x2, y2 = rect
    return x1 <= x <= x2 and y1 <= y <= y2


def draw_gui_overlay(
    frame: np.ndarray,
    use_mac_webcam: bool,
    usb_connected: bool,
    confirmed_gesture: str,
    raw_gesture: str,
    candidate_count: int,
    fps: float,
) -> np.ndarray:
    """Rysuje górny pasek GUI z klikalnymi przyciskami wyboru kamery oraz statusem."""
    if frame.shape[1] < 640:
        frame = cv2.resize(frame, (640, 480), interpolation=cv2.INTER_LINEAR)

    # Półprzezroczysty ciemny panel u góry
    cv2.rectangle(frame, (0, 0), (frame.shape[1], 112), (24, 24, 28), -1)

    # Przycisk 1: Kamera MacBook
    mac_bg = (40, 145, 60) if use_mac_webcam else (60, 60, 68)
    mac_border = (110, 240, 130) if use_mac_webcam else (110, 110, 120)
    cv2.rectangle(frame, BTN_MAC_RECT[:2], BTN_MAC_RECT[2:], mac_bg, -1)
    cv2.rectangle(frame, BTN_MAC_RECT[:2], BTN_MAC_RECT[2:], mac_border, 2)
    cv2.putText(
        frame,
        "[1] Kamera MacBook",
        (BTN_MAC_RECT[0] + 14, BTN_MAC_RECT[1] + 25),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.58,
        (255, 255, 255),
        2,
    )

    # Przycisk 2: Kamera ESP32
    esp_bg = (190, 105, 30) if not use_mac_webcam else (60, 60, 68)
    esp_border = (255, 185, 80) if not use_mac_webcam else (110, 110, 120)
    cv2.rectangle(frame, BTN_ESP_RECT[:2], BTN_ESP_RECT[2:], esp_bg, -1)
    cv2.rectangle(frame, BTN_ESP_RECT[:2], BTN_ESP_RECT[2:], esp_border, 2)
    cv2.putText(
        frame,
        "[2] Kamera ESP32",
        (BTN_ESP_RECT[0] + 20, BTN_ESP_RECT[1] + 25),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.58,
        (255, 255, 255),
        2,
    )

    # Status USB po prawej stronie paska
    usb_text = "USB: OK" if usb_connected else "USB: brak"
    usb_color = (90, 230, 110) if usb_connected else (120, 120, 140)
    cv2.putText(
        frame,
        usb_text,
        (518, 33),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.55,
        usb_color,
        2,
    )

    # Rozpoznany gest i FPS
    color = GESTURE_COLORS.get(confirmed_gesture, (255, 255, 255))
    label = GESTURE_LABELS.get(confirmed_gesture, confirmed_gesture.upper())
    cv2.putText(
        frame,
        f"Gest: {label} ({confirmed_gesture})",
        (12, 78),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.72,
        color,
        2,
    )
    cv2.putText(
        frame,
        f"Raw: {raw_gesture} [{min(candidate_count, STABLE_FRAMES)}/{STABLE_FRAMES}]  |  "
        f"FPS: {fps:.1f}  |  [1/2] przelacz  [q] wyjscie",
        (12, 102),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.48,
        (220, 220, 220),
        1,
    )
    return frame


def make_placeholder_frame(message: str) -> np.ndarray:
    """Tworzy klatkę zastępczą, gdy strumień ESP32 jeszcze się łączy."""
    img = np.zeros((480, 640, 3), dtype=np.uint8)
    img[:] = (32, 34, 40)
    cv2.putText(
        img,
        message,
        (45, 270),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.7,
        (220, 220, 220),
        2,
    )
    cv2.putText(
        img,
        "Kliknij [1] Kamera MacBook u gory, aby wrocic do kamery laptopa.",
        (45, 310),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.5,
        (160, 170, 185),
        1,
    )
    return img


# ============================================================
# 7. PĘTLA GŁÓWNA
# ============================================================
def open_mac_camera():
    print("[KAMERA] Otwieram kamerę MacBooka...")
    for attempt in range(1, 15):
        cap = cv2.VideoCapture(0, cv2.CAP_AVFOUNDATION)
        if cap.isOpened():
            print("[KAMERA] Kamera MacBooka gotowa.")
            return cap
        cap.release()
        if attempt == 1:
            print("[KAMERA] Czekam na uprawnienia do aparatu...")
        time.sleep(0.5)
    return None


def main():
    stream_url = f"http://{ESP32_IP}:81/stream"
    gesture_url = f"http://{ESP32_IP}/gesture"

    print("=== Gesture Recognition MVP (GUI) ===")
    print("Przełączanie trybu: kliknij przycisk na górze lub naciśnij '1' / '2'.")
    print("Wyjście: 'q' lub ESC.")

    model_path = ensure_model_exists()
    options = vision.HandLandmarkerOptions(
        base_options=mp_python.BaseOptions(model_asset_path=str(model_path)),
        running_mode=vision.RunningMode.VIDEO,
        num_hands=1,
        min_hand_detection_confidence=0.45,
        min_hand_presence_confidence=0.40,
        min_tracking_confidence=0.40,
    )

    state = {"use_mac": START_WITH_MAC_WEBCAM, "requested_mac": START_WITH_MAC_WEBCAM}

    def on_mouse(event, x, y, _flags, _param):
        if event != cv2.EVENT_LBUTTONDOWN:
            return
        if _point_in_rect(x, y, BTN_MAC_RECT):
            state["requested_mac"] = True
        elif _point_in_rect(x, y, BTN_ESP_RECT):
            state["requested_mac"] = False

    cv2.namedWindow(WINDOW_NAME, cv2.WINDOW_NORMAL)
    cv2.setMouseCallback(WINDOW_NAME, on_mouse)

    serial_bridge = Esp32SerialBridge()
    serial_bridge.connect()
    session = requests.Session()

    cap = open_mac_camera() if state["use_mac"] else None
    stream_reader = None if state["use_mac"] else Esp32StreamReader(stream_url)

    candidate_gesture = "none"
    candidate_count = 0
    confirmed_gesture = "none"

    last_esp_seq = 0
    start_time = time.monotonic()
    last_timestamp_ms = -1
    prev_time = time.time()
    fps = 0.0

    with vision.HandLandmarker.create_from_options(options) as landmarker:
        try:
            while True:
                # Obsługa przełączenia źródła kamery
                if state["requested_mac"] != state["use_mac"]:
                    state["use_mac"] = state["requested_mac"]
                    if state["use_mac"]:
                        if stream_reader is not None:
                            stream_reader.stop()
                            stream_reader = None
                        if cap is None:
                            cap = open_mac_camera()
                        print("[TRYB] Przełączono na: Kamera MacBook (USB)")
                    else:
                        if cap is not None:
                            cap.release()
                            cap = None
                        last_esp_seq = 0
                        stream_reader = Esp32StreamReader(stream_url)
                        print(f"[TRYB] Przełączono na: Kamera ESP32 ({ESP32_IP})")
                    candidate_gesture = "none"
                    candidate_count = 0

                frame = None
                has_real_frame = False
                is_new_frame = False
                if state["use_mac"]:
                    if cap is not None and cap.isOpened():
                        ret, cam_frame = cap.read()
                        if ret and cam_frame is not None:
                            frame = cv2.flip(cam_frame, 1)
                            has_real_frame = True
                            is_new_frame = True
                    if frame is None:
                        frame = make_placeholder_frame("Brak dostepu do kamery MacBooka")
                else:
                    if stream_reader is not None:
                        esp_frame, last_esp_seq, is_new_frame = stream_reader.get_latest(last_esp_seq)
                    else:
                        esp_frame = None
                    if esp_frame is not None:
                        frame = esp_frame
                        has_real_frame = True
                    else:
                        frame = make_placeholder_frame(f"Laczenie z ESP32 ({ESP32_IP}:81)...")
                        time.sleep(0.03)

                raw_gesture = "none"
                if has_real_frame and is_new_frame:
                    rgb_frame = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
                    mp_image = mp.Image(image_format=mp.ImageFormat.SRGB, data=rgb_frame)

                    timestamp_ms = int((time.monotonic() - start_time) * 1000)
                    if timestamp_ms <= last_timestamp_ms:
                        timestamp_ms = last_timestamp_ms + 1
                    last_timestamp_ms = timestamp_ms

                    results = landmarker.detect_for_video(mp_image, timestamp_ms)
                    if results.hand_landmarks:
                        hand_landmarks = results.hand_landmarks[0]
                        raw_gesture = classify_gesture(hand_landmarks)
                        draw_hand_landmarks(frame, hand_landmarks)

                    if raw_gesture == candidate_gesture:
                        candidate_count += 1
                    else:
                        candidate_gesture = raw_gesture
                        candidate_count = 1

                    if candidate_count >= STABLE_FRAMES and candidate_gesture != confirmed_gesture:
                        confirmed_gesture = candidate_gesture
                        print(
                            f"[GEST] Potwierdzono: {confirmed_gesture} "
                            f"({GESTURE_LABELS[confirmed_gesture]})"
                        )
                        # Preferuj USB Serial (0 ms laga); w razie braku wyślij po Wi-Fi
                        if not serial_bridge.send_gesture(confirmed_gesture):
                            send_gesture_http(session, gesture_url, confirmed_gesture)

                    now = time.time()
                    dt = now - prev_time
                    prev_time = now
                    if dt > 0:
                        fps = 0.85 * fps + 0.15 * (1.0 / dt) if fps > 0 else (1.0 / dt)
                elif has_real_frame and not is_new_frame:
                    time.sleep(0.01)

                display_frame = draw_gui_overlay(
                    frame,
                    state["use_mac"],
                    serial_bridge.fd is not None,
                    confirmed_gesture,
                    raw_gesture,
                    candidate_count,
                    fps,
                )
                cv2.imshow(WINDOW_NAME, display_frame)

                key = cv2.waitKey(1) & 0xFF
                if key == ord("q") or key == 27:
                    break
                elif key == ord("1"):
                    state["requested_mac"] = True
                elif key == ord("2"):
                    state["requested_mac"] = False
        finally:
            if stream_reader is not None:
                stream_reader.stop()
            if cap is not None:
                cap.release()
            serial_bridge.close()
            session.close()
            cv2.destroyAllWindows()
            print("Zakończono działanie programu.")


if __name__ == "__main__":
    main()
