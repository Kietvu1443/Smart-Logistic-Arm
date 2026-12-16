"""In-memory serial transcript. Incoming fragments and commands stay inspectable."""

from collections import deque


class MentorTranscript:
    def __init__(self, *fragments, on_write=None):
        self._incoming = deque(fragments)
        self._on_write = on_write
        self.writes = []
        self.connected = True

    def feed(self, *fragments):
        self._incoming.extend(fragments)

    def read(self, size):
        self._require_connection()
        if not self._incoming:
            return b""
        fragment = self._incoming.popleft()
        if len(fragment) > size:
            self._incoming.appendleft(fragment[size:])
        return fragment[:size]

    def write(self, data):
        self._require_connection()
        self.writes.append(data)
        if self._on_write is not None:
            self._incoming.extend(self._on_write(data))
        return len(data)

    def _require_connection(self):
        if not self.connected:
            raise OSError("transcript disconnected")
