"""In-memory USB transport for tests using the production Stream Deck drivers."""

from queue import Empty, Queue

from StreamDeck.Transport.Transport import TransportError


class ReportTransport:
    def __init__(self, path):
        self.uri = path
        self.opened = False
        self.reports = Queue()

    def path(self):
        return self.uri

    def open(self):
        self.opened = True

    def close(self):
        self.opened = False

    def is_open(self):
        return self.opened

    def read(self, length):
        if not self.opened:
            raise TransportError("Test device disconnected")
        try:
            report = self.reports.get(timeout=.01)
        except Empty:
            return None
        assert len(report) == length
        return report
