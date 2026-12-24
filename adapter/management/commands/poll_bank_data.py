import csv
import logging
import time
from urllib.error import HTTPError, URLError

import psycopg
from django.core.management.base import BaseCommand, CommandError

from adapter.scheduling import sync_if_changed
from adapter.views import LOAN_TYPES, TENANTS, _warehouse_dsn


logger = logging.getLogger(__name__)


class Command(BaseCommand):
    help = "Poll bank ETags and sync changed tenant loan datasets."

    def add_arguments(self, parser):
        parser.add_argument(
            "--interval",
            type=int,
            default=60,
            help="Seconds between checks (default: 60).",
        )
        parser.add_argument(
            "--once",
            action="store_true",
            help="Check all tenant and loan-type pairs once, then exit.",
        )

    def handle(self, *args, **options):
        interval = options["interval"] # validate the interval
        if interval < 1:
            raise CommandError("--interval must be at least one second")
        if _warehouse_dsn() is None:
            raise CommandError("WAREHOUSE_DSN is not configured")

        versions = {}
        self.stdout.write(f"Polling bank data every {interval} seconds.")
        while True:
            self.poll_all(versions)
            if options["once"]:
                return
            try:
                time.sleep(interval)
            except KeyboardInterrupt:
                self.stdout.write("Stopped bank data polling.")
                return

    def poll_all(self, versions):
        for tenant_id in sorted(TENANTS):
            for loan_type in sorted(LOAN_TYPES):
                try:
                    result = sync_if_changed(versions, tenant_id, loan_type) # checks every tenant and loan type
                except (HTTPError, URLError, OSError, UnicodeDecodeError, ValueError, csv.Error,
                        psycopg.Error, RuntimeError) as exc:
                    logger.exception(
                        "Scheduled sync failed for %s/%s", tenant_id, loan_type
                    )
                    self.stderr.write(f"{tenant_id}/{loan_type}: sync failed: {exc}")
                    continue

                if not result["changed"]:
                    continue
                report = result["report"]
                if report.get("valid"):
                    self.stdout.write(f"{tenant_id}/{loan_type}: synchronized.")
                else:
                    self.stderr.write(
                        f"{tenant_id}/{loan_type}: rejected dataset: {report}"
                    )
