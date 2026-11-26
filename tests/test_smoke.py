from app import app


def test_app_has_health_route():
    assert "/health" in {r.path for r in app.routes}


def test_http_client_loggers_do_not_log_request_urls():
    import logging

    import config.logging_config as logging_config

    logging_config._configured = False
    logging_config.get_logger("x")
    assert logging.getLogger("httpx").level == logging.WARNING
    assert logging.getLogger("httpcore").level == logging.WARNING
