"""外部数据获取侧 Parquet staging 与输入快照封板工具包（D0 / #462）。

仅供外部数据获取侧调用；因子域（`qstock_factor`）运行期严禁 import 本包或回查上游/PG。
"""

from .baostock_staging import map_baostock_stock_basic
from .common import (
    ADJUST_FACTOR_5_FIELDS,
    FINANCIAL_APIS,
    INPUT_DATA_VERSION_PAYLOAD_KEYS,
    RAW_14_FIELDS,
    SCHEMA_VERSION,
    TUSHARE_APIS,
    ContentValidationError,
    ContentValidationRefusalError,
    FactorStagingError,
    PermissionOrQuotaError,
    SnapshotIntegrityError,
    canonical_business_json,
    canonical_json,
    canonical_sha256,
    compute_input_data_version,
    dedup_financial_rows,
    mask_secret,
    sha256_bytes,
    sha256_file,
    validate_throttle_interval,
)

__all__ = [
    "ADJUST_FACTOR_5_FIELDS",
    "FINANCIAL_APIS",
    "INPUT_DATA_VERSION_PAYLOAD_KEYS",
    "RAW_14_FIELDS",
    "SCHEMA_VERSION",
    "TUSHARE_APIS",
    "ContentValidationError",
    "ContentValidationRefusalError",
    "FactorStagingError",
    "PermissionOrQuotaError",
    "SnapshotIntegrityError",
    "canonical_business_json",
    "canonical_json",
    "canonical_sha256",
    "compute_input_data_version",
    "dedup_financial_rows",
    "map_baostock_stock_basic",
    "mask_secret",
    "sha256_bytes",
    "sha256_file",
    "validate_throttle_interval",
]
