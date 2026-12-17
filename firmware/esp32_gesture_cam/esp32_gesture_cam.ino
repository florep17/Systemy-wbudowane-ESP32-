#include "esp_camera.h"
#include <WiFi.h>
#include <WebServer.h>
#include <Wire.h>
#include <LiquidCrystal_I2C.h>

// ============================================================
// 1. KONFIGURACJA WI-FI
//    USE_SOFT_AP = true  -> ESP32 tworzy własną sieć ESP32-GESTY (192.168.4.1)
//    USE_SOFT_AP = false -> ESP32 łączy się z siecią WIFI_SSID poniżej
// ============================================================
#define USE_SOFT_AP true

const char* AP_SSID = "ESP32-GESTY";
const char* AP_PASSWORD = "12345678";

const char* WIFI_SSID = "iPhone (Kurpiela)";
const char* WIFI_PASSWORD = "12345678";

// ============================================================
// 2. PINOUT KAMERY OV3660 (Freenove ESP32-WROVER - NIE ZMIENIAĆ)
// ============================================================
#define PWDN_GPIO_NUM     -1
#define RESET_GPIO_NUM    -1
#define XCLK_GPIO_NUM     21
#define SIOD_GPIO_NUM     26
#define SIOC_GPIO_NUM     27

#define Y9_GPIO_NUM       35
#define Y8_GPIO_NUM       34
#define Y7_GPIO_NUM       39
#define Y6_GPIO_NUM       36
#define Y5_GPIO_NUM       19
#define Y4_GPIO_NUM       18
#define Y3_GPIO_NUM        5
#define Y2_GPIO_NUM        4
#define VSYNC_GPIO_NUM    25
#define HREF_GPIO_NUM     23
#define PCLK_GPIO_NUM     22

// ============================================================
// 3. PINOUT PERYFERIÓW NA PŁYTCE STYKOWEJ (NIE ZMIENIAĆ)
// ============================================================
#define LCD_SDA_PIN       13
#define LCD_SCL_PIN       33

#define LED_GREEN_PIN     14   // D1: anoda -> 220R -> GPIO 14
#define LED_RED_PIN        2   // D2: anoda -> 220R -> GPIO 2
#define SPEAKER_PIN       15   // LS1: przewód 1 -> 220R/1k -> GPIO 15

// ============================================================
// 4. OBIEKTY GLOBALNE I STAN
// ============================================================
WebServer server(80);
WiFiServer streamServer(81);
WiFiClient streamClient;
LiquidCrystal_I2C* lcd = nullptr;
bool lcdAvailable = false;
String currentGesture = "none";
bool usbStreamEnabled = false;

// Nieblokująca maszyna stanów dla dźwięków (nie blokuje /capture)
struct ToneStep {
  unsigned int frequency;
  unsigned long durationMs;
};

const ToneStep TONE_NONE[]  = { {0, 0} };
const ToneStep TONE_OPEN[]  = { {1400, 140} };
const ToneStep TONE_FIST[]  = { {320, 220} };
const ToneStep TONE_PEACE[] = { {880, 100}, {0, 70}, {1100, 120} };
const ToneStep TONE_HUSH[]  = {
  {659, 110}, {0, 40}, {659, 110}, {0, 40},
  {784, 140}, {0, 40}, {659, 120}, {0, 30},
  {587, 140}, {523, 260}
};

const ToneStep* activePattern = nullptr;
size_t activePatternLen = 0;
size_t activeStepIdx = 0;
unsigned long stepEndTimeMs = 0;

void startTonePattern(const ToneStep* pattern, size_t len) {
  noTone(SPEAKER_PIN);
  activePattern = pattern;
  activePatternLen = len;
  activeStepIdx = 0;

  if (len == 0 || pattern == nullptr) {
    return;
  }

  if (pattern[0].frequency > 0 && pattern[0].durationMs > 0) {
    tone(SPEAKER_PIN, pattern[0].frequency);
    stepEndTimeMs = millis() + pattern[0].durationMs;
  } else if (pattern[0].durationMs > 0) {
    stepEndTimeMs = millis() + pattern[0].durationMs;
  } else {
    activePattern = nullptr;
    activePatternLen = 0;
  }
}

