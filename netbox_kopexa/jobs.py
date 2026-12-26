from contextlib import contextmanager
from datetime import timedelta

from core.choices import JobStatusChoices
from core.exceptions import JobFailed
from core.models import Job
from django.core.cache import cache
from django.db import connection as database
from django.utils import timezone
from netbox.jobs import JobRunner, system_job

from . import client, runner

LOCK = 0x6B6F7065  # any number no other plugin uses
QUEUED = "netbox_kopexa:queued"
DELAY = 60
TIMEOUT = 6 * 60 * 60


@contextmanager
def only_one():
    """False if another worker is syncing."""
    with database.cursor() as cursor:
        cursor.execute("SELECT pg_try_advisory_lock(%s)", [LOCK])
        got = cursor.fetchone()[0]
    try:
        yield got
    finally:
        if got:
            with database.cursor() as cursor:
                cursor.execute("SELECT pg_advisory_unlock(%s)", [LOCK])


class SyncJob(JobRunner):
    class Meta:
        name = "Kopexa sync"

    def run(self, *args, **kwargs):
        cache.delete(QUEUED)  # from here on a change needs another job
        connection = runner.active()
        if not connection or not runner.due(connection):
            self.logger.info("Nothing to do.")
            return
        with only_one() as got:
            if not got:
                self.logger.info("Another sync is running. The rest follows within five minutes.")
                return
            try:
                runner.run(connection, self.logger)
            except Exception as error:
                code = client.problem(error)
                if code == "unexpected":
                    raise
                self.logger.error(f"{client.PROBLEMS[code]} ({type(error).__name__}: {error})")
                raise JobFailed from error


def queue(delay: int = 0) -> None:
    """Queues a sync unless one is waiting. The mark in the cache spares a bulk edit a
    query per object; if it is lost, one job more runs and finds nothing."""
    if not cache.add(QUEUED, 1, timeout=DELAY + 30):
        if delay:
            return
        if Job.objects.filter(name=SyncJob.name, status=JobStatusChoices.STATUS_PENDING).exists():
            return
    at = timezone.now() + timedelta(seconds=delay) if delay else None
    SyncJob.enqueue(schedule_at=at, job_timeout=TIMEOUT)


@system_job(interval=5)
class TickJob(JobRunner):
    """Picks up what a lost job left behind and starts the full sync when it is time."""

    class Meta:
        name = "Kopexa schedule"

    def run(self, *args, **kwargs):
        connection = runner.active()
        if connection and runner.due(connection):
            queue()
