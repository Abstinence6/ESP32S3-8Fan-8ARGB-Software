// Test-only bridge: PTY carries bytes into the production C6 setup()/loop().
#include <cassert>
#include <cerrno>
#include <chrono>
#include <cstdio>
#include <poll.h>
#include <unistd.h>
#include "Arduino.h"
#include "Adafruit_NeoPixel.h"

void setup();
void loop();

int main() {
    unsigned restarts = 0;
    Adafruit_NeoPixel::observeShow([&](uint16_t pin) {
        assert(restarts == 1 && pin == 18); // Synthetic wiring; not a pin recommendation.
        std::fprintf(stderr, "NeoPixel %u %zu\n", pin, Adafruit_NeoPixel::shown(pin).size());
    });
    setup();
    mock::digitalLevels[1] = HIGH; // Synthetic isolated PWR_LED signal.
    const auto start = std::chrono::steady_clock::now();
    for (;;) {
        pollfd tty{STDIN_FILENO, POLLIN, 0};
        const int ready = poll(&tty, 1, 2);
        if (ready < 0 && errno == EINTR) continue;
        assert(ready >= 0);
        if (ready) {
            char bytes[1024];
            const ssize_t size = read(tty.fd, bytes, sizeof(bytes));
            if (size == 0 || (size < 0 && errno == EIO)) break;
            assert(size > 0);
            Serial.send(std::string(bytes, size));
        }
        mock::currentMs = std::chrono::duration_cast<std::chrono::milliseconds>(
            std::chrono::steady_clock::now() - start).count();
        loop();
        if (!Serial.out.empty()) {
            assert(write(tty.fd, Serial.out.data(), Serial.out.size()) == static_cast<ssize_t>(Serial.out.size()));
            Serial.out.clear();
        }
        if (ESP.restartCalls != restarts) {
            restarts = ESP.restartCalls;
            assert(restarts == 1);
            assert(mock::gpioEvents.empty());
            setup(); // Emulate restart while retaining mock NVS.
            std::fputs("Native restart complete\n", stderr);
        }
    }
    assert(restarts == 1 && mock::gpioEvents.size() == 2 && mock::pwmSetupCalls == 0);
    for (const auto& event : mock::gpioEvents) {
        assert(event.kind == mock::GpioEvent::Mode && event.value == INPUT);
        assert(event.pin == 0 || event.pin == 1);
    }
}