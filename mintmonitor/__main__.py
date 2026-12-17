import logging
from .config import Settings
from .monitor import Monitor
from .server import serve
from .storage import Storage

def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    try:
        settings = Settings.load()
    except (ValueError, TypeError, OSError, AttributeError) as exc:
        raise SystemExit(f"Configuration error: {exc}") from None
    storage = Storage(settings.db)
    monitor = Monitor(settings, storage)
    monitor.start()
    try:
        serve(settings, storage)
    except KeyboardInterrupt:
        pass
    finally:
        monitor.stop.set()

if __name__ == "__main__":
    main()
