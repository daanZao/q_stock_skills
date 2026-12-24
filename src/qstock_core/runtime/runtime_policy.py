import os

PRODUCTION_ENV = "QSTOCK_QFQ_WRITE_ENABLE_PRODUCTION"
DEFAULT_INCREMENTAL_MAX_RUNTIME_SECONDS = 7200
# #432：日常增量自愈（append_daily_qfq 候选事件核验不符 → 单票 qfq-refresh）在已授权
# 运行上下文内写生产，不要求外部生产开关；只放开 refresh 单票路径，批量/整窗入口不变。
DAILY_INCREMENT_RECOVERY_AUTHORIZATION = "daily_increment_recovery"


def is_production_enabled() -> bool:
    return os.environ.get(PRODUCTION_ENV) == "true"