void updateTonePattern() {
  if (activePattern == nullptr || activePatternLen == 0) {
    return;
  }

  if ((long)(millis() - stepEndTimeMs) >= 0) {
    activeStepIdx++;
    if (activeStepIdx >= activePatternLen) {
      noTone(SPEAKER_PIN);
      activePattern = nullptr;
      activePatternLen = 0;
      return;
    }

    const ToneStep& step = activePattern[activeStepIdx];
    if (step.frequency > 0) {
      tone(SPEAKER_PIN, step.frequency);
    } else {
      noTone(SPEAKER_PIN);
    }
    stepEndTimeMs = millis() + step.durationMs;
  }
}

// ============================================================
// 5. OBSŁUGA LCD 1602 I2C (auto-wykrywanie 0x27 lub 0x3F)
// ============================================================
uint8_t detectLcdAddress() {
  const uint8_t candidates[] = {0x27, 0x3F};
  for (uint8_t addr : candidates) {
    Wire.beginTransmission(addr);
    if (Wire.endTransmission() == 0) {
      return addr;
    }
  }
  return 0;
}

void lcdShow(const char* line1, const char* line2) {
  if (!lcdAvailable || lcd == nullptr) {
    return;
  }
  char buf1[17];
  char buf2[17];
  snprintf(buf1, sizeof(buf1), "%-16.16s", line1);
  snprintf(buf2, sizeof(buf2), "%-16.16s", line2);

  lcd->setCursor(0, 0);
  lcd->print(buf1);
  lcd->setCursor(0, 1);
  lcd->print(buf2);
}

void initLcd() {
  Wire.begin(LCD_SDA_PIN, LCD_SCL_PIN);
  uint8_t addr = detectLcdAddress();
  if (addr == 0) {
    Serial.println("[LCD] Nie wykryto wyswietlacza pod adresem 0x27 ani 0x3F!");
    lcdAvailable = false;
    return;
  }

  Serial.printf("[LCD] Wykryto LCD 1602 pod adresem 0x%02X (SDA=%d, SCL=%d)\n",
                addr, LCD_SDA_PIN, LCD_SCL_PIN);
  lcd = new LiquidCrystal_I2C(addr, 16, 2);
  lcd->init();
  lcd->backlight();
  lcdAvailable = true;
  lcdShow("ESP32 Gesture", "Inicjalizacja...");
}

// ============================================================
// 6. STEROWANIE WYJŚCIAMI DLA GESTÓW
// ============================================================
bool applyGesture(const String& gesture) {
  if (gesture == "open") {
    digitalWrite(LED_GREEN_PIN, HIGH);
    digitalWrite(LED_RED_PIN, LOW);
    lcdShow("Wykryto gest:", "OTWARTA DLON");
    if (gesture != currentGesture) {
      startTonePattern(TONE_OPEN, sizeof(TONE_OPEN) / sizeof(ToneStep));
    }
  } else if (gesture == "fist") {
    digitalWrite(LED_GREEN_PIN, LOW);
    digitalWrite(LED_RED_PIN, HIGH);
    lcdShow("Wykryto gest:", "PIESC (STOP)");
    if (gesture != currentGesture) {
      startTonePattern(TONE_FIST, sizeof(TONE_FIST) / sizeof(ToneStep));
    }
  } else if (gesture == "peace") {
    digitalWrite(LED_GREEN_PIN, HIGH);
    digitalWrite(LED_RED_PIN, HIGH);
    lcdShow("Wykryto gest:", "DWA PALCE");
    if (gesture != currentGesture) {
      startTonePattern(TONE_PEACE, sizeof(TONE_PEACE) / sizeof(ToneStep));
    }
  } else if (gesture == "none") {
    digitalWrite(LED_GREEN_PIN, LOW);
    digitalWrite(LED_RED_PIN, LOW);
    lcdShow("System gotowy", "Pokaz litere A-F");
    if (gesture != currentGesture) {
      startTonePattern(TONE_NONE, 0);
    }
  } else if (gesture == "middle") {
    digitalWrite(LED_GREEN_PIN, LOW);
    digitalWrite(LED_RED_PIN, HIGH);
    lcdShow("Wykryto gest:", "HUSH HUSH");
    if (gesture != currentGesture) {
      startTonePattern(TONE_HUSH, sizeof(TONE_HUSH) / sizeof(ToneStep));
    }
  } else if (gesture == "a" || gesture == "b" || gesture == "c" ||
             gesture == "d" || gesture == "e" || gesture == "f") {
    digitalWrite(LED_GREEN_PIN, HIGH);
    digitalWrite(LED_RED_PIN, LOW);
    char line2[17];
    snprintf(line2, sizeof(line2), "Litera: %c", (char)toupper(gesture[0]));
    lcdShow("Jezyk migowy:", line2);
    if (gesture != currentGesture) {
      startTonePattern(TONE_OPEN, sizeof(TONE_OPEN) / sizeof(ToneStep));
    }
  } else {
    return false;
  }

  currentGesture = gesture;
  Serial.printf("[GEST] %s\n", gesture.c_str());
  return true;
}

