"""Set up local OTA keys, or deliver one app over HTTPS from a USB maintenance session."""

import argparse
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from ipaddress import IPv4Address
import json
from pathlib import Path
import re
import secrets
import ssl
import sys
import threading
import time

from flash_esp32 import check_app
import flash_history

ROOT = Path(__file__).resolve().parents[1]
KEYS = ROOT / "secrets/ota"
TLS_NAME = "robot-ota.local"
STATUS = re.compile(r"OTA_STATUS slot=(ota_[01]) state=(\d+) version=(\S+) variant=(\S+) elf=([0-9a-f]{64}) "
                    r"ip=(\d+\.\d+\.\d+\.\d+)(?: serial=([0-9a-f]{16}))?$")


def init():
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

    def key(bits):
        return rsa.generate_private_key(public_exponent=65537, key_size=bits)

    def save_key(name, value):
        with (KEYS / name).open("xb") as out:
            out.write(value.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                          serialization.NoEncryption()))

    KEYS.mkdir(parents=True, exist_ok=True)
    names = ("signing.pem", "ca.pem", "server.pem", "server-key.pem")
    def ensure_control_key():
        path = KEYS / "control.key"
        if not path.exists():
            with path.open("xb") as out:
                out.write(secrets.token_bytes(32))
        elif path.stat().st_size != 32:
            raise ValueError("OTA control.key must be 32 bytes; restore the existing key")
    existing = [name for name in names if (KEYS / name).exists()]
    if len(existing) == len(names):
        ensure_control_key()
        print(f"Using existing keys: {KEYS}")
        return
    if existing:
        raise ValueError("Incomplete OTA key set: restore the missing files; do not regenerate the signing key")

    now = datetime.now(timezone.utc)
    ca = key(2048)
    leaf = key(2048)
    ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Robot OTA maintenance CA")])
    server_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, TLS_NAME)])

    def builder(subject, issuer, public, days):
        return (x509.CertificateBuilder().subject_name(subject).issuer_name(issuer)
                .public_key(public).serial_number(x509.random_serial_number())
                .not_valid_before(now - timedelta(days=1)).not_valid_after(now + timedelta(days=days)))

    ca_cert = (builder(ca_name, ca_name, ca.public_key(), 3650)
               .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
               .sign(ca, hashes.SHA256()))
    server_cert = (builder(server_name, ca_name, leaf.public_key(), 1825)
                   .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
                   .add_extension(x509.SubjectAlternativeName([x509.DNSName(TLS_NAME)]), critical=False)
                   .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
                   .sign(ca, hashes.SHA256()))
    save_key("signing.pem", key(3072))
    save_key("server-key.pem", leaf)
    (KEYS / "ca.pem").write_bytes(ca_cert.public_bytes(serialization.Encoding.PEM))
    (KEYS / "server.pem").write_bytes(server_cert.public_bytes(serialization.Encoding.PEM))
    ensure_control_key()
    print(f"Created OTA keys in {KEYS}")


def image(build):
    args = json.loads((build / "flasher_args.json").read_text(encoding="utf-8"))
    path = build / args["app"]["file"]
    check_app(path)
    app = path.read_bytes()
    descriptor = app[32:288]
    version = descriptor[16:48].split(b"\0", 1)[0].decode("ascii")
    flavor, console = (build / "ota_variant.txt").read_text(encoding="ascii").split()
    return app, version, f"{flavor}/{console}", descriptor[144:176].hex()


def wait_for(port, timeout, log, predicate, send="ota status"):
    import serial

    end = time.monotonic() + timeout
    buffer = bytearray()
    while time.monotonic() < end:
        dev = serial.Serial(baudrate=115200, timeout=0.25, write_timeout=1)
        dev.port = port
        dev.dtr = dev.rts = False
        try:
            dev.open()
        except serial.SerialException:
            time.sleep(0.3)
            continue
        buffer.clear()
        next_status = 0.0
        pending = send
        try:
            while time.monotonic() < end:
                if pending is not None:
                    dev.write(("\n" + pending + "\n").encode("ascii"))
                    pending = None
                    next_status = time.monotonic() + 2
                data = dev.read(dev.in_waiting or 1)
                if data:
                    buffer.extend(data)
                    while b"\n" in buffer:
                        raw, _, rest = buffer.partition(b"\n")
                        buffer[:] = rest
                        line = raw.decode("utf-8", errors="replace").strip()
                        if line:
                            log(line)
                            found = predicate(line)
                            if found is not None:
                                return found
                if send == "ota status" and time.monotonic() >= next_status:
                    pending = send
        except OSError:
            if send != "ota status":
                raise
            continue
        finally:
            dev.close()
    raise TimeoutError(f"No expected OTA response on {port}")


