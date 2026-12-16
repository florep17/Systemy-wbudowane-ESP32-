"""
Rozpoznawanie gestów dłoni w czasie rzeczywistym (MVP).
Tryby pracy:
  - USE_MAC_WEBCAM = True  -> lokalny test na kamerze MacBooka (cv2.VideoCapture(0))
  - USE_MAC_WEBCAM = False -> pobieranie klatek z ESP32-WROVER (/capture)
                              i wysyłanie gestów (/gesture?type=...)

Wykorzystuje MediaPipe Tasks API (HandLandmarker), kompatybilne z Python 3.14 / mediapipe 1.4+.
"""

import math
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
USE_MAC_WEBCAM = True           # Zmień na False po podłączeniu ESP32
ESP32_IP = "192.168.1.100"      # Wpisz IP wyświetlone na LCD / w Serial Monitorze
STABLE_FRAMES = 3               # Debounce: liczba kolejnych identycznych klatek

CAPTURE_TIMEOUT = 2.0           # Timeout pobierania klatki z ESP32 [s]
GESTURE_TIMEOUT = 1.5           # Timeout wysyłania gestu do ESP32 [s]

MODEL_PATH = Path(__file__).resolve().parent / "hand_landmarker.task"
MODEL_URL = (
    "https://storage.googleapis.com/mediapipe-models/hand_landmarker/"
    "hand_landmarker/float16/1/hand_landmarker.task"
)

GESTURE_LABELS = {
    "open": "OTWARTA DLON",
    "fist": "PIESC (STOP)",
    "peace": "DWA PALCE",
    "none": "BRAK GESTU",
}

GESTURE_COLORS = {
    "open": (0, 200, 0),        # zielony
    "fist": (0, 0, 230),        # czerwony
    "peace": (255, 190, 0),     # niebiesko-żółty (BGR)
    "none": (180, 180, 180),    # szary
}

HAND_CONNECTIONS = vision.HandLandmarksConnections.HAND_CONNECTIONS


# ============================================================
# 2. MODEL I RYSOWANIE LANDMARKÓW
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
# 3. KLASYFIKACJA GESTÓW (MediaPipe Hand Landmarks)
# ============================================================
def _dist(p1, p2) -> float:
    return math.hypot(p1.x - p2.x, p1.y - p2.y)


def classify_gesture(landmarks) -> str:
    """
    Klasyfikuje gest dłoni na podstawie odległości końcówek palców od nadgarstka.
    Takie podejście działa stabilnie nawet przy lekkim przechyleniu dłoni.
    """
    wrist = landmarks[0]

    # Indeksy landmarków MediaPipe dla 4 palców (bez kciuka):
    # wskazujący (8/6), środkowy (12/10), serdeczny (16/14), mały (20/18)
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

    if up_count == 4:
        return "open"
    if up_count == 0:
        return "fist"
    if index_up and middle_up and not ring_up and not pinky_up:
        return "peace"

    return "none"


# ============================================================
# 4. KOMUNIKACJA Z ESP32
# ============================================================
def fetch_esp32_frame(session: requests.Session, capture_url: str):
    """Pobiera pojedynczą klatkę JPEG z endpointu /capture."""
    try:
        resp = session.get(capture_url, timeout=CAPTURE_TIMEOUT)
        if resp.status_code != 200:
            print(f"[ESP32] /capture HTTP {resp.status_code}")
            return None
        img_array = np.frombuffer(resp.content, dtype=np.uint8)
        frame = cv2.imdecode(img_array, cv2.IMREAD_COLOR)
        return frame
    except requests.RequestException as exc:
        print(f"[ESP32] Błąd pobierania klatki: {exc}")
        return None


def send_gesture_to_esp32(session: requests.Session, gesture_url: str, gesture: str) -> bool:
    """Wysyła rozpoznany i ustabilizowany gest na endpoint /gesture?type=..."""
    try:
        resp = session.get(gesture_url, params={"type": gesture}, timeout=GESTURE_TIMEOUT)
        if resp.status_code == 200:
            print(f"[ESP32] Wysłano gest: {gesture} -> {resp.text}")
            return True
        print(f"[ESP32] /gesture HTTP {resp.status_code}: {resp.text}")
        return False
    except requests.RequestException as exc:
        print(f"[ESP32] Błąd wysyłania gestu '{gesture}': {exc}")
        return False