// ============================================================
// 7. INICJALIZACJA KAMERY OV3660
// ============================================================
bool initCamera() {
  camera_config_t config = {};
  config.ledc_channel = LEDC_CHANNEL_0;
  config.ledc_timer   = LEDC_TIMER_0;
  config.pin_d0       = Y2_GPIO_NUM;
  config.pin_d1       = Y3_GPIO_NUM;
  config.pin_d2       = Y4_GPIO_NUM;
  config.pin_d3       = Y5_GPIO_NUM;
  config.pin_d4       = Y6_GPIO_NUM;
  config.pin_d5       = Y7_GPIO_NUM;
  config.pin_d6       = Y8_GPIO_NUM;
  config.pin_d7       = Y9_GPIO_NUM;
  config.pin_xclk     = XCLK_GPIO_NUM;
  config.pin_pclk     = PCLK_GPIO_NUM;
  config.pin_vsync    = VSYNC_GPIO_NUM;
  config.pin_href     = HREF_GPIO_NUM;
  config.pin_sccb_sda = SIOD_GPIO_NUM;
  config.pin_sccb_scl = SIOC_GPIO_NUM;
  config.pin_pwdn     = PWDN_GPIO_NUM;
  config.pin_reset    = RESET_GPIO_NUM;
  config.xclk_freq_hz = 20000000;
  config.pixel_format = PIXFORMAT_JPEG;
  config.frame_size   = FRAMESIZE_QVGA; // 320x240 dla niskich opoznien
  config.jpeg_quality = 18;             // Lżejsze klatki JPEG (~3-4 KB) -> szybszy transfer Wi-Fi

  if (psramFound()) {
    config.fb_location = CAMERA_FB_IN_PSRAM;
    config.fb_count    = 1;
    config.grab_mode   = CAMERA_GRAB_WHEN_EMPTY;
    Serial.printf("[CAM] Wykryto PSRAM (%u B wolne, heap=%u B) - uzywam CAMERA_FB_IN_PSRAM (1 bufor).\n",
                  ESP.getFreePsram(), ESP.getFreeHeap());
  } else {
    config.fb_location = CAMERA_FB_IN_DRAM;
    config.fb_count    = 1;
    config.grab_mode   = CAMERA_GRAB_WHEN_EMPTY;
    Serial.println("[CAM] UWAGA: brak PSRAM! Upewnij sie, ze PSRAM jest wlaczony w Narzedzia -> PSRAM: Enabled.");
  }

  esp_err_t err = esp_camera_init(&config);
  if (err != ESP_OK) {
    Serial.printf("[CAM] Blad inicjalizacji kamery: 0x%x\n", err);
    return false;
  }

  sensor_t* s = esp_camera_sensor_get();
  if (s != nullptr) {
    // Korekcja obrazu i ekspozycji dla sensora OV3660 (lepsza widoczność dłoni)
    s->set_vflip(s, 1);
    s->set_exposure_ctrl(s, 1);
    s->set_aec2(s, 1);
    s->set_gain_ctrl(s, 1);
    s->set_awb_gain(s, 1);
    s->set_brightness(s, 1);
    s->set_contrast(s, 1);
    if (s->id.PID == OV3660_PID) {
      Serial.println("[CAM] Wykryto sensor OV3660 (vflip=1 + auto-ekspozycja).");
    } else {
      Serial.printf("[CAM] Sensor PID: 0x%04X (vflip=1 + auto-ekspozycja).\n", s->id.PID);
    }
  }

  return true;
}

