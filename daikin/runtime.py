import logging
import os
import signal
import socket
import threading

stop = threading.Event()


def setup():
    os.umask(0o027)
    logging.basicConfig(level=os.getenv("LOG_LEVEL") or "INFO",
                        format="%(levelname)s %(name)s %(message)s")
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.set())


def notify(message):
    address = os.getenv("NOTIFY_SOCKET")
    if address:
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
                sock.settimeout(1)
                sock.connect("\0" + address[1:] if address.startswith("@") else address)
                sock.sendall(message.encode())
        except OSError:
            logging.warning("systemd notification failed")


def progress():
    notify("WATCHDOG=1")


def pause(seconds):
    if stop.wait(seconds):
        raise InterruptedError("Service stopping")
