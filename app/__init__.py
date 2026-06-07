"""
app/__init__.py
===============
Application factory. `create_app()` builds and configures the Flask app:
  * configures logging at the level from config.ini
  * enables CORS so the mobile app can call the REST API from any origin
  * registers the REST blueprints (itinerary, places)
  * serves the simple HTML test page at "/"
  * installs JSON error handlers so clients always get JSON, never HTML errors
"""

from flask import Flask, jsonify, render_template
from flask_cors import CORS

from app.config import config
from app.utils.logger import configure_root_logger, get_logger

log = get_logger(__name__)


def create_app() -> Flask:
    configure_root_logger(config.log_level)
    log.info("Creating Flask app (debug=%s, provider=%s)", config.debug, config.llm_provider)

    app = Flask(__name__, template_folder="views/templates", static_folder="views/static")
    CORS(app)  # allow the mobile client / web test page to call us

    # --- register REST blueprints ---
    from app.controllers.itinerary_controller import itinerary_bp
    from app.controllers.places_controller import places_bp
    app.register_blueprint(itinerary_bp)
    app.register_blueprint(places_bp)

    # --- the test page (V in MVC) ---
    @app.get("/")
    def index():
        # Pass the Maps key so the page can render route maps (needs Maps
        # JavaScript API + Directions API enabled on the key).
        return render_template("index.html", maps_key=config.google_maps_key)

    # --- health check (useful for Docker / load balancers) ---
    @app.get("/health")
    def health():
        return jsonify({"status": "ok", "provider": config.llm_provider})

    # --- JSON error handlers ---
    @app.errorhandler(404)
    def not_found(_):
        return jsonify({"error": "Not found"}), 404

    @app.errorhandler(500)
    def server_error(err):
        log.error("Unhandled 500: %s", err, exc_info=True)
        return jsonify({"error": "Internal server error"}), 500

    log.info("App ready. Routes: %s", sorted(r.rule for r in app.url_map.iter_rules()))
    return app
