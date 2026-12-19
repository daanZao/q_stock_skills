import os

PRODUCTION_ENV = "QSTOCK_QFQ_WRITE_ENABLE_PRODUCTION"
DEFAULT_INCREMENTAL_MAX_RUNTIME_SECONDS = 7200


def is_production_enabled() -> bool:
    return os.environ.get(PRODUCTION_ENV) == "true"
