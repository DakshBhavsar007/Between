from django.apps import AppConfig
from django.db.models.signals import post_migrate

def _strip_paired_quotes(value) -> str:
    s = (value or "").strip()
    if len(s) >= 2 and s[0] == s[-1] and s[0] in ('"', "'"):
        s = s[1:-1].strip()
    return s


def normalize_admin_email(value) -> str:
    return _strip_paired_quotes(value).lower()


def normalize_admin_password(value) -> str:
    return _strip_paired_quotes(value)


def normalize_admin_username(value, default: str = "admin") -> str:
    return _strip_paired_quotes(value) or default


def ensure_default_superuser(sender=None, **kwargs):
    import os
    try:
        admin_email = normalize_admin_email(os.getenv("ADMIN_EMAIL"))
        admin_password = normalize_admin_password(os.getenv("ADMIN_PASSWORD"))
        username = normalize_admin_username(os.getenv("ADMIN_USERNAME"))

        # Fail closed: never activate hardcoded credentials or touch existing accounts when unset.
        if not admin_email or not admin_password:
            print("[INIT] Superuser bootstrap skipped: ADMIN_EMAIL or ADMIN_PASSWORD is not configured.")
            return

        from django.contrib.auth import get_user_model
        User = get_user_model()

        user = (
            User.objects.filter(username=username).first()
            or User.objects.filter(email__iexact=admin_email).first()
        )
        if not user:
            User.objects.create_superuser(username=username, email=admin_email, password=admin_password)
            print(f"[INIT] Superuser '{username}' created successfully.")
        else:
            # Never silently reset an existing administrator's password or overwrite account fields.
            print(f"[INIT] Superuser '{user.username}' already exists; leaving account and password unchanged.")
    except Exception as e:
        print(f"[INIT] Superuser sync skipped: {type(e).__name__}")

class ApiConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'api'

    def ready(self):
        post_migrate.connect(ensure_default_superuser, sender=self)

        # Neon DB Keepalive (Prevents cold start delay in Viva/Demos)
        import sys
        import os
        is_runserver = 'runserver' in sys.argv
        is_gunicorn = any('gunicorn' in arg for arg in sys.argv)
        
        # Start thread only in active web server process
        if (is_runserver and os.environ.get('RUN_MAIN') == 'true') or is_gunicorn or not sys.argv:
            if not getattr(self, '_keepalive_started', False):
                self._keepalive_started = True
                
                import threading
                def _neon_keepalive_loop():
                    import time
                    from django.db import connection, close_old_connections
                    while True:
                        time.sleep(240)  # Ping every 4 mins (Neon auto-suspends after 5 mins)
                        try:
                            close_old_connections()
                            with connection.cursor() as cursor:
                                cursor.execute("SELECT 1;")
                        except Exception:
                            pass

                t = threading.Thread(target=_neon_keepalive_loop, daemon=True)
                t.start()
                print("[INIT] Neon DB keepalive thread active.")
