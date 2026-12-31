import uuid
from django.db import models
from django.utils import timezone

def default_company_notification_settings():
    return {
        "new_candidate_applied": True,
        "weekly_digest": False,
    }


class Company(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(max_length=255, db_index=True)
    email = models.CharField(max_length=255, unique=True)
    password_hash = models.CharField(max_length=500)
    tier = models.CharField(max_length=50, default="free")
    is_active = models.BooleanField(default=True, db_index=True)
    is_banned = models.BooleanField(default=False, db_index=True)
    email_verified = models.BooleanField(default=False)
    phone_verified = models.BooleanField(default=False)
    industry = models.CharField(max_length=255, null=True, blank=True)
    hq_location = models.CharField(max_length=255, null=True, blank=True)
    about = models.TextField(null=True, blank=True)
    rating = models.FloatField(default=0.0)
    company_size = models.CharField(max_length=50, null=True, blank=True)
    founded_year = models.IntegerField(null=True, blank=True)
    website_url = models.CharField(max_length=500, null=True, blank=True)
    logo_path = models.TextField(null=True, blank=True)
    notification_settings = models.JSONField(default=default_company_notification_settings)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = "companies"

class APIKey(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    company = models.ForeignKey(Company, on_delete=models.CASCADE, db_column="company_id")
    key_name = models.CharField(max_length=255, default="Default Key")
    secret_key = models.CharField(max_length=500, unique=True)
    public_key = models.CharField(max_length=500, unique=True)
    environment = models.CharField(max_length=20, default="production")
    is_active = models.BooleanField(default=True)
    last_used_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = "api_keys"

class Session(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    company = models.ForeignKey(Company, on_delete=models.CASCADE, db_column="company_id")
    name = models.CharField(max_length=255)
    job_title = models.CharField(max_length=255)
    job_description = models.TextField()
    rounds = models.JSONField(default=list)
    current_round_index = models.IntegerField(default=0)
    status = models.CharField(max_length=50, default="active", db_index=True)
    criteria = models.JSONField(default=dict)
    inferred_skills = models.JSONField(default=list)
    gmail_tokens = models.JSONField(null=True, blank=True)
    gdrive_tokens = models.JSONField(null=True, blank=True)
    gdrive_folder_id = models.CharField(max_length=255, null=True, blank=True)
    gmail_address = models.CharField(max_length=255, null=True, blank=True)
    min_salary = models.FloatField(null=True, blank=True)
    max_salary = models.FloatField(null=True, blank=True)
    salary_currency = models.CharField(max_length=10, default="INR", null=True, blank=True)
    is_internal_recruitment = models.BooleanField(default=False, db_index=True)
    work_location = models.CharField(max_length=255, null=True, blank=True)
    stipend_display = models.CharField(max_length=100, null=True, blank=True)
    default_retention_days = models.IntegerField(default=30)
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "sessions"


class CandidateStage(models.TextChoices):
    APPLIED = 'applied', 'Applied / Added'
    APTITUDE = 'aptitude', 'Aptitude Assessment'
    CODING = 'coding', 'Technical / Coding Assessment'
    AI_INTERVIEW = 'ai_interview', 'AI Interview'
    HUMAN_INTERVIEW = 'human_interview', 'Human Interview'
    FINAL_SELECTION = 'final_selection', 'Final Selection'
    OFFER = 'offer', 'Offer Extended'
    HIRED = 'hired', 'Hired'
    REJECTED = 'rejected', 'Rejected'
    WITHDRAWN = 'withdrawn', 'Withdrawn'
    ON_HOLD = 'on_hold', 'On Hold'


class Candidate(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    session = models.ForeignKey(Session, on_delete=models.CASCADE, db_column="session_id")
    name = models.CharField(max_length=255, null=True, blank=True)
    email = models.CharField(max_length=255, null=True, blank=True, db_index=True)
    normalized_email = models.CharField(max_length=255, null=True, blank=True, db_index=True)
    phone = models.CharField(max_length=50, null=True, blank=True)
    normalized_phone = models.CharField(max_length=32, null=True, blank=True, db_index=True)
    seeker = models.ForeignKey(
        "JobSeekerAccount",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="candidate_profiles",
        db_column="seeker_id",
    )
    location = models.CharField(max_length=255, null=True, blank=True)
    resume_photo_path = models.CharField(max_length=500, null=True, blank=True)
    resume_file_path = models.CharField(max_length=500, null=True, blank=True)
    raw_resume_data = models.JSONField(default=dict)
    normalized_skills = models.JSONField(default=list)
    match_score = models.FloatField(null=True, blank=True, db_index=True)
    match_details = models.JSONField(default=dict)
    recommendation = models.CharField(max_length=100, null=True, blank=True)
    total_experience_years = models.FloatField(default=0.0)
    current_round_index = models.IntegerField(default=0, db_index=True)
    status = models.CharField(max_length=50, default="new", db_index=True)
    pipeline_stage = models.CharField(
        max_length=30,
        choices=CandidateStage.choices,
        default=CandidateStage.APPLIED,
        db_index=True,
    )
    assigned_recruiter = models.ForeignKey(
        "AdminUser",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="assigned_candidates",
        db_column="assigned_recruiter_id",
    )
    assigned_recruiter_email = models.CharField(max_length=255, blank=True, default="", db_index=True)
    applied_at = models.DateTimeField(null=True, blank=True, db_index=True)
    version = models.IntegerField(default=1)
    accommodations = models.JSONField(default=dict)
    source = models.CharField(max_length=50, default="upload")
    data_deletion_requested_at = models.DateTimeField(null=True, blank=True)
    anonymized_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(auto_now=True)
    deleted_at = models.DateTimeField(null=True, blank=True, db_index=True)

    class Meta:
        db_table = "candidates"
        indexes = [
            models.Index(fields=["session", "pipeline_stage", "deleted_at"], name="idx_cand_sess_stage_del"),
            models.Index(fields=["session", "normalized_email", "deleted_at"], name="idx_cand_sess_email_del"),
            models.Index(fields=["session", "normalized_phone", "deleted_at"], name="idx_cand_sess_phone_del"),
            models.Index(fields=["pipeline_stage", "created_at"], name="idx_cand_stage_created"),
        ]

class SkillTaxonomy(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    skill_name = models.CharField(max_length=255)
    canonical_name = models.CharField(max_length=255)
    category = models.CharField(max_length=255, null=True, blank=True)
    parent_category = models.CharField(max_length=255, null=True, blank=True)
    synonyms = models.JSONField(default=list)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = "skill_taxonomy"

class ChatHistory(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    session = models.ForeignKey(Session, on_delete=models.CASCADE, db_column="session_id")
    role = models.CharField(max_length=20)
    content = models.TextField()
    referenced_candidate_ids = models.JSONField(default=list)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = "chat_history"

class IngestJob(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    session = models.ForeignKey(Session, on_delete=models.CASCADE, db_column="session_id")
    type = models.CharField(max_length=50)
    status = models.CharField(max_length=50, default="pending")
    total_files = models.IntegerField(default=0)
    processed_files = models.IntegerField(default=0)
    failed_files = models.IntegerField(default=0)
    error_log = models.JSONField(default=list)
    created_at = models.DateTimeField(default=timezone.now)
    completed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "ingest_jobs"

class DeveloperAccount(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    company_name = models.CharField(max_length=255)
    email = models.CharField(max_length=255, unique=True)
    password_hash = models.CharField(max_length=500)
    tier = models.CharField(max_length=50, default="free")
    is_verified = models.BooleanField(default=False)
    is_banned = models.BooleanField(default=False)
    phone = models.CharField(max_length=50, null=True, blank=True)
    phone_verified = models.BooleanField(default=False)
    verification_token = models.CharField(max_length=500, null=True, blank=True)
    billing_customer_id = models.CharField(max_length=255, null=True, blank=True)
    website_url = models.CharField(max_length=500, null=True, blank=True)
    allowed_domains = models.JSONField(default=list)
    full_name = models.CharField(max_length=255, null=True, blank=True)
    avatar_path = models.TextField(null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = "developer_accounts"

class DeveloperAPIKey(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    developer = models.ForeignKey(DeveloperAccount, on_delete=models.CASCADE, db_column="developer_id")
    key_name = models.CharField(max_length=255)
    secret_key = models.CharField(max_length=500, unique=True)
    public_key = models.CharField(max_length=500, unique=True)
    environment = models.CharField(max_length=20, default="test")
    is_active = models.BooleanField(default=True)
    last_used_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = "developer_api_keys"

class APIUsageLog(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    developer = models.ForeignKey(DeveloperAccount, on_delete=models.SET_NULL, null=True, blank=True, db_column="developer_id")
    api_key = models.ForeignKey(DeveloperAPIKey, on_delete=models.SET_NULL, null=True, blank=True, db_column="api_key_id")
    endpoint = models.CharField(max_length=255, null=True, blank=True)
    action_type = models.CharField(max_length=50, null=True, blank=True)
    status_code = models.IntegerField(null=True, blank=True)
    latency_ms = models.IntegerField(null=True, blank=True)
    timestamp = models.DateTimeField(default=timezone.now)
    metadata = models.JSONField(db_column="metadata", null=True, blank=True)

    class Meta:
        db_table = "api_usage_logs"

class MonthlyUsageSummary(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    developer = models.ForeignKey(DeveloperAccount, on_delete=models.CASCADE, db_column="developer_id")
    year_month = models.CharField(max_length=7)
    parse_count = models.IntegerField(default=0)
    match_count = models.IntegerField(default=0)
    chat_count = models.IntegerField(default=0)
    export_count = models.IntegerField(default=0)
    scan_count = models.IntegerField(default=0)
    total_api_calls = models.IntegerField(default=0)

    class Meta:
        db_table = "monthly_usage_summary"
        unique_together = (("developer", "year_month"),)

class Webhook(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    developer = models.ForeignKey(DeveloperAccount, on_delete=models.CASCADE, db_column="developer_id")
    url = models.CharField(max_length=500)
    events = models.JSONField(default=list)
    secret = models.CharField(max_length=255)
    is_active = models.BooleanField(default=True)
    last_triggered_at = models.DateTimeField(null=True, blank=True)
    failure_count = models.IntegerField(default=0)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = "webhooks"

class WebhookDeliveryLog(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    webhook = models.ForeignKey(Webhook, on_delete=models.CASCADE, db_column="webhook_id")
    event_type = models.CharField(max_length=255, null=True, blank=True)
    payload = models.JSONField(null=True, blank=True)
    status_code = models.IntegerField(null=True, blank=True)
    response_body = models.TextField(null=True, blank=True)
    error = models.TextField(null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = "webhook_delivery_logs"

class BillingSubscription(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    developer = models.ForeignKey(DeveloperAccount, on_delete=models.CASCADE, db_column="developer_id")
    plan = models.CharField(max_length=50, default="free")
    payment_id = models.CharField(max_length=255, null=True, blank=True)
    status = models.CharField(max_length=50, default="active")
    current_period_start = models.DateTimeField(null=True, blank=True)
    current_period_end = models.DateTimeField(null=True, blank=True)
    plan_snapshot = models.JSONField(null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = "billing_subscriptions"

class EmbedToken(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    developer = models.ForeignKey(DeveloperAccount, on_delete=models.CASCADE, db_column="developer_id")
    token = models.CharField(max_length=500, unique=True)
    allowed_domain = models.CharField(max_length=255)
    permissions = models.JSONField(default=list)
    is_active = models.BooleanField(default=True)
    expires_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = "embed_tokens"



# ─── Job Seeker Portal Models ──────────────────────────────────────────────────

class JobSeekerAccount(models.Model):
    id                = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    full_name         = models.CharField(max_length=255)
    email             = models.CharField(max_length=255, unique=True)
    password_hash     = models.CharField(max_length=500)
    phone             = models.CharField(max_length=50, null=True, blank=True)
    location          = models.CharField(max_length=255, null=True, blank=True)
    headline          = models.CharField(max_length=255, null=True, blank=True)  # e.g. "Frontend Developer"
    avatar_path       = models.TextField(null=True, blank=True)
    resume_file_path  = models.CharField(max_length=500, null=True, blank=True)
    resume_data       = models.JSONField(default=dict)    # parsed resume JSON
    enhanced_resume   = models.JSONField(default=dict)    # AI-enhanced version
    skills            = models.JSONField(default=list)    # normalized skills list
    open_to           = models.JSONField(default=dict)    # preferences (workTypes, roles, locations)
    tier              = models.CharField(max_length=50, default="free")  # free | premium
    is_active         = models.BooleanField(default=True)
    is_banned         = models.BooleanField(default=False, db_index=True)
    email_verified    = models.BooleanField(default=False)
    phone_verified    = models.BooleanField(default=False)
    created_at        = models.DateTimeField(default=timezone.now)
    updated_at        = models.DateTimeField(auto_now=True)
    active_resume_draft = models.ForeignKey("ResumeDraft", on_delete=models.SET_NULL, null=True, blank=True, db_column="active_resume_draft_id", related_name="active_seeker_account")
    last_ats_score      = models.FloatField(null=True, blank=True)

    class Meta:
        db_table = "job_seeker_accounts"

    def __str__(self):
        return f"{self.full_name} <{self.email}>"


class JobApplication(models.Model):
    STATUS_CHOICES = [
        ("applied",     "Applied"),
        ("shortlisted", "Shortlisted"),
        ("rejected",    "Rejected"),
        ("hired",       "Hired"),
    ]

    id          = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    seeker      = models.ForeignKey(JobSeekerAccount, on_delete=models.CASCADE, db_column="seeker_id", related_name="applications")
    session     = models.ForeignKey(Session, on_delete=models.CASCADE, db_column="session_id", related_name="seeker_applications")
    candidate   = models.ForeignKey(Candidate, on_delete=models.SET_NULL, null=True, blank=True, db_column="candidate_id", related_name="seeker_application")
    cover_note  = models.TextField(null=True, blank=True)
    status      = models.CharField(max_length=50, choices=STATUS_CHOICES, default="applied", db_index=True)
    accepted_terms = models.BooleanField(default=False)
    offer_letter_path = models.CharField(max_length=500, null=True, blank=True)
    applied_at  = models.DateTimeField(default=timezone.now)
    updated_at  = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "job_applications"
        unique_together = (("seeker", "session"),)  # one application per job per seeker

    def __str__(self):
        return f"{self.seeker.full_name} → {self.session.job_title} [{self.status}]"


class Notification(models.Model):
    TYPE_CHOICES = [
        ("application_received", "Application Received"),
        ("status_updated",       "Status Updated"),
        ("new_match",            "New Job Match"),
        ("general",              "General"),
    ]

    id         = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    seeker     = models.ForeignKey(JobSeekerAccount, on_delete=models.CASCADE, null=True, blank=True, db_column="seeker_id", related_name="notifications")
    company    = models.ForeignKey(Company, on_delete=models.CASCADE, null=True, blank=True, db_column="company_id", related_name="notifications")
    type       = models.CharField(max_length=50, choices=TYPE_CHOICES, default="general")
    title      = models.CharField(max_length=255)
    message    = models.TextField()
    is_read    = models.BooleanField(default=False)
    link       = models.CharField(max_length=500, null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = "notifications"
        ordering = ["-created_at"]

    def __str__(self):
        target = self.seeker or self.company
        return f"[{self.type}] → {target}: {self.title}"


class ResumeDraft(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    seeker = models.ForeignKey(JobSeekerAccount, on_delete=models.CASCADE, db_column="seeker_id", related_name="resume_drafts")
    title = models.CharField(max_length=255)
    template_id = models.CharField(max_length=50, default="modern")
    content = models.JSONField(default=dict)
    ats_score = models.FloatField(null=True, blank=True)
    ats_report = models.JSONField(null=True, blank=True)
    exported_pdf_path = models.CharField(max_length=500, null=True, blank=True)
    is_active = models.BooleanField(default=False)
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "resume_drafts"

    def __str__(self):
        return f"Draft '{self.title}' for {self.seeker.full_name}"


class ResumeVersion(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    draft = models.ForeignKey(ResumeDraft, on_delete=models.CASCADE, db_column="draft_id", related_name="versions")
    title = models.CharField(max_length=255)
    content = models.JSONField(default=dict)
    ats_score = models.FloatField(null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = "resume_versions"

    def __str__(self):
        return f"Version '{self.title}' of Draft '{self.draft.title}'"


class SavedJob(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    seeker = models.ForeignKey(JobSeekerAccount, on_delete=models.CASCADE, db_column="seeker_id", related_name="saved_jobs")
    session = models.ForeignKey(Session, on_delete=models.CASCADE, db_column="session_id", related_name="saved_by")
    saved_at = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = "saved_jobs"
        unique_together = (("seeker", "session"),)

    def __str__(self):
        return f"{self.seeker.full_name} bookmarked {self.session.job_title}"


class CompanyBillingSubscription(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    company = models.ForeignKey(Company, on_delete=models.CASCADE, db_column="company_id")
    plan = models.CharField(max_length=50, default="free")
    payment_id = models.CharField(max_length=255, null=True, blank=True)
    status = models.CharField(max_length=50, default="active")
    current_period_start = models.DateTimeField(null=True, blank=True)
    current_period_end = models.DateTimeField(null=True, blank=True)
    plan_snapshot = models.JSONField(null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = "company_billing_subscriptions"

    def __str__(self):
        return f"{self.company.name} - {self.plan} ({self.status})"


class SeekerBillingSubscription(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    seeker = models.ForeignKey(JobSeekerAccount, on_delete=models.CASCADE, db_column="seeker_id")
    plan = models.CharField(max_length=50, default="free")
    payment_id = models.CharField(max_length=255, null=True, blank=True)
    status = models.CharField(max_length=50, default="active")
    current_period_start = models.DateTimeField(null=True, blank=True)
    current_period_end = models.DateTimeField(null=True, blank=True)
    plan_snapshot = models.JSONField(null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = "seeker_billing_subscriptions"

    def __str__(self):
        return f"{self.seeker.full_name} - {self.plan} ({self.status})"


class LocationMode(models.TextChoices):
    OFF = "off", "Disabled"
    COARSE_IP = "coarse_ip", "Coarse IP Region Only"
    OPTIONAL_GPS = "optional_gps", "Optional GPS Verification"
    REQUIRED_GPS = "required_gps", "Required GPS Verification"


VALID_LOCATION_MODES = tuple(choice[0] for choice in LocationMode.choices)


def default_proctoring_policy():
    """Default remote round proctoring policy (location_mode defaults to 'required_gps')."""
    return {
        "require_camera": True,
        "require_microphone": True,
        "location_mode": LocationMode.REQUIRED_GPS.value,
        "location_purpose": (
            "Minimum location coordinates are verified once before the assessment "
            "for recruitment eligibility and integrity review by authorized admins."
        ),
        "location_alternative": "Contact support@between.indevs.in for accessibility or device accommodations.",
        "require_fullscreen": False,
        "recording_enabled": True,
        "max_video_bps": 160000,
        "max_audio_bps": 32000,
        "chunk_seconds": 30,
        "retention_days": 30,
    }


def validate_proctoring_policy(policy: dict) -> dict:
    """Validate and normalize a round proctoring_policy dict against supported location modes."""
    from django.core.exceptions import ValidationError

    base = default_proctoring_policy()
    if policy is None:
        return base
    if not isinstance(policy, dict):
        raise ValidationError({"proctoring_policy": "Must be a JSON object."})

    merged = dict(base)
    merged.update(policy)
    mode = str(merged.get("location_mode", LocationMode.REQUIRED_GPS.value)).strip().lower()
    if mode not in VALID_LOCATION_MODES:
        raise ValidationError({
            "proctoring_policy": (
                f"Invalid location_mode '{mode}'. Supported modes: {', '.join(VALID_LOCATION_MODES)}."
            )
        })
    merged["location_mode"] = mode
    return merged


class RoundType(models.TextChoices):
    MCQ = 'mcq', 'Aptitude/MCQ Round'
    CODING = 'coding', 'Coding Round'
    INTERVIEW = 'interview', 'AI Interview Round'
    HUMAN_INTERVIEW = 'human_interview', 'Human Interview Round'


class SessionRound(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    session = models.ForeignKey(
        Session, on_delete=models.CASCADE, related_name='session_rounds', db_column="session_id"
    )
    round_type = models.CharField(max_length=20, choices=RoundType.choices)
    round_number = models.IntegerField()
    name = models.CharField(max_length=100)
    time_limit_minutes = models.IntegerField(default=30)
    scheduled_at = models.DateTimeField(null=True, blank=True)
    result_announce_at = models.DateTimeField(null=True, blank=True)
    deadline_at = models.DateTimeField(null=True, blank=True)
    result_released = models.BooleanField(default=False)
    late_grace_seconds = models.IntegerField(default=60)

    mcq_question_count = models.IntegerField(default=30)
    mcq_shuffle_seed = models.IntegerField(null=True, blank=True)
    passing_score = models.IntegerField(default=50)

    interview_questions = models.JSONField(default=list)
    coding_problems = models.JSONField(default=list)
    human_interview_url = models.URLField(max_length=500, null=True, blank=True)
    human_interview_notes = models.TextField(blank=True, default="")
    instructions = models.TextField(blank=True, default="")
    proctoring_policy = models.JSONField(default=default_proctoring_policy)

    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(default=timezone.now)

    def clean(self):
        super().clean()
        self.proctoring_policy = validate_proctoring_policy(self.proctoring_policy)

    class Meta:
        db_table = "session_rounds"
        ordering = ['round_number']
        unique_together = [('session', 'round_number')]


class MCQQuestion(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    category = models.CharField(max_length=50)
    question_text = models.TextField()
    options = models.JSONField()
    correct_option = models.CharField(max_length=1)
    difficulty = models.CharField(max_length=10, default='medium')
    tags = models.JSONField(default=list)

    class Meta:
        db_table = "mcq_questions"


class CodingProblem(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    slug = models.CharField(max_length=100, unique=True)
    title = models.CharField(max_length=200)
    difficulty = models.CharField(max_length=10)
    description = models.TextField()
    examples = models.JSONField(default=list)
    constraints = models.JSONField(default=list)
    starter_code = models.JSONField(default=dict)
    test_cases = models.JSONField(default=list)
    tags = models.JSONField(default=list)

    class Meta:
        db_table = "coding_problems"


class ApplicantRoundAttempt(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    candidate = models.ForeignKey(
        Candidate, on_delete=models.CASCADE, related_name='round_attempts', db_column="candidate_id"
    )
    round = models.ForeignKey(
        SessionRound, on_delete=models.CASCADE, related_name='attempts', db_column="round_id"
    )

    access_token = models.CharField(max_length=128, unique=True)
    token_hash = models.CharField(max_length=64, unique=True, null=True, blank=True)
    token_prefix = models.CharField(max_length=12, blank=True, default="")
    token_expires_at = models.DateTimeField()
    token_revoked_at = models.DateTimeField(null=True, blank=True)
    token_revoked_reason = models.CharField(max_length=255, blank=True, default="")
    started_at = models.DateTimeField(null=True, blank=True)
    deadline_at = models.DateTimeField(null=True, blank=True)
    submitted_at = models.DateTimeField(null=True, blank=True)
    locked_at = models.DateTimeField(null=True, blank=True)
    attempt_number = models.IntegerField(default=1)
    total_time_seconds = models.IntegerField(null=True, blank=True)
    submission_idempotency_key = models.CharField(max_length=128, null=True, blank=True)
    autosaved_payload = models.JSONField(default=dict)
    last_autosaved_at = models.DateTimeField(null=True, blank=True)
    status = models.CharField(max_length=20, default='pending')

    mcq_questions_served = models.JSONField(default=list)
    mcq_answers = models.JSONField(default=dict)
    mcq_score = models.FloatField(null=True, blank=True)

    coding_submissions = models.JSONField(default=list)
    coding_score = models.FloatField(null=True, blank=True)

    interview_transcript = models.JSONField(default=list)
    interview_score = models.FloatField(null=True, blank=True)
    interview_summary = models.TextField(blank=True)
    interview_recommendation = models.CharField(max_length=50, blank=True)
    interview_hiring_likelihood = models.CharField(max_length=10, blank=True)

    human_interview_score = models.FloatField(null=True, blank=True)
    human_interview_notes = models.TextField(blank=True, default="")
    human_interview_scheduled_at = models.DateTimeField(null=True, blank=True)
    human_interview_meeting_url = models.URLField(max_length=500, null=True, blank=True)

    proctoring_flags = models.JSONField(default=list)
    proctoring_score = models.FloatField(null=True, blank=True)

    overall_score = models.FloatField(null=True, blank=True)

    class Meta:
        db_table = "applicant_round_attempts"
        unique_together = [('candidate', 'round')]


class SeekerMockAttempt(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    seeker = models.ForeignKey(JobSeekerAccount, on_delete=models.CASCADE, related_name="mock_attempts")
    attempt_type = models.CharField(max_length=50, db_index=True) # "aptitude" | "coding" | "interview"
    status = models.CharField(max_length=20, default="pending", db_index=True) # "pending" | "in_progress" | "submitted"
    score = models.FloatField(null=True, blank=True)
    questions = models.JSONField(default=list)
    answers = models.JSONField(default=dict)
    feedback = models.JSONField(default=dict)
    created_at = models.DateTimeField(auto_now_add=True)
    submitted_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "seeker_mock_attempts"


class SubscriptionPlan(models.Model):
    id = models.CharField(primary_key=True, max_length=50) # e.g. "free", "business", "enterprise", "pro_monthly", "pro_yearly"
    name = models.CharField(max_length=255)
    price = models.DecimalField(max_digits=10, decimal_places=2, default=0.0)
    period = models.CharField(max_length=20, default="month") # "month", "year", "forever"
    currency = models.CharField(max_length=10, default="INR")
    limits = models.JSONField(default=dict)
    features = models.JSONField(default=list)
    target_portal = models.CharField(max_length=50, default="recruiter") # "recruiter", "seeker", "developer"
    quota_description = models.TextField(blank=True)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = "subscription_plans"


class MarketRegionConfig(models.Model):
    name = models.CharField(primary_key=True, max_length=100) # e.g. "Bengaluru"
    fallback_value = models.IntegerField(default=100)
    color_hex = models.CharField(max_length=7, default="#2563EB")
    is_active = models.BooleanField(default=True)

    class Meta:
        db_table = "market_trend_regions"


class SalaryTimelineConfig(models.Model):
    year = models.CharField(max_length=20, primary_key=True) # e.g. "2023"
    salary_k = models.IntegerField()
    is_projection = models.BooleanField(default=False)

    class Meta:
        db_table = "historical_salary_timeline"


class GrowthSkillFallback(models.Model):
    name = models.CharField(max_length=100, primary_key=True) # e.g. "Prompt Engineering"
    growth_percentage = models.IntegerField(default=10)
    median_salary = models.IntegerField(default=120000)
    description = models.TextField()
    is_active = models.BooleanField(default=True)

    class Meta:
        db_table = "high_growth_skill_fallbacks"


class LocationLookup(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    country = models.CharField(max_length=100, db_index=True)
    state = models.CharField(max_length=100, db_index=True)
    cities = models.JSONField(default=list)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = "location_lookups"


class SupportTicket(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(max_length=255)
    email = models.CharField(max_length=255)
    subject = models.CharField(max_length=255)
    message = models.TextField()
    status = models.CharField(max_length=50, default="open")  # "open", "resolved"
    messages = models.JSONField(default=list)
    resolved_at = models.DateTimeField(null=True, blank=True)
    resolved_by = models.CharField(max_length=255, null=True, blank=True)
    user_email = models.CharField(max_length=255, null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = "support_tickets"



class Review(models.Model):
    """
    Dynamic review / testimonial by a verified user (Job Seeker, Developer, or Recruiter).
    - Company Reviews: company != NULL (Verified Job Seekers ONLY).
    - Platform Reviews: company == NULL (Verified Job Seekers, Developers, or Recruiters).
    """
    USER_TYPE_CHOICES = [
        ("job_seeker", "Job Seeker"),
        ("developer",  "Developer"),
        ("recruiter",  "Recruiter"),
    ]

    id          = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    seeker      = models.ForeignKey(JobSeekerAccount, on_delete=models.CASCADE, null=True, blank=True, related_name="reviews")
    developer   = models.ForeignKey("DeveloperAccount", on_delete=models.CASCADE, null=True, blank=True, related_name="reviews")
    recruiter   = models.ForeignKey(Company, on_delete=models.CASCADE, null=True, blank=True, related_name="recruiter_reviews")
    company     = models.ForeignKey(Company, on_delete=models.CASCADE, null=True, blank=True, related_name="target_company_reviews")
    user_type   = models.CharField(max_length=20, choices=USER_TYPE_CHOICES, default="job_seeker")
    rating      = models.IntegerField(default=5)   # 1-5 stars
    text        = models.TextField()
    is_featured = models.BooleanField(default=False)
    official_reply    = models.TextField(null=True, blank=True)
    official_reply_at = models.DateTimeField(null=True, blank=True)
    created_at  = models.DateTimeField(default=timezone.now)
    updated_at  = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "reviews"
        ordering = ["-created_at"]

    def __str__(self):
        try:
            seeker_name = getattr(self.seeker, "full_name", None) if self.seeker else None
            dev_name = (getattr(self.developer, "full_name", None) or getattr(self.developer, "company_name", None) or getattr(self.developer, "email", None)) if self.developer else None
            rec_name = getattr(self.recruiter, "name", None) if self.recruiter else None
            author = seeker_name or dev_name or rec_name or "Anonymous"
            target = getattr(self.company, "name", None) if self.company else "Between Platform"
            return f"{author} ({self.user_type}) → {target} ({self.rating} stars)"
        except Exception:
            return f"Review {self.id} ({self.rating} stars)"


class AdminBanLog(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    admin_email = models.CharField(max_length=255)
    target_type = models.CharField(max_length=50)  # "seeker", "recruiter", "developer"
    target_id = models.UUIDField()
    action = models.CharField(max_length=50)  # "ban", "unban"
    timestamp = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = "admin_ban_logs"


from django.db.models.signals import post_save, post_delete

def clear_config_cache(sender, **kwargs):
    from django.core.cache import cache
    cache.delete_many([
        'dynamic_data_locations',
        'dynamic_data_seeker_plans',
        'dynamic_data_developer_plans',
        'recruiter_billing_plans',
        'seeker_billing_plans',
        'public_market_trends_data'
    ])

for model_cls in [SubscriptionPlan, MarketRegionConfig, SalaryTimelineConfig, GrowthSkillFallback, LocationLookup]:
    post_save.connect(clear_config_cache, sender=model_cls)
    post_delete.connect(clear_config_cache, sender=model_cls)


# ─── Gemini API Key Rotation & Agent Model Config ────────────────────────────

class GeminiProject(models.Model):
    """Tracks a Google Cloud Project and its daily Gemini API quota."""
    name         = models.CharField(max_length=100, unique=True)
    daily_limit  = models.IntegerField(default=20, help_text="Max requests per day (free tier = 20 RPD)")
    daily_usage  = models.IntegerField(default=0, help_text="Requests used today")
    rpm_limit    = models.IntegerField(default=5, help_text="Max requests per minute")
    last_reset   = models.DateField(auto_now_add=True, help_text="Date when daily_usage was last reset (Pacific Time)")
    is_active    = models.BooleanField(default=True)
    created_at   = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'gemini_projects'
        ordering = ['daily_usage']

    def __str__(self):
        return f"{self.name} ({self.daily_usage}/{self.daily_limit})"


class GeminiApiKey(models.Model):
    """A single Gemini API key linked to a Google Cloud Project."""
    project      = models.ForeignKey(GeminiProject, on_delete=models.CASCADE, related_name='keys')
    key          = models.CharField(max_length=255, unique=True)
    label        = models.CharField(max_length=50, blank=True, help_text="Friendly name (e.g. Key-1)")
    is_active    = models.BooleanField(default=True)
    created_at   = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'gemini_api_keys'

    def __str__(self):
        masked = self.key[:8] + "..." + self.key[-4:] if len(self.key) > 12 else "***"
        return f"{self.label or masked} ({self.project.name})"


class AgentModelConfig(models.Model):
    """Per-agent configuration for primary and fallback LLM provider."""
    PROVIDER_CHOICES = [
        ('gemini', 'Gemini 2.5 Flash'),
        ('groq', 'Groq Llama 3.3 70B'),
    ]
    agent_name        = models.CharField(max_length=100, unique=True, help_text="Internal agent identifier")
    display_name      = models.CharField(max_length=100, blank=True, help_text="Human-readable name")
    primary_provider  = models.CharField(max_length=20, choices=PROVIDER_CHOICES, default='groq')
    fallback_provider = models.CharField(max_length=20, choices=PROVIDER_CHOICES, default='gemini')
    is_active         = models.BooleanField(default=True)

    class Meta:
        db_table = 'agent_model_config'
        ordering = ['agent_name']

    def __str__(self):
        return f"{self.display_name or self.agent_name} → {self.primary_provider} (fallback: {self.fallback_provider})"


# ─── Groq API Keys & Admin Audit Logging ────────────────────────────────────

class GroqApiKey(models.Model):
    """Encrypted Groq API Keys for model rotation."""
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    encrypted_key = models.TextField(help_text="Fernet-encrypted API key")
    label = models.CharField(max_length=100, blank=True)
    is_active = models.BooleanField(default=True)
    usage_count = models.IntegerField(default=0, help_text="Atomic usage counter")
    last_used_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "groq_api_keys"
        ordering = ["usage_count"]

    def __str__(self):
        return f"{self.label or 'Groq Key'} (used {self.usage_count} times)"


class AdminAuditLog(models.Model):
    """Server-side audit log for admin actions."""
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    admin_email = models.CharField(max_length=255)
    admin_role = models.CharField(max_length=50, default="super_admin")
    action = models.CharField(max_length=100)  # e.g. "ban_user", "update_api_key", "toggle_agent"
    target_type = models.CharField(max_length=50, blank=True)  # "seeker", "groq_key", "agent_config"
    target_id = models.CharField(max_length=255, blank=True)
    details = models.JSONField(default=dict)
    ip_address = models.CharField(max_length=45, blank=True)
    timestamp = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = "admin_audit_log"
        ordering = ["-timestamp"]


# ─── Recruitment Pipeline, Mail Studio & Proctoring Metadata Models ───────────

class AdminRole(models.TextChoices):
    SUPER_ADMIN = "super_admin", "Super Admin"
    HIRING_MANAGER = "hiring_manager", "Hiring Manager"
    REVIEWER = "reviewer", "Assessment Reviewer"
    SUPPORT_ADMIN = "support_admin", "Support Admin"


class AdminUser(models.Model):
    """DB-backed RBAC admin accounts (env-var super_admin stays supported for bootstrap)."""
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    email = models.CharField(max_length=255, unique=True)
    full_name = models.CharField(max_length=255, blank=True, default="")
    password_hash = models.CharField(max_length=500)
    role = models.CharField(max_length=30, choices=AdminRole.choices, default=AdminRole.REVIEWER)
    is_active = models.BooleanField(default=True, db_index=True)
    last_login_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "admin_users"
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.email} ({self.role})"


class ImmutableStageEventQuerySet(models.QuerySet):
    """Prevents bulk ORM modification or deletion of immutable CandidateStageEvent history."""

    def update(self, **kwargs):
        from django.core.exceptions import ValidationError
        raise ValidationError("CandidateStageEvent records are immutable and cannot be bulk-updated.")

    def delete(self):
        from django.core.exceptions import ValidationError
        raise ValidationError("CandidateStageEvent records are immutable and cannot be bulk-deleted.")


class ImmutableStageEventManager(models.Manager.from_queryset(ImmutableStageEventQuerySet)):
    def bulk_update(self, objs, fields, batch_size=None):
        from django.core.exceptions import ValidationError
        raise ValidationError("CandidateStageEvent records are immutable and cannot be bulk-updated.")

    def reparent_for_merge(self, source_candidate, target_candidate):
        """
        Narrowly scoped internal helper used ONLY by authorized same-session candidate merge.
        Updates candidate_id FK while preserving all historical stage/reason/actor/timestamp fields.
        """
        return models.QuerySet.update(
            super().get_queryset().filter(candidate=source_candidate),
            candidate=target_candidate,
        )


class CandidateStageEvent(models.Model):
    """Immutable audit log of candidate pipeline stage transitions."""
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    candidate = models.ForeignKey(
        Candidate, on_delete=models.CASCADE, related_name="stage_events", db_column="candidate_id"
    )
    from_stage = models.CharField(max_length=30, blank=True, default="")
    to_stage = models.CharField(max_length=30, choices=CandidateStage.choices)
    changed_by = models.CharField(max_length=255, blank=True, default="system")
    actor_type = models.CharField(max_length=30, default="admin")  # admin | system | recruiter | candidate
    reason = models.TextField(blank=True, default="")
    notes = models.TextField(blank=True, default="")
    idempotency_key = models.CharField(max_length=128, null=True, blank=True, unique=True)
    metadata = models.JSONField(default=dict)
    created_at = models.DateTimeField(default=timezone.now, db_index=True)

    objects = ImmutableStageEventManager()

    def save(self, *args, **kwargs):
        if not self._state.adding:
            from django.core.exceptions import ValidationError
            raise ValidationError("CandidateStageEvent records are immutable and cannot be modified.")
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        from django.core.exceptions import ValidationError
        raise ValidationError("CandidateStageEvent records are immutable and cannot be deleted.")

    class Meta:
        db_table = "candidate_stage_events"
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["candidate", "created_at"], name="idx_stage_evt_cand_created"),
        ]


class CandidateNote(models.Model):
    """Append-only internal recruiter and human interview notes (never exposed to candidates)."""
    NOTE_TYPE_CHOICES = [
        ("internal", "Internal Note"),
        ("human_interview", "Human Interview Note"),
        ("accommodation", "Accommodation Note"),
        ("merge", "Merge Audit Note"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    candidate = models.ForeignKey(
        Candidate, on_delete=models.CASCADE, related_name="pipeline_notes", db_column="candidate_id"
    )
    note_type = models.CharField(max_length=30, choices=NOTE_TYPE_CHOICES, default="internal", db_index=True)
    body = models.TextField()
    author_email = models.CharField(max_length=255)
    author_role = models.CharField(max_length=50, default="admin")
    is_internal = models.BooleanField(default=True)
    created_at = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        db_table = "candidate_notes"
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["candidate", "note_type", "created_at"], name="idx_cand_note_type_created"),
        ]

    def __str__(self):
        return f"[{self.note_type}] {self.author_email} on {self.candidate_id}"


class RecruitmentEmailTemplateType(models.TextChoices):
    APTITUDE = "aptitude", "Aptitude / MCQ Test"
    CODING = "coding", "Technical / Coding Test"
    AI_INTERVIEW = "ai_interview", "AI Interview"
    HUMAN_INTERVIEW = "human_interview", "Human Interview"
    SHORTLISTING = "shortlisting", "Shortlisting Notice"
    OFFER = "offer", "Offer Letter"
    REJECTION = "rejection", "Rejection Update"
    CUSTOM = "custom", "Custom Email"


class EmailTemplate(models.Model):
    """Editable recruitment email templates used by the Admin Mail Studio."""
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    slug = models.CharField(max_length=64, unique=True)
    name = models.CharField(max_length=120)
    template_type = models.CharField(
        max_length=30,
        choices=RecruitmentEmailTemplateType.choices,
        db_index=True,
    )
    subject_template = models.CharField(max_length=255)
    body_html_template = models.TextField()
    body_text_template = models.TextField(blank=True, default="")
    available_variables = models.JSONField(default=list)
    default_values = models.JSONField(default=dict)
    is_system_default = models.BooleanField(default=False)
    is_active = models.BooleanField(default=True)
    updated_by = models.CharField(max_length=255, blank=True, default="system")
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "email_templates"
        ordering = ["name"]

    def __str__(self):
        return f"{self.name} ({self.slug})"


class RecruitmentEmailLog(models.Model):
    """History of outbound recruitment and test-send emails (tokens are redacted)."""
    STATUS_CHOICES = [
        ("queued", "Queued"),
        ("sent", "Sent"),
        ("failed", "Failed"),
        ("unknown", "Unknown Delivery"),
        ("test", "Test Sent"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    recipient_email = models.CharField(max_length=255, db_index=True)
    recipient_name = models.CharField(max_length=255, blank=True, default="")
    candidate = models.ForeignKey(
        Candidate, on_delete=models.SET_NULL, null=True, blank=True, related_name="email_logs", db_column="candidate_id"
    )
    session = models.ForeignKey(
        Session, on_delete=models.SET_NULL, null=True, blank=True, related_name="recruitment_email_logs", db_column="session_id"
    )
    round = models.ForeignKey(
        SessionRound, on_delete=models.SET_NULL, null=True, blank=True, related_name="email_logs", db_column="round_id"
    )
    attempt = models.ForeignKey(
        ApplicantRoundAttempt, on_delete=models.SET_NULL, null=True, blank=True, related_name="email_logs", db_column="attempt_id"
    )
    template_type = models.CharField(
        max_length=30,
        choices=RecruitmentEmailTemplateType.choices,
        default=RecruitmentEmailTemplateType.CUSTOM,
        db_index=True,
    )
    template_slug = models.CharField(max_length=64, blank=True, default="")
    subject = models.CharField(max_length=255)
    rendered_html = models.TextField(blank=True, default="")
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default="queued", db_index=True)
    provider = models.CharField(max_length=40, blank=True, default="")
    provider_request_id = models.CharField(max_length=128, blank=True, default="")
    error_summary = models.CharField(max_length=255, blank=True, default="")
    metadata = models.JSONField(default=dict)
    sent_by = models.CharField(max_length=255, blank=True, default="")
    is_test_send = models.BooleanField(default=False, db_index=True)
    created_at = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        db_table = "recruitment_email_logs"
        ordering = ["-created_at"]


class ProctoringConsent(models.Model):
    """Immutable versioned consent record captured before device permissions."""
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    candidate = models.ForeignKey(
        Candidate, on_delete=models.CASCADE, related_name="proctoring_consents", db_column="candidate_id"
    )
    attempt = models.ForeignKey(
        ApplicantRoundAttempt, on_delete=models.CASCADE, related_name="consents", db_column="attempt_id"
    )
    policy_version = models.CharField(max_length=32, default="2026-12-v1")
    location_mode = models.CharField(
        max_length=20,
        choices=LocationMode.choices,
        default=LocationMode.REQUIRED_GPS,
    )
    location_purpose = models.TextField(blank=True, default="")
    policy_snapshot = models.JSONField(default=dict)
    consent_camera = models.BooleanField(default=False)
    consent_microphone = models.BooleanField(default=False)
    consent_location = models.BooleanField(default=False)
    consent_recording = models.BooleanField(default=False)
    alternative_requested = models.BooleanField(default=False)
    accommodation_note = models.TextField(blank=True, default="")
    ip_address = models.CharField(max_length=45, blank=True, default="")
    user_agent = models.TextField(blank=True, default="")
    accepted_at = models.DateTimeField(default=timezone.now)
    withdrawn_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "proctoring_consents"
        ordering = ["-accepted_at"]


class ProctoringRecording(models.Model):
    """Unified proctoring session & external object-storage metadata (NO media BLOBs in Postgres)."""
    RECORDING_STATUS_CHOICES = [
        ("pending", "Pending"),
        ("recording", "Recording"),
        ("uploading", "Uploading"),
        ("completed", "Completed"),
        ("incomplete", "Incomplete"),
        ("corrupted", "Corrupted"),
        ("deleted", "Deleted"),
        ("failed", "Failed"),
    ]
    SESSION_STATE_CHOICES = [
        ("not_started", "Not Started"),
        ("active", "Active"),
        ("interrupted", "Interrupted"),
        ("finalizing", "Finalizing"),
        ("completed", "Completed"),
        ("incomplete", "Incomplete"),
        ("terminated", "Terminated"),
        ("withdrawn", "Consent Withdrawn"),
    ]
    REVIEW_STATUS_CHOICES = [
        ("pending_review", "Pending Review"),
        ("in_review", "In Review"),
        ("cleared", "Cleared"),
        ("flagged", "Flagged"),
        ("needs_investigation", "Needs Investigation"),
    ]
    STORAGE_CHOICES = [
        ("r2", "Cloudflare R2"),
        ("local_dev", "Local Dev Storage"),
        ("none", "Disabled / Metadata Only"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    attempt = models.OneToOneField(
        ApplicantRoundAttempt, on_delete=models.CASCADE, related_name="recording", db_column="attempt_id"
    )
    storage_backend = models.CharField(max_length=20, choices=STORAGE_CHOICES, default="none")
    object_prefix = models.CharField(max_length=500, blank=True, default="")
    manifest_key = models.CharField(max_length=500, blank=True, default="")
    assembled_object_key = models.CharField(max_length=500, blank=True, default="")
    mime_type = models.CharField(max_length=100, blank=True, default="video/webm")
    video_codec = models.CharField(max_length=50, blank=True, default="")
    audio_codec = models.CharField(max_length=50, blank=True, default="")
    configured_video_bps = models.IntegerField(default=160000)
    configured_audio_bps = models.IntegerField(default=32000)
    quota_max_bytes = models.BigIntegerField(default=0)
    expected_chunks = models.IntegerField(default=0)
    uploaded_chunks = models.IntegerField(default=0)
    video_chunks_uploaded = models.IntegerField(default=0)
    audio_chunks_uploaded = models.IntegerField(default=0)
    failed_chunks_count = models.IntegerField(default=0)
    gap_count = models.IntegerField(default=0)
    total_size_bytes = models.BigIntegerField(default=0)
    duration_seconds = models.IntegerField(default=0)
    sha256_manifest = models.CharField(max_length=64, blank=True, default="")
    recording_status = models.CharField(max_length=20, choices=RECORDING_STATUS_CHOICES, default="pending", db_index=True)
    session_state = models.CharField(max_length=24, choices=SESSION_STATE_CHOICES, default="not_started", db_index=True)
    review_status = models.CharField(max_length=24, choices=REVIEW_STATUS_CHOICES, default="pending_review", db_index=True)
    recording_started_at = models.DateTimeField(null=True, blank=True)
    recording_ended_at = models.DateTimeField(null=True, blank=True)
    last_heartbeat_at = models.DateTimeField(null=True, blank=True)
    finalized_at = models.DateTimeField(null=True, blank=True)
    gps_sampling_interval_seconds = models.IntegerField(default=60)
    location_samples_count = models.IntegerField(default=0)

    location_mode = models.CharField(
        max_length=20,
        choices=LocationMode.choices,
        default=LocationMode.REQUIRED_GPS,
    )
    initial_lat = models.FloatField(null=True, blank=True)
    initial_lng = models.FloatField(null=True, blank=True)
    initial_accuracy_m = models.FloatField(null=True, blank=True)
    latest_lat = models.FloatField(null=True, blank=True)
    latest_lng = models.FloatField(null=True, blank=True)
    latest_accuracy_m = models.FloatField(null=True, blank=True)
    location_drift_m = models.FloatField(null=True, blank=True)
    location_history = models.JSONField(default=list)
    browser_info = models.JSONField(default=dict)

    retention_expires_at = models.DateTimeField(null=True, blank=True, db_index=True)
    deleted_at = models.DateTimeField(null=True, blank=True)
    deletion_reason = models.CharField(max_length=255, blank=True, default="")
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "proctoring_recordings"
        ordering = ["-created_at"]


class ProctoringRecordingChunk(models.Model):
    """Per-chunk upload metadata and checksums (NO binary media stored in PostgreSQL)."""
    MEDIA_KIND_CHOICES = [
        ("video", "Video"),
        ("audio", "Audio"),
    ]
    UPLOAD_STATUS_CHOICES = [
        ("presigned", "Presigned"),
        ("uploaded", "Uploaded"),
        ("verified", "Verified"),
        ("failed", "Failed"),
        ("missing", "Missing"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    recording = models.ForeignKey(
        ProctoringRecording, on_delete=models.CASCADE, related_name="chunks", db_column="recording_id"
    )
    media_kind = models.CharField(max_length=10, choices=MEDIA_KIND_CHOICES, default="video", db_index=True)
    chunk_index = models.IntegerField()
    idempotency_key = models.CharField(max_length=128, null=True, blank=True, unique=True)
    object_key = models.CharField(max_length=500)
    mime_type = models.CharField(max_length=100, default="video/webm")
    size_bytes = models.BigIntegerField(default=0)
    duration_ms = models.IntegerField(default=0)
    started_at = models.DateTimeField(null=True, blank=True)
    ended_at = models.DateTimeField(null=True, blank=True)
    sha256_checksum = models.CharField(max_length=64, blank=True, default="")
    upload_status = models.CharField(max_length=20, choices=UPLOAD_STATUS_CHOICES, default="presigned", db_index=True)
    retry_count = models.IntegerField(default=0)
    error_message = models.CharField(max_length=255, blank=True, default="")
    verified_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = "proctoring_recording_chunks"
        unique_together = [("recording", "media_kind", "chunk_index")]
        indexes = [
            models.Index(fields=["recording", "media_kind", "chunk_index"], name="idx_proct_chunk_rec_kind_idx"),
        ]
        ordering = ["media_kind", "chunk_index"]


class ProctoringLocationSample(models.Model):
    """Consent-based rounded periodic GPS sample linked to candidate & assessment attempt."""
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    candidate = models.ForeignKey(
        Candidate, on_delete=models.CASCADE, related_name="proctoring_location_samples", db_column="candidate_id"
    )
    attempt = models.ForeignKey(
        ApplicantRoundAttempt, on_delete=models.CASCADE, related_name="proctoring_location_samples", db_column="attempt_id"
    )
    recording = models.ForeignKey(
        ProctoringRecording, on_delete=models.CASCADE, null=True, blank=True, related_name="location_samples", db_column="recording_id"
    )
    latitude = models.FloatField()
    longitude = models.FloatField()
    accuracy_m = models.FloatField()
    captured_at = models.DateTimeField(db_index=True)
    source = models.CharField(max_length=32, default="browser_geolocation")
    idempotency_key = models.CharField(max_length=128, null=True, blank=True, unique=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = "proctoring_location_samples"
        indexes = [
            models.Index(fields=["attempt", "captured_at"], name="idx_proct_loc_att_time"),
        ]
        ordering = ["captured_at"]


class ProctoringEvent(models.Model):
    """Neutral timestamped markers assisting human proctoring review."""
    SEVERITY_CHOICES = [
        ("info", "Info"),
        ("low", "Low"),
        ("medium", "Medium"),
        ("high", "High"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    attempt = models.ForeignKey(
        ApplicantRoundAttempt, on_delete=models.CASCADE, related_name="proctoring_events", db_column="attempt_id"
    )
    recording = models.ForeignKey(
        ProctoringRecording, on_delete=models.SET_NULL, null=True, blank=True, related_name="events", db_column="recording_id"
    )
    event_type = models.CharField(max_length=64, db_index=True)
    severity = models.CharField(max_length=16, choices=SEVERITY_CHOICES, default="info")
    occurred_at = models.DateTimeField(default=timezone.now, db_index=True)
    duration_ms = models.IntegerField(null=True, blank=True)
    details = models.JSONField(default=dict)
    idempotency_key = models.CharField(max_length=128, null=True, blank=True, unique=True)
    snapshot_object_key = models.CharField(max_length=500, blank=True, default="")
    acknowledged_by = models.CharField(max_length=255, blank=True, default="")
    acknowledged_at = models.DateTimeField(null=True, blank=True)
    review_note = models.TextField(blank=True, default="")
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = "proctoring_events"
        indexes = [
            models.Index(fields=["attempt", "occurred_at"], name="idx_proct_evt_att_time"),
        ]
        ordering = ["occurred_at"]


class ProctoringReview(models.Model):
    """Append-only human proctoring evidence reviews (never auto-rejects/hires)."""
    REVIEW_STATUS_CHOICES = ProctoringRecording.REVIEW_STATUS_CHOICES

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    candidate = models.ForeignKey(
        Candidate, on_delete=models.CASCADE, related_name="proctoring_reviews", db_column="candidate_id"
    )
    attempt = models.ForeignKey(
        ApplicantRoundAttempt, on_delete=models.CASCADE, related_name="proctoring_reviews", db_column="attempt_id"
    )
    recording = models.ForeignKey(
        ProctoringRecording, on_delete=models.SET_NULL, null=True, blank=True, related_name="reviews", db_column="recording_id"
    )
    reviewer_email = models.CharField(max_length=255)
    reviewer_role = models.CharField(max_length=50, default="reviewer")
    previous_status = models.CharField(max_length=24, choices=REVIEW_STATUS_CHOICES, blank=True, default="")
    review_status = models.CharField(max_length=24, choices=REVIEW_STATUS_CHOICES, default="pending_review", db_index=True)
    internal_notes = models.TextField(blank=True, default="")
    evidence_checked = models.JSONField(default=dict)
    created_at = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        db_table = "proctoring_reviews"
        indexes = [
            models.Index(fields=["attempt", "created_at"], name="idx_proct_rev_att_time"),
        ]
        ordering = ["-created_at"]


class VerificationReview(models.Model):
    """Append-only human review decisions (no automatic AI-cheating verdicts)."""
    VERDICT_CHOICES = [
        ("pending", "Pending Review"),
        ("verified_clean", "Verified Clean"),
        ("needs_followup", "Needs Follow-Up"),
        ("flagged_for_review", "Flagged for Human Review"),
        ("disqualified", "Disqualified"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    attempt = models.ForeignKey(
        ApplicantRoundAttempt, on_delete=models.CASCADE, related_name="verification_reviews", db_column="attempt_id"
    )
    reviewer_email = models.CharField(max_length=255)
    reviewer_role = models.CharField(max_length=50, default="reviewer")
    verdict = models.CharField(max_length=30, choices=VERDICT_CHOICES, default="pending", db_index=True)
    ai_concern_note = models.TextField(blank=True, default="")
    internal_notes = models.TextField(blank=True, default="")
    created_at = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        db_table = "verification_reviews"
        ordering = ["-created_at"]


class CandidatePortalSession(models.Model):
    """Short-lived hashed magic-link/OTP session for external candidate portal access."""
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    normalized_email = models.CharField(max_length=255, db_index=True)
    token_hash = models.CharField(max_length=64, unique=True)
    expires_at = models.DateTimeField()
    revoked_at = models.DateTimeField(null=True, blank=True)
    last_used_at = models.DateTimeField(null=True, blank=True)
    ip_address = models.CharField(max_length=45, blank=True, default="")
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = "candidate_portal_sessions"
        ordering = ["-created_at"]


class DataDeletionRequest(models.Model):
    """DSAR export/deletion request tracking for candidate privacy compliance."""
    REQUEST_TYPE_CHOICES = [
        ("delete_recordings", "Delete Recordings"),
        ("delete_all_data", "Delete All Personal Data"),
        ("export_data", "Export Personal Data"),
    ]
    STATUS_CHOICES = [
        ("pending", "Pending"),
        ("verified", "Identity Verified"),
        ("processing", "Processing"),
        ("completed", "Completed"),
        ("rejected", "Rejected"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    candidate = models.ForeignKey(
        Candidate, on_delete=models.SET_NULL, null=True, blank=True, related_name="deletion_requests", db_column="candidate_id"
    )
    normalized_email = models.CharField(max_length=255, db_index=True)
    request_type = models.CharField(max_length=30, choices=REQUEST_TYPE_CHOICES)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default="pending", db_index=True)
    notes = models.TextField(blank=True, default="")
    requested_at = models.DateTimeField(default=timezone.now)
    processed_by = models.CharField(max_length=255, blank=True, default="")
    processed_at = models.DateTimeField(null=True, blank=True)
    audit_summary = models.JSONField(default=dict)

    class Meta:
        db_table = "data_deletion_requests"
        ordering = ["-requested_at"]


# ─── Human Interview Scheduling & Structured Feedback (Phase 3L) ─────────────

class InterviewMode(models.TextChoices):
    VIDEO = "video", "Video Call"
    PHONE = "phone", "Phone Call"
    IN_PERSON = "in_person", "In Person"


class InterviewStatus(models.TextChoices):
    SCHEDULED = "scheduled", "Scheduled"
    RESCHEDULED = "rescheduled", "Rescheduled"
    COMPLETED = "completed", "Completed"
    CANCELLED = "cancelled", "Cancelled"
    NO_SHOW = "no_show", "No Show"


class InterviewRecommendation(models.TextChoices):
    STRONG_YES = "strong_yes", "Strong Yes"
    YES = "yes", "Yes"
    NEUTRAL = "neutral", "Neutral"
    NO = "no", "No"
    STRONG_NO = "strong_no", "Strong No"


class Interview(models.Model):
    """Per-candidate scheduled human interview with optimistic locking & history."""
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    candidate = models.ForeignKey(
        Candidate, on_delete=models.CASCADE, related_name="interviews", db_column="candidate_id"
    )
    session = models.ForeignKey(
        Session, on_delete=models.CASCADE, related_name="interviews", db_column="session_id"
    )
    session_round = models.ForeignKey(
        SessionRound,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="scheduled_interviews",
        db_column="session_round_id",
    )
    round_label = models.CharField(max_length=120, default="Human Interview")
    scheduled_at = models.DateTimeField(db_index=True)
    duration_minutes = models.PositiveIntegerField(default=45)
    timezone_name = models.CharField(max_length=64, default="Asia/Kolkata")
    mode = models.CharField(max_length=20, choices=InterviewMode.choices, default=InterviewMode.VIDEO)
    meeting_url = models.URLField(max_length=500, blank=True, default="")
    location = models.CharField(max_length=255, blank=True, default="")
    instructions = models.TextField(blank=True, default="")
    interviewer = models.ForeignKey(
        AdminUser,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="assigned_interviews",
        db_column="interviewer_id",
    )
    interviewer_email = models.CharField(max_length=255, blank=True, default="", db_index=True)
    interviewer_name = models.CharField(max_length=255, blank=True, default="")
    status = models.CharField(
        max_length=20,
        choices=InterviewStatus.choices,
        default=InterviewStatus.SCHEDULED,
        db_index=True,
    )
    cancel_reason = models.TextField(blank=True, default="")
    rescheduled_from = models.ForeignKey(
        "self",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="rescheduled_to",
        db_column="rescheduled_from_id",
    )
    scheduled_by = models.CharField(max_length=255, blank=True, default="")
    version = models.PositiveIntegerField(default=1)
    idempotency_key = models.CharField(max_length=128, null=True, blank=True, unique=True)
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "recruitment_interviews"
        ordering = ["-scheduled_at"]
        indexes = [
            models.Index(fields=["candidate", "status", "scheduled_at"], name="idx_intv_cand_stat_at"),
            models.Index(fields=["interviewer_email", "scheduled_at"], name="idx_intv_intwr_at"),
        ]

    def __str__(self):
        return f"{self.round_label} ({self.status}) for {self.candidate_id}"


class InterviewFeedback(models.Model):
    """Structured internal interviewer feedback (never exposed to candidates)."""
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    interview = models.ForeignKey(
        Interview, on_delete=models.CASCADE, related_name="feedback_entries", db_column="interview_id"
    )
    author = models.ForeignKey(
        AdminUser,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="interview_feedback",
        db_column="author_id",
    )
    author_email = models.CharField(max_length=255)
    author_name = models.CharField(max_length=255, blank=True, default="")
    author_role = models.CharField(max_length=50, default="reviewer")
    score = models.FloatField(null=True, blank=True)
    recommendation = models.CharField(max_length=24, choices=InterviewRecommendation.choices)
    strengths = models.TextField(blank=True, default="")
    concerns = models.TextField(blank=True, default="")
    notes = models.TextField(blank=True, default="")
    is_internal = models.BooleanField(default=True)
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "recruitment_interview_feedback"
        ordering = ["-updated_at"]
        unique_together = [("interview", "author_email")]

    def __str__(self):
        return f"Feedback by {self.author_email} ({self.recommendation}) on {self.interview_id}"