// ============================================================
// 8. ENDPOINTY HTTP
// ============================================================
void handleCapture() {
  camera_fb_t* fb = esp_camera_fb_get();
  if (!fb) {
    Serial.println("[HTTP] /capture - nie udalo sie pobrac klatki");
    server.send(500, "text/plain", "Camera capture failed");
    return;
  }

  server.sendHeader("Cache-Control", "no-store, no-cache, must-revalidate, max-age=0");
  server.sendHeader("Access-Control-Allow-Origin", "*");
  server.sendHeader("Connection", "close");
  server.setContentLength(fb->len);
  server.send(200, "image/jpeg", "");

  WiFiClient client = server.client();
  client.setNoDelay(true);
  client.write(fb->buf, fb->len);

  esp_camera_fb_return(fb);
}

void handleGesture() {
  if (!server.hasArg("type")) {
    server.send(400, "text/plain", "Missing 'type' query parameter. Use: open, fist, peace, none");
    return;
  }

  String gesture = server.arg("type");
  gesture.toLowerCase();

  if (!applyGesture(gesture)) {
    server.send(400, "text/plain", "Invalid gesture type. Use: open, fist, peace, none");
    return;
  }

  server.sendHeader("Access-Control-Allow-Origin", "*");
  server.sendHeader("Connection", "close");
  server.send(200, "text/plain", "OK:" + gesture);
}

void handleStreamClient() {
  if (!streamClient || !streamClient.connected()) {
    WiFiClient newClient = streamServer.available();
    if (!newClient) {
      return;
    }
    streamClient = newClient;
    streamClient.setNoDelay(true);
    // Odczytaj nagłówki żądania HTTP (krótki timeout)
    unsigned long start = millis();
    while (streamClient.connected() && streamClient.available() == 0 && millis() - start < 200) {
      delay(1);
    }
    while (streamClient.available()) {
      streamClient.read();
    }
    streamClient.print(
      "HTTP/1.1 200 OK\r\n"
      "Content-Type: multipart/x-mixed-replace; boundary=frame\r\n"
      "Cache-Control: no-store\r\n"
      "Access-Control-Allow-Origin: *\r\n"
      "Connection: close\r\n\r\n"
    );
  }

  if (!streamClient.connected()) {
    streamClient.stop();
    return;
  }

  // Ogranicz do ~18 FPS (co 55 ms), zeby nie zapchac bufora TCP LwIP
  static unsigned long lastStreamFrameMs = 0;
  unsigned long nowMs = millis();
  if (nowMs - lastStreamFrameMs < 55) {
    return;
  }
  lastStreamFrameMs = nowMs;

  camera_fb_t* fb = esp_camera_fb_get();
  if (!fb) {
    return;
  }

  char partHeader[96];
  int headerLen = snprintf(
    partHeader,
    sizeof(partHeader),
    "--frame\r\nContent-Type: image/jpeg\r\nContent-Length: %u\r\n\r\n",
    (unsigned int)fb->len
  );

  size_t written1 = streamClient.write((const uint8_t*)partHeader, headerLen);
  size_t written2 = streamClient.write(fb->buf, fb->len);
  size_t written3 = streamClient.write((const uint8_t*)"\r\n", 2);
  esp_camera_fb_return(fb);

  if (written1 == 0 || written2 != fb->len || written3 == 0) {
    streamClient.stop();
  }
}

void handleNotFound() {
  server.send(404, "text/plain", "Not found. Endpoints: /capture, /gesture?type=<open|fist|peace|none>");
}

