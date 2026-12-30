import json

from django.core.management.base import BaseCommand

from api.services.proctoring_retention import purge_expired_proctoring_location_data


class Command(BaseCommand):
    help = (
        "Idempotently purge expired proctoring location coordinates and anonymize "
        "expired consent metadata without deleting assessment scores or results."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Report how many records would be purged/anonymized without modifying data.",
        )

    def handle(self, *args, **options):
        summary = purge_expired_proctoring_location_data(
            dry_run=bool(options.get("dry_run")),
            actor_email="management_command",
        )
        self.stdout.write(json.dumps(summary, indent=2))
