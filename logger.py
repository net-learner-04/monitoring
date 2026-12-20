import logging
from logging.handlers import TimedRotatingFileHandler

from config import BASE


def configure():
    directory = BASE / "log"
    directory.mkdir(exist_ok=True)
    handler = TimedRotatingFileHandler(
        directory / "server.log", when="midnight", backupCount=7, encoding="utf-8"
    )
    logging.basicConfig(
        handlers=[handler, logging.StreamHandler()],
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
    )
