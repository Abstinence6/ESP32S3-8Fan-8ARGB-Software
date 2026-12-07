"""Private IPv4 endpoint and legacy hardware identifiers shared by LAN protocols."""
from ipaddress import IPv4Address, IPv4Network

LEGACY_TARGETS = ("FANARGB-OTA-V1:N16R8-R2-DC", "FANARGB-OTA-V1:N16R8-R2-LOCKED",
                  "FANARGB-OTA-V1:N16R8-PROTO-DC", "FANARGB-OTA-V1:N16R8-PROTO-LOCKED",
                  "FANARGB-OTA-V1:N16R8-PROTO2-DC", "FANARGB-OTA-V1:N16R8-PROTO2-LOCKED",
                  "FANARGB-OTA-V1:N16R8-LC25-DC", "FANARGB-OTA-V1:N16R8-LC25-LOCKED")
PRIVATE_NETWORKS = tuple(map(IPv4Network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")))


def address(value: str) -> str:
    ip = IPv4Address(value.strip())
    if not any(ip in network for network in PRIVATE_NETWORKS):
        raise ValueError("Потрібна локальна IPv4-адреса ESP32")
    return str(ip)