// ============================================================
// 9. SETUP & LOOP
// ============================================================
void setup() {
  Serial.begin(460800);
  Serial.println();
  Serial.println("=== ESP32-WROVER OV3660 Gesture Cam MVP ===");

  pinMode(LED_GREEN_PIN, OUTPUT);
  pinMode(LED_RED_PIN, OUTPUT);
  pinMode(SPEAKER_PIN, OUTPUT);
  digitalWrite(LED_GREEN_PIN, LOW);
  digitalWrite(LED_RED_PIN, LOW);

  initLcd();

  if (!initCamera()) {
    lcdShow("BLAD KAMERY!", "Sprawdz tasme");
    // Sygnalizacja bledu czerwona dioda
    while (true) {
      digitalWrite(LED_RED_PIN, HIGH);
      delay(250);
      digitalWrite(LED_RED_PIN, LOW);
      delay(250);
    }
  }

  String ipStr;
#if USE_SOFT_AP
  WiFi.mode(WIFI_AP);
  WiFi.setSleep(false);
  WiFi.softAP(AP_SSID, AP_PASSWORD);
  ipStr = WiFi.softAPIP().toString();
  Serial.printf("[WiFi] SoftAP uruchomiony! SSID: %s | Haslo: %s | IP: %s\n",
                AP_SSID, AP_PASSWORD, ipStr.c_str());
  lcdShow("WiFi:ESP32-GESTY", ("IP:" + ipStr).c_str());
#else
  lcdShow("Laczenie Wi-Fi", WIFI_SSID);
  WiFi.mode(WIFI_STA);
  WiFi.setSleep(false);
  WiFi.begin(WIFI_SSID, WIFI_PASSWORD);

  Serial.printf("[WiFi] Laczenie z %s", WIFI_SSID);
  while (WiFi.status() != WL_CONNECTED) {
    delay(400);
    Serial.print(".");
    digitalWrite(LED_GREEN_PIN, !digitalRead(LED_GREEN_PIN));
  }
  digitalWrite(LED_GREEN_PIN, LOW);
  Serial.println();

  ipStr = WiFi.localIP().toString();
  Serial.printf("[WiFi] Polaczono! Adres IP: %s\n", ipStr.c_str());
  lcdShow("IP ESP32:", ipStr.c_str());
#endif

  Serial.printf("[HTTP] Capture: http://%s/capture\n", ipStr.c_str());
  Serial.printf("[HTTP] Gesture: http://%s/gesture?type=open\n", ipStr.c_str());
  delay(2500);

  applyGesture("none");

  server.on("/capture", HTTP_GET, handleCapture);
  server.on("/gesture", HTTP_GET, handleGesture);
  server.onNotFound(handleNotFound);
  server.begin();
  streamServer.begin();
  Serial.printf("[HTTP] Stream:  http://%s:81/stream\n", ipStr.c_str());
  Serial.println("[HTTP] Serwer uruchomiony na porcie 80 (stream na 81).");
}

void handleUsbStream() {
  if (!usbStreamEnabled) {
    return;
  }
  static unsigned long lastUsbFrameMs = 0;
  unsigned long nowMs = millis();
  if (nowMs - lastUsbFrameMs < 70) {
    return;
  }
  lastUsbFrameMs = nowMs;

  camera_fb_t* fb = esp_camera_fb_get();
  if (!fb) {
    return;
  }

  const uint8_t magic[4] = {0xAA, 0x55, 0xAA, 0x55};
  uint32_t len = (uint32_t)fb->len;
  Serial.write(magic, 4);
  Serial.write((const uint8_t*)&len, 4);
  Serial.write(fb->buf, fb->len);
  esp_camera_fb_return(fb);
}

void handleSerialCommands() {
  static String serialBuf = "";
  while (Serial.available() > 0) {
    char c = (char)Serial.read();
    if (c == '\n' || c == '\r') {
      serialBuf.trim();
      serialBuf.toLowerCase();
      if (serialBuf.length() > 0) {
        if (serialBuf == "cam_on") {
          usbStreamEnabled = true;
        } else if (serialBuf == "cam_off") {
          usbStreamEnabled = false;
        } else if (applyGesture(serialBuf)) {
          if (!usbStreamEnabled) {
            Serial.printf("[SERIAL] OK:%s\n", serialBuf.c_str());
          }
        }
        serialBuf = "";
      }
    } else if (serialBuf.length() < 32) {
      serialBuf += c;
    }
  }
}

void loop() {
  server.handleClient();
  updateTonePattern();
  handleStreamClient();
  handleSerialCommands();
  handleUsbStream();
}
