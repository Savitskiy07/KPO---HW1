from pathlib import Path

from common.api import ApiError
from common.db import Database
from common.models import AnalysisRequest, Report


class ReportRepository:
    def __init__(self, data_dir: Path):
        self.db = Database(data_dir / "analysis.sqlite3", """
            CREATE TABLE IF NOT EXISTS reports (
                id TEXT PRIMARY KEY, assignment_id TEXT NOT NULL, payload TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS reports_assignment ON reports(assignment_id);
        """)

    def get(self, submission_id: str) -> Report | None:
        with self.db.connect() as connection:
            row = connection.execute("SELECT payload FROM reports WHERE id = ?", (submission_id,)).fetchone()
        return Report.model_validate_json(row["payload"]) if row else None

    def list_for_assignment(self, assignment_id: str) -> list[Report]:
        with self.db.connect() as connection:
            rows = connection.execute("SELECT payload FROM reports WHERE assignment_id = ? ORDER BY rowid DESC", (assignment_id,)).fetchall()
        return [Report.model_validate_json(row["payload"]) for row in rows]

    def save(self, report: Report) -> Report:
        with self.db.connect() as connection:
            connection.execute("INSERT OR IGNORE INTO reports VALUES (?, ?, ?)", (
                str(report.id), report.assignment_id, report.model_dump_json(),
            ))
        stored = self.get(str(report.id))
        self.check_identity(stored, report)
        return stored

    @staticmethod
    def check_identity(report: Report, request: AnalysisRequest) -> None:
        if any(getattr(report, key) != getattr(request, key) for key in AnalysisRequest.model_fields):
            raise ApiError(409, "REPORT_CONFLICT", "Для этой сдачи уже сохранён отчёт с другими метаданными.")
