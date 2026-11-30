"""Optional peripheral UI capabilities; hardware support comes from ESP32."""
PC_POWER = True
LOCAL_ESP_SENSORS = True  # use only after firmware capability discovery

LOCAL_COMMANDS = frozenset(("HTEMP?", "HTLIST?", "HTSCAN", "HTMAP", "HTMAP?",
                            "HTMODE", "HTMODE?", "DS18B20", "DS18B20?", "NTC", "NTC?"))

def command_allowed(message: str) -> bool:
    words = message.upper().split()
    if not words:
        return True
    return ((PC_POWER or words[0] != "PC") and
            (LOCAL_ESP_SENSORS or words[0] not in LOCAL_COMMANDS))
