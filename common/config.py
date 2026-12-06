import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Settings:
    data_dir: Path
    store_url: str = "http://127.0.0.1:8001"
    analysis_url: str = "http://127.0.0.1:8002"
    max_file_bytes: int = 10 * 1024 * 1024
    request_timeout: float = 15.0

    @classmethod
    def from_env(cls, service: str) -> "Settings":
        return cls(
            data_dir=Path(os.getenv("DATA_DIR", f"data/{service}")),
            store_url=os.getenv("STORE_URL", "http://127.0.0.1:8001").rstrip("/"),
            analysis_url=os.getenv("ANALYSIS_URL", "http://127.0.0.1:8002").rstrip("/"),
            max_file_bytes=int(os.getenv("MAX_FILE_BYTES", str(10 * 1024 * 1024))),
            request_timeout=float(os.getenv("REQUEST_TIMEOUT", "15" if service == "gateway" else "5")),
        )
