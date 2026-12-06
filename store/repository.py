import hashlib
import os
from pathlib import Path
from uuid import uuid4

from common.api import ApiError
from common.db import Database, now
from common.models import Artifact


class ArtifactRepository:
    def __init__(self, data_dir: Path):
        self.files = data_dir / "files"
        self.files.mkdir(parents=True, exist_ok=True)
        self.db = Database(data_dir / "store.sqlite3", """
            CREATE TABLE IF NOT EXISTS artifacts (
                id TEXT PRIMARY KEY, filename TEXT NOT NULL, size INTEGER NOT NULL,
                sha256 TEXT NOT NULL, created_at TEXT NOT NULL
            );
        """)

    def get(self, artifact_id: str) -> Artifact:
        with self.db.connect() as connection:
            row = connection.execute("SELECT * FROM artifacts WHERE id = ?", (artifact_id,)).fetchone()
        if row is None:
            raise ApiError(404, "ARTIFACT_NOT_FOUND", "Артефакт не найден.")
        return Artifact.model_validate(dict(row))

    def put(self, artifact_id: str, filename: str, data: bytes) -> Artifact:
        digest = hashlib.sha256(data).hexdigest()
        artifact = Artifact(id=artifact_id, filename=filename, size=len(data), sha256=digest, created_at=now())
        with self.db.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute("SELECT * FROM artifacts WHERE id = ?", (artifact_id,)).fetchone()
            if row is not None:
                existing = Artifact.model_validate(dict(row))
                if existing.sha256 != digest or existing.filename != filename:
                    raise ApiError(409, "ARTIFACT_CONFLICT", "Этот идентификатор уже занят другим файлом.")
                if not (self.files / artifact_id).is_file():
                    raise ApiError(500, "ARTIFACT_CONTENT_MISSING", "Содержимое сохранённого артефакта отсутствует.")
                return existing
            temporary = self.files / f"{artifact_id}.{uuid4()}.tmp"
            try:
                temporary.write_bytes(data)
                os.replace(temporary, self.files / artifact_id)
                connection.execute("INSERT INTO artifacts VALUES (?, ?, ?, ?, ?)", (
                    artifact_id, filename, len(data), digest, artifact.created_at.isoformat(),
                ))
            finally:
                temporary.unlink(missing_ok=True)
        return artifact
