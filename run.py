"""
run.py
======
Development entrypoint:  python run.py
In Docker we use gunicorn instead (see Dockerfile) for a production server.
"""

from app import create_app
from app.config import config
from app.utils.logger import get_logger

log = get_logger(__name__)

app = create_app()  # module-level so gunicorn can import "run:app"

if __name__ == "__main__":
    log.info("Starting dev server on %s:%s", config.host, config.port)
    app.run(host=config.host, port=config.port, debug=config.debug)
