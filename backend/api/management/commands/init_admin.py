import os
import logging
from django.core.management.base import BaseCommand, CommandError
from django.contrib.auth.models import User

logger = logging.getLogger(__name__)

class Command(BaseCommand):
    help = 'Creates the Django admin superuser from environment variables without overwriting existing accounts.'

    def handle(self, *args, **options):
        from api.apps import (
            normalize_admin_email,
            normalize_admin_password,
            normalize_admin_username,
        )

        username = normalize_admin_username(os.getenv("ADMIN_USERNAME"))
        email = normalize_admin_email(os.getenv("ADMIN_EMAIL"))
        password = normalize_admin_password(os.getenv("ADMIN_PASSWORD"))

        # Fail closed: never activate hardcoded credentials when bootstrap env vars are unset.
        if not email or not password:
            msg = "Bootstrap admin initialization skipped: ADMIN_EMAIL or ADMIN_PASSWORD is not configured."
            self.stdout.write(self.style.WARNING(msg))
            logger.warning(msg)
            return

        try:
            user = (
                User.objects.filter(username=username).first()
                or User.objects.filter(email__iexact=email).first()
            )
            if user is None:
                User.objects.create_superuser(username=username, email=email, password=password)
                self.stdout.write(self.style.SUCCESS(f"Superuser '{username}' created successfully!"))
                logger.info("Superuser '%s' created.", username)
            else:
                # Do not silently reset an existing administrator's password or overwrite permissions.
                msg = f"Superuser '{user.username}' already exists; leaving account and password unchanged."
                self.stdout.write(self.style.NOTICE(msg))
                logger.info("Superuser '%s' already exists; skipped password reset.", user.username)
        except Exception as e:
            logger.error("Error initializing superuser (%s).", type(e).__name__)
            raise CommandError("Error initializing superuser.") from None
