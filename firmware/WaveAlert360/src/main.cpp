#include <Arduino.h>

static_assert(DO0 == 40, "EdgeBox ESP-100 DO0 must map to GPIO 40.");

namespace {
constexpr uint32_t kSwitchIntervalMs = 3000;
bool redLightOn = false;
uint32_t lastSwitchMs = 0;
}

void setup() {
    pinMode(DO0, OUTPUT);
    digitalWrite(DO0, LOW);

    Serial.begin(115200, SERIAL_8N1, RXD, TXD);
    Serial.println("WaveAlert360: DO0 / GPIO 40 red light OFF (commanded)");
    lastSwitchMs = millis();
}

void loop() {
    const uint32_t now = millis();
    if (now - lastSwitchMs >= kSwitchIntervalMs) {
        redLightOn = !redLightOn;
        digitalWrite(DO0, redLightOn ? HIGH : LOW);
        lastSwitchMs = now;
        Serial.println(redLightOn
                           ? "WaveAlert360: DO0 / GPIO 40 red light ON (commanded)"
                           : "WaveAlert360: DO0 / GPIO 40 red light OFF (commanded)");
    }

    delay(1);
}