def run(opts, log):
    app, version, variant, elf_id = image(opts.build)
    if opts.bad_signature:
        if app[-4096:-4093] != b"\xe7\x02\x00":
            raise ValueError("Expected an RSA Secure Boot v2 signature sector")
        offset = len(app) - 4096
        app = app[:offset] + bytes([app[offset] ^ 1]) + app[offset + 1:]
    def online_status(line):
        found = STATUS.search(line)
        return found if found and found[6] != "0.0.0.0" else None

    before = wait_for(opts.com, 25, log, online_status)
    old_slot, state, _, old_variant, old_id, device_ip, device_serial = before.groups()
    if state != "2":
        raise ValueError("Running image is not a confirmed OTA baseline")
    if opts.reset_at and (not old_variant.endswith("/bench-uart") or not variant.endswith("/bench-uart")):
        raise ValueError("Reset injection is reserved for FTDI bench images")
    if variant.endswith("-fault") and opts.expect != "rollback":
        raise ValueError("Watchdog image requires --expect rollback")
    if old_variant.split('/')[1] != variant.split('/')[1] and not (
        old_variant.endswith("/bench-uart") and variant.split('/')[1] in ("bench-fault", "bench-uart-fault")
        and opts.expect == "rollback"
    ):
        raise ValueError("Target uses a different maintenance console; choose a matching build")
    if old_variant.split('/')[0] != variant.split('/')[0] and not opts.switch_variant:
        raise ValueError("Normal/emergency change requires --switch-variant")
    if opts.serial and opts.serial.lower() != device_serial:
        raise ValueError(f"Selected board serial is {device_serial}, expected {opts.serial}")
    print(f"Selected {opts.com} ({device_ip}) serial={device_serial or '-'}: {old_slot} -> {version} {variant}, ELF {elf_id[:16]}")

    route = f"/{elf_id}.bin"
    ready = threading.Event()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path != route or self.client_address[0] != device_ip:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(len(app)))
            self.end_headers()
            ready.set()
            if opts.truncate:
                self.wfile.write(app[:len(app) // 2])
            else:
                self.wfile.write(app)

    with ThreadingHTTPServer((str(opts.bind), opts.port), Handler) as server:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(KEYS / "server.pem", KEYS / "server-key.pem")
        server.socket = context.wrap_socket(server.socket, server_side=True)
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            url = f"https://{opts.bind}:{server.server_port}{route}"

            def transfer(line):
                if "OTA_STAGED" in line:
                    return True
                if "OTA_ERROR " in line:
                    return False
                return None

            command = f"ota install {elf_id} {int(time.time())} {url}"
            if opts.reset_at:
                marker = "OTA_PROGRESS" if opts.reset_at == "write" else "OTA_TRIAL slot="
                reached = wait_for(opts.com, 150, log, lambda line: True if marker in line else transfer(line) if "OTA_ERROR " in line else None, command)
                if not reached:
                    raise ValueError(f"Device stopped before reset point: {marker}")
                from esptool.reset import HardReset
                import serial
                with serial.Serial(opts.com, 115200, timeout=1) as dev:
                    dev.dtr = False
                    HardReset(dev).reset()
                print(f"Asserted ESP32 EN after {marker}")
            else:
                staged = wait_for(opts.com, 150, log, transfer, command)
                if staged != (opts.expect != "rejected"):
                    raise ValueError(f"Unexpected transfer result: staged={staged}; expect={opts.expect}")
            after = wait_for(opts.com, 35, log, lambda line: STATUS.search(line))
            slot, state, actual_version, actual_variant, image_id, _, serial_after = after.groups()
            if opts.expect == "updated":
                ok = slot != old_slot and state == "2" and image_id == elf_id and actual_version == version and actual_variant == variant
            else:
                ok = slot == old_slot and state == "2" and image_id == old_id
            if not ok or not ready.is_set() or (device_serial and serial_after != device_serial):
                raise ValueError(f"Unexpected result: {after.group(0)}; HTTPS served={ready.is_set()}")
            if opts.expect == "updated":
                flash_history.record(serial_after, "USB 触发 OTA")
            print(f"OTA {opts.expect}: {slot} {actual_version} {actual_variant} {image_id[:16]}")
        finally:
            server.shutdown()
            worker.join()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("init", help="Generate one signing identity and HTTPS server certificate")
    status = sub.add_parser("status")
    status.add_argument("--com", required=True)
    push = sub.add_parser("install")
    push.add_argument("--com", required=True)
    push.add_argument("--build", type=Path, required=True)
    push.add_argument("--bind", type=IPv4Address, required=True, help="PC address reachable from ESP32 Wi-Fi")
    push.add_argument("--port", type=int, default=8443)
    push.add_argument("--serial", help="Require this board's 16-digit hashed serial")
    push.add_argument("--switch-variant", action="store_true")
    push.add_argument("--expect", choices=("updated", "rollback", "rejected"), default="updated")
    push.add_argument("--verbose", action="store_true", help="Include other firmware logs")
    faults = push.add_mutually_exclusive_group()
    faults.add_argument("--truncate", action="store_true", help="Bench only: interrupt HTTP response halfway")
    faults.add_argument("--bad-signature", action="store_true", help="Bench only: corrupt the signature block")
    faults.add_argument("--reset-at", choices=("write", "trial"), help="FTDI bench: reset at first write progress or trial entry")
    opts = parser.parse_args()
    def log(line):
        status = STATUS.search(line)
        if status and not getattr(opts, "verbose", False):
            print(status.group(0), flush=True)
            return
        if "OTA_STATUS" in line and not getattr(opts, "verbose", False):
            return  # Incomplete line from an attached serial console.
        if getattr(opts, "verbose", False) or any(tag in line for tag in ("OTA_", "task_wdt:", "secure_boot_v2", "esp_https_ota:")):
            print(line, flush=True)
    if opts.command == "init":
        init()
    elif opts.command == "status":
        wait_for(opts.com, 12, log, lambda line: STATUS.search(line))
    else:
        if (opts.truncate or opts.bad_signature) and opts.expect != "rejected":
            parser.error("Fault injection requires --expect rejected")
        if opts.reset_at and opts.expect != ("rejected" if opts.reset_at == "write" else "rollback"):
            parser.error("Reset injection requires --expect rejected for write or --expect rollback for trial")
        run(opts, log)


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, KeyError) as exc:
        print(f"OTA error: {exc}", file=sys.stderr)
        sys.exit(1)
