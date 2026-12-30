from django.apps import AppConfig
from django.db.models.signals import post_migrate

def ensure_default_superuser(sender=None, **kwargs):
    import os
    try:
        from django.contrib.auth import get_user_model
        User = get_user_model()
        admin_email = os.getenv("ADMIN_EMAIL", "admin@between.com").strip().lower()
        admin_password = os.getenv("ADMIN_PASSWORD", "Admin@007")
        username = os.getenv("ADMIN_USERNAME", "admin").strip()
        
        user = User.objects.filter(username=username).first() or User.objects.filter(email=admin_email).first()
        if not user:
            User.objects.create_superuser(username=username, email=admin_email, password=admin_password)
            print(f"[INIT] Superuser '{username}' created.")
        else:
            # Never overwrite an existing superuser's password during post_migrate.
            changed = []
            if not user.is_staff:
                user.is_staff = True
                changed.append("is_staff")
            if not user.is_superuser:
                user.is_superuser = True
                changed.append("is_superuser")
            if changed:
                user.save(update_fields=changed)
            print(f"[INIT] Superuser '{username}' already exists; password left unchanged.")
    except Exception as e:
        print(f"[INIT] Superuser sync skipped: {e}")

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