# ============================================================
# 5. PĘTLA GŁÓWNA
# ============================================================
def main():
    mode_name = "MAC WEBCAM" if USE_MAC_WEBCAM else f"ESP32 ({ESP32_IP})"
    capture_url = f"http://{ESP32_IP}/capture"
    gesture_url = f"http://{ESP32_IP}/gesture"

    print(f"=== Gesture Recognition MVP | Tryb: {mode_name} ===")
    print(f"Stabilizacja (STABLE_FRAMES): {STABLE_FRAMES}")
    print("Naciśnij 'q' lub ESC w oknie podglądu, aby zakończyć.")

    model_path = ensure_model_exists()

    base_options = mp_python.BaseOptions(model_asset_path=str(model_path))
    options = vision.HandLandmarkerOptions(
        base_options=base_options,
        running_mode=vision.RunningMode.VIDEO,
        num_hands=1,
        min_hand_detection_confidence=0.6,
        min_hand_presence_confidence=0.5,
        min_tracking_confidence=0.5,
    )

    cap = None
    session = None
    if USE_MAC_WEBCAM:
        print("[KAMERA] Otwieram kamerę MacBooka...")
        for attempt in range(1, 21):
            cap = cv2.VideoCapture(0, cv2.CAP_AVFOUNDATION)
            if cap.isOpened():
                print("[KAMERA] Kamera otwarta pomyślnie!")
                break
            cap.release()
            if attempt == 1:
                print(
                    "[KAMERA] Jeśli pojawiło się okienko o dostęp do aparatu, "
                    "kliknij 'Zezwól' (lub włącz Terminal w Ustawienia -> Prywatność -> Aparat)..."
                )
            time.sleep(1.0)
        if cap is None or not cap.isOpened():
            print("[BŁĄD] Nie udało się otworzyć kamery MacBooka (index 0).")
            print("Sprawdź: Ustawienia systemowe -> Prywatność i ochrona -> Aparat -> Terminal.")
            return
    else:
        session = requests.Session()

    # Zmienne do filtrowania stabilizacyjnego (debounce)
    candidate_gesture = "none"
    candidate_count = 0
    confirmed_gesture = "none"

    start_time = time.monotonic()
    last_timestamp_ms = -1
    prev_time = time.time()
    fps = 0.0

    with vision.HandLandmarker.create_from_options(options) as landmarker:
        try:
            while True:
                if USE_MAC_WEBCAM:
                    ret, frame = cap.read()
                    if not ret or frame is None:
                        print("[BŁĄD] Nie udało się odczytać klatki z kamery MacBooka.")
                        time.sleep(0.05)
                        continue
                    # Lustrzane odbicie dla wygodniejszego testowania na MacBooku
                    frame = cv2.flip(frame, 1)
                else:
                    frame = fetch_esp32_frame(session, capture_url)
                    if frame is None:
                        time.sleep(0.1)
                        continue

                rgb_frame = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
                mp_image = mp.Image(image_format=mp.ImageFormat.SRGB, data=rgb_frame)

                # Monotonicznie rosnący znacznik czasu [ms] wymagany przez RunningMode.VIDEO
                timestamp_ms = int((time.monotonic() - start_time) * 1000)
                if timestamp_ms <= last_timestamp_ms:
                    timestamp_ms = last_timestamp_ms + 1
                last_timestamp_ms = timestamp_ms

                results = landmarker.detect_for_video(mp_image, timestamp_ms)

                raw_gesture = "none"
                if results.hand_landmarks:
                    hand_landmarks = results.hand_landmarks[0]
                    raw_gesture = classify_gesture(hand_landmarks)
                    draw_hand_landmarks(frame, hand_landmarks)

                # Debounce: wymagamy STABLE_FRAMES kolejnych identycznych odczytów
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
                    if not USE_MAC_WEBCAM and session is not None:
                        send_gesture_to_esp32(session, gesture_url, confirmed_gesture)

                # Obliczenie FPS
                now = time.time()
                dt = now - prev_time
                prev_time = now
                if dt > 0:
                    fps = 0.85 * fps + 0.15 * (1.0 / dt) if fps > 0 else (1.0 / dt)

                # Nakładka informacyjna na podglądzie
                color = GESTURE_COLORS.get(confirmed_gesture, (255, 255, 255))
                label = GESTURE_LABELS.get(confirmed_gesture, confirmed_gesture.upper())

                cv2.rectangle(frame, (0, 0), (frame.shape[1], 74), (20, 20, 20), -1)
                cv2.putText(
                    frame,
                    f"Gest: {label} ({confirmed_gesture})",
                    (10, 28),
                    cv2.FONT_HERSHEY_SIMPLEX,
                    0.7,
                    color,
                    2,
                )
                cv2.putText(
                    frame,
                    f"Raw: {raw_gesture} [{min(candidate_count, STABLE_FRAMES)}/{STABLE_FRAMES}]  |  "
                    f"Tryb: {mode_name}  |  FPS: {fps:.1f}",
                    (10, 56),
                    cv2.FONT_HERSHEY_SIMPLEX,
                    0.48,
                    (230, 230, 230),
                    1,
                )

                cv2.imshow("ESP32 Gesture Recognition MVP", frame)

                key = cv2.waitKey(1) & 0xFF
                if key == ord("q") or key == 27:  # 'q' lub ESC
                    break
        finally:
            if cap is not None:
                cap.release()
            if session is not None:
                session.close()
            cv2.destroyAllWindows()
            print("Zakończono działanie programu.")


if __name__ == "__main__":
    main()
