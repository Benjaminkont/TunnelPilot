"""Called by the private TLS transport *after* peer verification, never writes stdout."""

import json
import os
import socket
import struct
import threading
import time
from pathlib import Path


def start(conn):
    destination = Path(os.environ["TP_METRICS"]) / os.environ["TP_GENERATION"]

    def observe():
        while True:
            try:
                info = conn.getsockopt(socket.IPPROTO_TCP, 0x106, 112)
                sample = dict(
                    at=time.time(),
                    rtt=struct.unpack_from("=I", info, 44)[0],
                    retrans=struct.unpack_from("=Q", info, 72)[0],
                )
                tmp = destination.with_suffix(".tmp")
                tmp.write_text(json.dumps(sample))
                tmp.replace(destination)
            except (OSError, struct.error):
                if conn.fileno() < 0:
                    return
            time.sleep(2)

    threading.Thread(target=observe, daemon=True).start()
