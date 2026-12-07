"""Embed in the single campaign runner. A heartbeat measures process liveness."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import socket
import threading
import time
import uuid


@contextmanager
def heartbeat(directory, interval=15):
    directory = Path(directory)
    process = {"instance": uuid.uuid4().hex, "host": socket.gethostname(), "pid": os.getpid()}
    details = {"operation": "startup", "process": "running"}
    lock = threading.Lock()
    stop = threading.Event()

    def publish(**changes):
        with lock:
            details.update(changes)
            record = {**process, **details, "updated_unix": time.time()}
            tmp = directory / ("." + process["instance"] + ".heartbeat")
            tmp.write_text(json.dumps(record), encoding="utf-8")
            tmp.replace(directory / "heartbeat.json")

    def pulse():
        while not stop.wait(interval):
            publish()

    publish()
    thread = threading.Thread(target=pulse, name="campaign-heartbeat", daemon=True)
    thread.start()
    outcome = "interrupted"
    try:
        yield publish
        outcome = "exited"
    finally:
        stop.set()
        thread.join()
        publish(process=outcome)
