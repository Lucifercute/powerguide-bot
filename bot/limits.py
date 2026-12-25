"""How many heavy programs run at once in one process: LibreOffice and Chrome take hundreds of MB each,
and the containers have 512 MB (the site) and 2 GB (the worker). The rest wait for their turn."""
import asyncio
import threading
from contextlib import asynccontextmanager


class Slots:
    """Places shared by the event loop and the threads. Waiting in the loop does not hold a thread."""

    def __init__(self, count: int):
        self._free = threading.BoundedSemaphore(count)

    def __enter__(self):
        self._free.acquire()

    def __exit__(self, *_):
        self._free.release()

    @asynccontextmanager
    async def turn(self):
        while not self._free.acquire(blocking=False):
            await asyncio.sleep(.1)
        try:
            yield
        finally:
            self._free.release()


LIBREOFFICE = Slots(1)  # Word and PowerPoint files into PDF
POWERPOINT = Slots(2)  # building and checking a presentation in Chrome
