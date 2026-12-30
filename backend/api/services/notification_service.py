import logging
from django.db import transaction
from api.models import Notification, JobSeekerAccount
from api.services.email_service import send_new_job_notification_to_follower

logger = logging.getLogger(__name__)


def notify_followers_of_new_job(session):
    """
    Finds all active job seekers who follow the company that posted the job (session),
    creates a deduplicated neutral in-app notification for each unique follower, and
    sends a non-blocking email notification on first notification only.
    """
    try:
        company = session.company
        if not company:
            return

        company_name = company.name or "Between Partner"
        job_title = session.job_title
        session_id = str(session.id)
        cid_str = str(company.id)

        # 1. Find all active seekers following this company
        seekers_list = []
        try:
            seekers = JobSeekerAccount.objects.filter(
                resume_data__followed_companies__contains=cid_str,
                is_active=True
            )
            seekers_list = list(seekers)
        except Exception as e:
            logger.warning(
                "Fast query for followed companies failed, falling back to python filter: %s",
                type(e).__name__,
            )

        # Fallback python iteration if ORM query returned no results or failed
        if not seekers_list:
            all_seekers = JobSeekerAccount.objects.filter(is_active=True)
            for s in all_seekers:
                if s.resume_data and isinstance(s.resume_data, dict):
                    followed = s.resume_data.get("followed_companies", [])
                    if isinstance(followed, list) and cid_str in {str(x) for x in followed}:
                        seekers_list.append(s)

        # Deduplicate seekers by seeker.id before creating notifications or sending emails
        unique_seekers = []
        seen_seeker_ids = set()
        for s in seekers_list:
            sid = str(s.id)
            if sid in seen_seeker_ids:
                continue
            seen_seeker_ids.add(sid)
            unique_seekers.append(s)

        if not unique_seekers:
            logger.info("notify_followers_of_new_job: no active followers for session=%s", session_id)
            return

        logger.info(
            "notify_followers_of_new_job: processing %d follower(s) for session=%s",
            len(unique_seekers),
            session_id,
        )

        title = f"New job at {company_name}"[:255]
        message = f"{company_name} just posted a new role: {job_title}. Apply now!"
        link = f"/jobs/{session_id}"[:500]

        for seeker in unique_seekers:
            # 2. Row-locked deduplicated neutral in-app notification for Job Seeker
            # (prevents concurrent PG TOCTOU duplicate notifications and duplicate emails
            # without requiring a schema migration). Email fires ONLY after commit and
            # ONLY when the notification row was actually created (so a DB failure + retry
            # never sends duplicate emails).
            created_notification = False
            try:
                with transaction.atomic():
                    JobSeekerAccount.objects.select_for_update().get(id=seeker.id)
                    already_notified = Notification.objects.filter(
                        seeker_id=seeker.id,
                        type="new_match",
                        title=title,
                        message=message,
                        link=link,
                    ).exists()
                    if already_notified:
                        continue
                    Notification.objects.create(
                        seeker=seeker,
                        type="new_match",
                        title=title,
                        message=message,
                        link=link,
                    )
                    created_notification = True
            except Exception as ne:
                logger.error(
                    "Failed to create in-app notification for seeker=%s: %s",
                    seeker.id,
                    type(ne).__name__,
                )

            # 3. Non-blocking email notification AFTER commit (only when row was created)
            if created_notification and seeker.email:
                try:
                    send_new_job_notification_to_follower(
                        seeker_email=seeker.email,
                        seeker_name=seeker.full_name or "Job Seeker",
                        company_name=company_name,
                        job_title=job_title,
                        session_id=session_id,
                    )
                except Exception as ee:
                    logger.error(
                        "Failed to send email notification for seeker=%s: %s",
                        seeker.id,
                        type(ee).__name__,
                    )

    except Exception as e:
        logger.error("Error in notify_followers_of_new_job: %s", type(e).__name__)
