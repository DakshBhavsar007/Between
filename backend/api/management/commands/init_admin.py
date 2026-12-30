import os
import logging
from django.core.management.base import BaseCommand
from django.contrib.auth.models import User

logger = logging.getLogger(__name__)

class Command(BaseCommand):
    help = 'Creates or updates the Django admin superuser automatically from environment variables.'

    def handle(self, *args, **options):
        username = os.getenv("ADMIN_USERNAME", "admin").strip('"\'')
        email = os.getenv("ADMIN_EMAIL", "admin@between.com").strip('"\'')
        explicit_password = (os.getenv("ADMIN_PASSWORD") or "").strip('"\'')

        try:
            user = User.objects.filter(username=username).first() or User.objects.filter(email=email).first()
            if not user:
                if not explicit_password:
                    self.stdout.write(self.style.WARNING("ADMIN_PASSWORD not set; skipping superuser creation."))
                    return
                User.objects.create_superuser(username=username, email=email, password=explicit_password)
                self.stdout.write(self.style.SUCCESS(f"Superuser '{username}' created successfully!"))
                logger.info("Superuser '%s' created.", username)
            else:
                self.stdout.write(self.style.SUCCESS(f"Superuser '{username}' already exists; password left unchanged."))
                logger.info("Superuser '%s' already exists; password left unchanged.", username)
        except Exception as e:
            self.stdout.write(self.style.ERROR("Error initializing superuser."))
            logger.error("Error initializing superuser (%s).", type(e).__name__)
