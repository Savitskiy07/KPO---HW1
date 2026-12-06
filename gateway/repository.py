import json
from pathlib import Path
from uuid import uuid4

from common.api import ApiError
from common.db import Database, now
from common.models import Assignment, ErrorDetail, Submission


class SubmissionRepository:
    def __init__(self, data_dir: Path):
        self.db = Database(data_dir / "gateway.sqlite3", """
            CREATE TABLE IF NOT EXISTS submissions (
                id TEXT PRIMARY KEY, student_id TEXT NOT NULL, assignment_id TEXT NOT NULL,
                artifact_id TEXT NOT NULL, filename TEXT NOT NULL, status TEXT NOT NULL,
                created_at TEXT NOT NULL, updated_at TEXT NOT NULL, error TEXT
            );
            CREATE INDEX IF NOT EXISTS submissions_assignment ON submissions(assignment_id);
        """)

    @staticmethod
    def decode(row) -> Submission:
        data = dict(row)
        data["error"] = json.loads(data["error"]) if data["error"] else None
        return Submission.model_validate(data)

    def create(self, student_id: str, assignment_id: str, filename: str) -> Submission:
        identifier, timestamp = str(uuid4()), now()
        with self.db.connect() as connection:
            connection.execute("INSERT INTO submissions VALUES (?, ?, ?, ?, ?, ?, ?, ?, NULL)", (
                identifier, student_id, assignment_id, identifier, filename, "storing", timestamp, timestamp,
            ))
        return self.get(identifier)

    def get(self, submission_id: str) -> Submission:
        with self.db.connect() as connection:
            row = connection.execute("SELECT * FROM submissions WHERE id = ?", (submission_id,)).fetchone()
        if row is None:
            raise ApiError(404, "SUBMISSION_NOT_FOUND", "Сдача не найдена.")
        return self.decode(row)

    def update(self, submission_id: str, status: str, error: ErrorDetail | None = None) -> Submission:
        with self.db.connect() as connection:
            connection.execute("UPDATE submissions SET status = ?, updated_at = ?, error = ? WHERE id = ?", (
                status, now(), error.model_dump_json() if error else None, submission_id,
            ))
        return self.get(submission_id)

    def claim_retry(self, submission_id: str) -> Submission:
        with self.db.connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute("SELECT * FROM submissions WHERE id = ?", (submission_id,)).fetchone()
            if row is None:
                raise ApiError(404, "SUBMISSION_NOT_FOUND", "Сдача не найдена.")
            submission = self.decode(row)
            if submission.status in {"storing", "analyzing"}:
                raise ApiError(409, "SUBMISSION_BUSY", "Проверка этой сдачи уже выполняется.")
            if submission.status == "error":
                connection.execute("UPDATE submissions SET status = 'analyzing', error = NULL, updated_at = ? WHERE id = ?", (now(), submission_id))
        return self.get(submission_id)

    def recover_interrupted(self) -> None:
        error = ErrorDetail(code="INTERRUPTED", message="Обработка прервана перезапуском. Доступен повтор проверки сохранённого файла.")
        with self.db.connect() as connection:
            connection.execute("UPDATE submissions SET status = 'error', error = ?, updated_at = ? WHERE status IN ('storing', 'analyzing')", (error.model_dump_json(), now()))

    def list_for_assignment(self, assignment_id: str) -> list[Submission]:
        with self.db.connect() as connection:
            rows = connection.execute("SELECT * FROM submissions WHERE assignment_id = ? ORDER BY created_at DESC", (assignment_id,)).fetchall()
        return [self.decode(row) for row in rows]

    def assignments(self) -> list[Assignment]:
        with self.db.connect() as connection:
            rows = connection.execute("SELECT assignment_id, COUNT(*) AS submissions FROM submissions GROUP BY assignment_id ORDER BY MAX(created_at) DESC").fetchall()
        return [Assignment.model_validate(dict(row)) for row in rows]
