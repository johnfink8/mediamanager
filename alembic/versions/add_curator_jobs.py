"""Schedule the editor and weekly movie screen refresh."""

from datetime import datetime, timedelta, timezone

from apscheduler.jobstores.base import JobLookupError
from apscheduler.jobstores.sqlalchemy import SQLAlchemyJobStore
from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.interval import IntervalTrigger

from alembic import op

revision = "add_curator_jobs"
down_revision = "add_annotation_repair_job"
branch_labels = None
depends_on = None

JOBS = {
    "run_editorial": timedelta(minutes=2),
    "refresh_movie_screen": timedelta(days=7),
}


def scheduler() -> BackgroundScheduler:
    instance = BackgroundScheduler(timezone="UTC")
    instance.add_jobstore(SQLAlchemyJobStore(engine=op.get_bind().engine))
    instance.start(paused=True)
    return instance


def upgrade() -> None:
    instance = scheduler()
    try:
        for job, interval in JOBS.items():
            instance.add_job(
                f"indexer_utils.jobs:{job}",
                trigger=IntervalTrigger(
                    seconds=int(interval.total_seconds()), timezone="UTC"
                ),
                next_run_time=datetime.now(timezone.utc) + timedelta(minutes=2),
                id=job,
                replace_existing=True,
                misfire_grace_time=None,
                coalesce=True,
                max_instances=1,
            )
    finally:
        instance.shutdown(wait=False)


def downgrade() -> None:
    instance = scheduler()
    try:
        for job in JOBS:
            try:
                instance.remove_job(job)
            except JobLookupError:
                pass
    finally:
        instance.shutdown(wait=False)
