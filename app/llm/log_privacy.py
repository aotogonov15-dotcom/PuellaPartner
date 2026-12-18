"""Suppress HTTP dependency diagnostics on the owning request thread only."""
import logging
from threading import get_ident


class PrivateTransportLogs(logging.Filter):
    NAMES = ("httpx", "httpcore.connection", "httpcore.connection_pool",
             "httpcore.http11", "httpcore.http2", "httpcore.proxy", "httpcore.socks")

    def __init__(self):
        super().__init__()
        self.thread_id = None
        self.loggers = []

    def start(self):
        if self.thread_id is not None:
            return
        self.thread_id = get_ident()
        names = set(self.NAMES)
        names.update(name for name in logging.Logger.manager.loggerDict
                     if name == "httpx" or name.startswith(("httpx.", "httpcore.")))
        self.loggers = [logging.getLogger(name) for name in names]
        for logger in self.loggers:
            logger.addFilter(self)

    def filter(self, record):
        return record.thread != self.thread_id

    def close(self):
        for logger in self.loggers:
            logger.removeFilter(self)
        self.loggers = []
        self.thread_id = None
