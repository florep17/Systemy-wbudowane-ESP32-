# Rozpoznawanie gestów dłoni — ESP32-WROVER (OV3660) + sygnalizacja sprzętowa (MVP)

Projekt MVP systemu rozpoznawania gestów dłoni w czasie rzeczywistym:
* **ESP32-WROVER (OV3660)** udostępnia obraz JPEG (`GET /capture`) oraz steruje sygnalizacją sprzętową (`GET /gesture?type=...`).
* **Aplikacja Python (macOS / host)** pobiera obraz (z kamery MacBooka lub z ESP32), rozpoznaje gesty przy użyciu **OpenCV + MediaPipe (`HandLandmarker`)** z filtrem stabilizującym (`STABLE_FRAMES = 3`) i wysyła wynik do ESP32.

---

## 1. Schemat połączeń (Pinout)

> Piny kamery **OV3660** (`XCLK=21`, `SIOD=26`, `SIOC=27`, `Y9=35`, `Y8=34`, `Y7=39`, `Y6=36`, `Y5=19`, `Y4=18`, `Y3=5`, `Y2=4`, `VSYNC=25`, `HREF=23`, `PCLK=22`) są zarezerwowane na PCB.

| Element | Pin / Połączenie | Docelowy pin ESP32 |
|---|---|---|
| **LCD 1602 (I2C)** | `VCC` | `5V` (czerwona szyna `+`) |
| **LCD 1602 (I2C)** | `GND` | `GND` (niebieska szyna `-`) |
| **LCD 1602 (I2C)** | `SDA` | `GPIO 13` |
| **LCD 1602 (I2C)** | `SCL` | `GPIO 33` |
| **Zielona LED (`D1`)** | Anoda (`+`) → rezystor `220 Ω` | `GPIO 14` (katoda → `GND`) |
| **Czerwona LED (`D2`)** | Anoda (`+`) → rezystor `220 Ω` | `GPIO 2` (katoda → `GND`) |
| **Głośniczek (`LS1`)** | Przewód 1 → rezystor `220 Ω` / `1 kΩ` | `GPIO 15` (przewód 2 → `GND`) |

---

## 2. Rozpoznawane gesty i sygnalizacja

| Gest (`type`) | Zielona LED | Czerwona LED | Wyświetlacz LCD 1602 | Głośniczek (`GPIO 15`) |
|---|---|---|---|---|
| `open` (otwarta dłoń) | ON | OFF | `Wykryto gest:` / `OTWARTA DLON` | Wysoki ton |
| `fist` (pięść) | OFF | ON | `Wykryto gest:` / `PIESC (STOP)` | Niski ton |
| `peace` (dwa palce) | ON | ON | `Wykryto gest:` / `DWA PALCE` | Podwójny ton |
| `none` (brak / inny) | OFF | OFF | `System gotowy` / `Pokaz gest...` | Cisza |

---

## 3. Uruchomienie części Python (macOS)

### A. Instalacja środowiska (jednorazowo)
```bash
chmod +x python/setup_macos.sh
./python/setup_macos.sh
```
*(Skrypt utworzy `python/.venv` oraz zainstaluje zależności z `python/requirements.txt`. Model `hand_landmarker.task` pobierze się automatycznie przy pierwszym uruchomieniu).*

### B. Test lokalny na kamerze MacBooka (bez ESP32)
1. Upewnij się, że w `python/gesty.py` ustawione jest:
   ```python
   USE_MAC_WEBCAM = True
   ```
2. Uruchom program:
   ```bash
   python/.venv/bin/python python/gesty.py
   ```
3. Przy pierwszym uruchomieniu zezwól Terminalowi na dostęp do aparatu w **Ustawienia systemowe → Prywatność i ochrona → Aparat**.
4. Wyjście z podglądu: klawisz **`q`** lub **`ESC`**.

---

## 4. Wgranie firmware i uruchomienie z ESP32-WROVER

1. Otwórz `firmware/esp32_gesture_cam/esp32_gesture_cam.ino` w **Arduino IDE**.
2. Zainstaluj bibliotekę **`LiquidCrystal_I2C`** (Library Manager).
3. Uzupełnij dane sieci Wi-Fi na górze pliku `.ino` (ta sama sieć, co MacBook):
   ```cpp
   const char* WIFI_SSID = "TWOJA_SIEC_WIFI";
   const char* WIFI_PASSWORD = "TWOJE_HASLO_WIFI";
   ```
4. W menu **Narzędzia (Tools)** wybierz:
   * Płytka: **`ESP32 Wrover Module`**
   * **PSRAM:** **`Enabled`**
5. Wgraj szkic na płytkę. Po połączeniu z Wi-Fi adres IP ESP32 pojawi się na **LCD 1602** oraz w **Serial Monitorze** (`115200` baud).
6. W `python/gesty.py` zmień konfigurację:
   ```python
   USE_MAC_WEBCAM = False
   ESP32_IP = "<ADRES_IP_Z_LCD>"
   ```
7. Uruchom aplikację:
   ```bash
   python/.venv/bin/python python/gesty.py
   ```
