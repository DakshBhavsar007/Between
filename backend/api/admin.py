from django.contrib import admin
from api.models import (
    Company, APIKey, Session, Candidate, SkillTaxonomy, ChatHistory, IngestJob,
    DeveloperAccount, DeveloperAPIKey, APIUsageLog, MonthlyUsageSummary, Webhook,
    WebhookDeliveryLog, BillingSubscription, EmbedToken, JobSeekerAccount,
    JobApplication, Notification, ResumeDraft, ResumeVersion, SavedJob,
    CompanyBillingSubscription, SeekerBillingSubscription, SessionRound,
    MCQQuestion, CodingProblem, ApplicantRoundAttempt, SeekerMockAttempt,
    SubscriptionPlan, MarketRegionConfig, SalaryTimelineConfig, GrowthSkillFallback,
    LocationLookup, SupportTicket, Review, AdminBanLog, GeminiProject,
    GeminiApiKey, AgentModelConfig, GroqApiKey, AdminAuditLog,
    AdminUser, CandidateStageEvent, CandidateNote, EmailTemplate, RecruitmentEmailLog,
    ProctoringConsent, ProctoringRecording, ProctoringRecordingChunk,
    ProctoringLocationSample, ProctoringEvent, ProctoringReview,
    VerificationReview, CandidatePortalSession,
    DataDeletionRequest,
    Interview, InterviewFeedback,
)

# ─── Recruiter & Platform Core Models ──────────────────────────────────────────

@admin.register(Company)
class CompanyAdmin(admin.ModelAdmin):
    list_display = ('id', 'name', 'email', 'tier', 'is_active', 'is_banned', 'created_at')
    list_filter = ('tier', 'is_active', 'is_banned')
    search_fields = ('name', 'email')

@admin.register(APIKey)
class APIKeyAdmin(admin.ModelAdmin):
    list_display = ('id', 'company', 'key_name', 'environment', 'is_active', 'created_at')
    list_filter = ('environment', 'is_active')
    search_fields = ('key_name', 'secret_key', 'public_key')

@admin.register(Session)
class SessionAdmin(admin.ModelAdmin):
    list_display = ('id', 'company', 'name', 'job_title', 'status', 'created_at')
    list_filter = ('status',)
    search_fields = ('name', 'job_title')

@admin.register(Candidate)
class CandidateAdmin(admin.ModelAdmin):
    list_display = ('id', 'session', 'name', 'email', 'match_score', 'recommendation', 'status', 'created_at')
    list_filter = ('status', 'recommendation', 'source')
    search_fields = ('name', 'email')

@admin.register(SkillTaxonomy)
class SkillTaxonomyAdmin(admin.ModelAdmin):
    list_display = ('id', 'skill_name', 'canonical_name', 'category', 'created_at')
    search_fields = ('skill_name', 'canonical_name', 'category')

@admin.register(ChatHistory)
class ChatHistoryAdmin(admin.ModelAdmin):
    list_display = ('id', 'session', 'role', 'created_at')
    list_filter = ('role',)

@admin.register(IngestJob)
class IngestJobAdmin(admin.ModelAdmin):
    list_display = ('id', 'session', 'type', 'status', 'total_files', 'processed_files', 'created_at')
    list_filter = ('type', 'status')


# ─── Developer Portal Models ───────────────────────────────────────────────────

@admin.register(DeveloperAccount)
class DeveloperAccountAdmin(admin.ModelAdmin):
    list_display = ('id', 'company_name', 'email', 'tier', 'is_verified', 'is_banned', 'created_at')
    list_filter = ('tier', 'is_verified', 'is_banned')
    search_fields = ('company_name', 'email', 'full_name')

@admin.register(DeveloperAPIKey)
class DeveloperAPIKeyAdmin(admin.ModelAdmin):
    list_display = ('id', 'developer', 'key_name', 'environment', 'is_active', 'created_at')
    list_filter = ('environment', 'is_active')
    search_fields = ('key_name', 'secret_key')

@admin.register(APIUsageLog)
class APIUsageLogAdmin(admin.ModelAdmin):
    list_display = ('id', 'developer', 'endpoint', 'status_code', 'latency_ms', 'timestamp')
    list_filter = ('status_code',)
    search_fields = ('endpoint',)

@admin.register(MonthlyUsageSummary)
class MonthlyUsageSummaryAdmin(admin.ModelAdmin):
    list_display = ('id', 'developer', 'year_month', 'total_api_calls', 'parse_count', 'match_count')
    list_filter = ('year_month',)

@admin.register(Webhook)
class WebhookAdmin(admin.ModelAdmin):
    list_display = ('id', 'developer', 'url', 'is_active', 'failure_count', 'created_at')
    list_filter = ('is_active',)
    search_fields = ('url',)

@admin.register(WebhookDeliveryLog)
class WebhookDeliveryLogAdmin(admin.ModelAdmin):
    list_display = ('id', 'webhook', 'event_type', 'status_code', 'created_at')
    list_filter = ('status_code', 'event_type')

@admin.register(BillingSubscription)
class BillingSubscriptionAdmin(admin.ModelAdmin):
    list_display = ('id', 'developer', 'plan', 'status', 'created_at')
    list_filter = ('plan', 'status')

@admin.register(EmbedToken)
class EmbedTokenAdmin(admin.ModelAdmin):
    list_display = ('id', 'developer', 'token', 'allowed_domain', 'is_active', 'created_at')
    list_filter = ('is_active',)
    search_fields = ('token', 'allowed_domain')


# ─── Job Seeker Portal & Recruitment Models ────────────────────────────────────

@admin.register(JobSeekerAccount)
class JobSeekerAccountAdmin(admin.ModelAdmin):
    list_display = ('id', 'full_name', 'email', 'headline', 'tier', 'is_active', 'is_banned', 'created_at')
    list_filter = ('tier', 'is_active', 'is_banned')
    search_fields = ('full_name', 'email')

@admin.register(JobApplication)
class JobApplicationAdmin(admin.ModelAdmin):
    list_display = ('id', 'seeker', 'session', 'status', 'applied_at')
    list_filter = ('status',)
    search_fields = ('seeker__full_name', 'session__job_title')

@admin.register(Notification)
class NotificationAdmin(admin.ModelAdmin):
    list_display = ('id', 'type', 'title', 'is_read', 'created_at')
    list_filter = ('type', 'is_read')
    search_fields = ('title', 'message')

@admin.register(ResumeDraft)
class ResumeDraftAdmin(admin.ModelAdmin):
    list_display = ('id', 'seeker', 'title', 'template_id', 'ats_score', 'is_active', 'created_at')
    list_filter = ('template_id', 'is_active')
    search_fields = ('title',)

@admin.register(ResumeVersion)
class ResumeVersionAdmin(admin.ModelAdmin):
    list_display = ('id', 'draft', 'title', 'ats_score', 'created_at')
    search_fields = ('title',)

@admin.register(SavedJob)
class SavedJobAdmin(admin.ModelAdmin):
    list_display = ('id', 'seeker', 'session', 'saved_at')

@admin.register(CompanyBillingSubscription)
class CompanyBillingSubscriptionAdmin(admin.ModelAdmin):
    list_display = ('id', 'company', 'plan', 'status', 'created_at')
    list_filter = ('plan', 'status')

@admin.register(SeekerBillingSubscription)
class SeekerBillingSubscriptionAdmin(admin.ModelAdmin):
    list_display = ('id', 'seeker', 'plan', 'status', 'created_at')
    list_filter = ('plan', 'status')

@admin.register(SessionRound)
class SessionRoundAdmin(admin.ModelAdmin):
    list_display = ('id', 'session', 'round_number', 'name', 'round_type', 'is_active')
    list_filter = ('round_type', 'is_active')

@admin.register(MCQQuestion)
class MCQQuestionAdmin(admin.ModelAdmin):
    list_display = ('id', 'category', 'question_text', 'correct_option', 'difficulty')
    list_filter = ('category', 'difficulty')
    search_fields = ('question_text',)

@admin.register(CodingProblem)
class CodingProblemAdmin(admin.ModelAdmin):
    list_display = ('id', 'slug', 'title', 'difficulty')
    list_filter = ('difficulty',)
    search_fields = ('title', 'slug', 'description')

@admin.register(ApplicantRoundAttempt)
class ApplicantRoundAttemptAdmin(admin.ModelAdmin):
    list_display = ('id', 'candidate', 'round', 'status', 'overall_score', 'started_at')
    list_filter = ('status',)

@admin.register(SeekerMockAttempt)
class SeekerMockAttemptAdmin(admin.ModelAdmin):
    list_display = ('id', 'seeker', 'attempt_type', 'status', 'score', 'created_at')
    list_filter = ('attempt_type', 'status')


# ─── System Configurations & AI Rotations ────────────────────────────────────

@admin.register(SubscriptionPlan)
class SubscriptionPlanAdmin(admin.ModelAdmin):
    list_display = ('id', 'name', 'price', 'currency', 'period', 'target_portal', 'is_active')
    list_filter = ('target_portal', 'is_active')
    search_fields = ('name', 'id')

@admin.register(MarketRegionConfig)
class MarketRegionConfigAdmin(admin.ModelAdmin):
    list_display = ('name', 'fallback_value', 'color_hex', 'is_active')
    list_filter = ('is_active',)
    search_fields = ('name',)

@admin.register(SalaryTimelineConfig)
class SalaryTimelineConfigAdmin(admin.ModelAdmin):
    list_display = ('year', 'salary_k', 'is_projection')
    list_filter = ('is_projection',)
    search_fields = ('year',)

@admin.register(GrowthSkillFallback)
class GrowthSkillFallbackAdmin(admin.ModelAdmin):
    list_display = ('name', 'growth_percentage', 'median_salary', 'is_active')
    list_filter = ('is_active',)
    search_fields = ('name',)

@admin.register(LocationLookup)
class LocationLookupAdmin(admin.ModelAdmin):
    list_display = ('country', 'state', 'created_at')
    search_fields = ('country', 'state')

@admin.register(SupportTicket)
class SupportTicketAdmin(admin.ModelAdmin):
    list_display = ('id', 'name', 'email', 'subject', 'status', 'created_at')
    list_filter = ('status',)
    search_fields = ('name', 'email', 'subject')

@admin.register(Review)
class ReviewAdmin(admin.ModelAdmin):
    list_display = ('id', 'user_type', 'rating', 'is_featured', 'created_at')
    list_filter = ('user_type', 'rating', 'is_featured')
    search_fields = ('text',)

@admin.register(AdminBanLog)
class AdminBanLogAdmin(admin.ModelAdmin):
    list_display = ('id', 'admin_email', 'target_type', 'target_id', 'action', 'timestamp')
    list_filter = ('target_type', 'action')
    search_fields = ('admin_email', 'target_id')


# ─── Gemini API Key Rotation & Agent Model Config ────────────────────────────

class GeminiApiKeyInline(admin.TabularInline):
    model = GeminiApiKey
    extra = 0
    fields = ('label', 'key', 'is_active', 'created_at')
    readonly_fields = ('created_at',)

@admin.register(GeminiProject)
class GeminiProjectAdmin(admin.ModelAdmin):
    list_display = ('name', 'quota_display', 'rpm_limit', 'is_active', 'last_reset')
    list_filter = ('is_active',)
    search_fields = ('name',)
    readonly_fields = ('daily_usage', 'last_reset', 'created_at')
    inlines = [GeminiApiKeyInline]
    actions = ['reset_daily_usage', 'toggle_active']

    @admin.display(description='Quota (Used/Limit)')
    def quota_display(self, obj):
        pct = (obj.daily_usage / obj.daily_limit * 100) if obj.daily_limit > 0 else 0
        status = "🔴" if pct >= 100 else "🟡" if pct >= 75 else "🟢"
        return f"{status} {obj.daily_usage}/{obj.daily_limit} ({pct:.0f}%)"

    @admin.action(description='Reset daily usage to 0')
    def reset_daily_usage(self, request, queryset):
        queryset.update(daily_usage=0)

    @admin.action(description='Toggle active status')
    def toggle_active(self, request, queryset):
        for obj in queryset:
            obj.is_active = not obj.is_active
            obj.save(update_fields=['is_active'])

@admin.register(GeminiApiKey)
class GeminiApiKeyAdmin(admin.ModelAdmin):
    list_display = ('label', 'project', 'masked_key', 'is_active', 'created_at')
    list_filter = ('is_active', 'project')
    search_fields = ('label',)
    readonly_fields = ('created_at',)

    @admin.display(description='API Key (Masked)')
    def masked_key(self, obj):
        if len(obj.key) > 12:
            return obj.key[:8] + "..." + obj.key[-4:]
        return "***"

@admin.register(AgentModelConfig)
class AgentModelConfigAdmin(admin.ModelAdmin):
    list_display = ('agent_name', 'display_name', 'primary_provider', 'fallback_provider', 'is_active')
    list_filter = ('primary_provider', 'fallback_provider', 'is_active')
    list_editable = ('primary_provider', 'fallback_provider', 'is_active')
    search_fields = ('agent_name', 'display_name')

@admin.register(GroqApiKey)
class GroqApiKeyAdmin(admin.ModelAdmin):
    list_display = ('id', 'label', 'is_active', 'usage_count', 'last_used_at', 'created_at')
    list_filter = ('is_active',)
    search_fields = ('label',)

@admin.register(AdminAuditLog)
class AdminAuditLogAdmin(admin.ModelAdmin):
    list_display = ('id', 'admin_email', 'admin_role', 'action', 'target_type', 'timestamp')
    list_filter = ('admin_role', 'action', 'target_type')
    search_fields = ('admin_email', 'action', 'target_id')


# ─── Recruitment Pipeline, Mail Studio & Proctoring Metadata ──────────────────

@admin.register(AdminUser)
class AdminUserAdmin(admin.ModelAdmin):
    list_display = ('email', 'full_name', 'role', 'is_active', 'last_login_at', 'created_at')
    list_filter = ('role', 'is_active')
    search_fields = ('email', 'full_name')


@admin.register(EmailTemplate)
class EmailTemplateAdmin(admin.ModelAdmin):
    list_display = ('slug', 'name', 'template_type', 'is_system_default', 'is_active', 'updated_at')
    list_filter = ('template_type', 'is_system_default', 'is_active')
    search_fields = ('slug', 'name', 'subject_template')


@admin.register(RecruitmentEmailLog)
class RecruitmentEmailLogAdmin(admin.ModelAdmin):
    list_display = ('recipient_email', 'template_type', 'status', 'provider', 'is_test_send', 'sent_by', 'created_at')
    list_filter = ('template_type', 'status', 'provider', 'is_test_send')
    search_fields = ('recipient_email', 'subject', 'sent_by')
    readonly_fields = ('created_at',)


@admin.register(CandidateStageEvent)
class CandidateStageEventAdmin(admin.ModelAdmin):
    list_display = ('candidate', 'from_stage', 'to_stage', 'changed_by', 'actor_type', 'created_at')
    list_filter = ('to_stage', 'actor_type')
    search_fields = ('changed_by', 'reason')
    readonly_fields = [f.name for f in CandidateStageEvent._meta.fields]

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(CandidateNote)
class CandidateNoteAdmin(admin.ModelAdmin):
    list_display = ('candidate', 'note_type', 'author_email', 'author_role', 'is_internal', 'created_at')
    list_filter = ('note_type', 'is_internal')
    search_fields = ('author_email',)
    readonly_fields = ('created_at',)

    def has_module_permission(self, request):
        return bool(request.user and request.user.is_active and request.user.is_superuser)

    def has_view_permission(self, request, obj=None):
        return bool(request.user and request.user.is_active and request.user.is_superuser)


def _log_admin_sensitive_read(request, action: str, target_type: str, target_id: str, details: dict):
    """Record authorized admin read access to sensitive proctoring metadata (no raw coords/PII)."""
    try:
        ip = (
            request.META.get('HTTP_X_FORWARDED_FOR', '').split(',')[0].strip()
            or request.META.get('REMOTE_ADDR', '')
        )[:45]
        user = getattr(request, 'user', None)
        admin_email = getattr(user, 'email', '') or getattr(user, 'username', '') or 'unknown'
        AdminAuditLog.objects.create(
            admin_email=admin_email,
            admin_role='super_admin' if getattr(user, 'is_superuser', False) else 'staff',
            action=action,
            target_type=target_type,
            target_id=str(target_id),
            details=details,
            ip_address=ip,
        )
    except Exception:
        pass


@admin.register(ProctoringConsent)
class ProctoringConsentAdmin(admin.ModelAdmin):
    list_display = (
        'candidate',
        'attempt',
        'policy_version',
        'location_mode',
        'consent_camera',
        'consent_microphone',
        'consent_location',
        'accepted_at',
    )
    list_filter = ('policy_version', 'location_mode', 'consent_location', 'alternative_requested')
    readonly_fields = [f.name for f in ProctoringConsent._meta.fields]

    def has_module_permission(self, request):
        return bool(request.user and request.user.is_active and request.user.is_superuser)

    def has_view_permission(self, request, obj=None):
        return bool(request.user and request.user.is_active and request.user.is_superuser)

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def change_view(self, request, object_id, form_url='', extra_context=None):
        if self.has_view_permission(request):
            obj = self.get_object(request, object_id)
            if obj is not None:
                _log_admin_sensitive_read(
                    request,
                    action='view_proctoring_consent',
                    target_type='proctoring_consent',
                    target_id=str(obj.id),
                    details={'attempt_id': str(obj.attempt_id), 'location_mode': obj.location_mode},
                )
        return super().change_view(request, object_id, form_url=form_url, extra_context=extra_context)


@admin.register(ProctoringRecording)
class ProctoringRecordingAdmin(admin.ModelAdmin):
    # Keep precise coordinates strictly out of ordinary admin list displays and search fields.
    list_display = (
        'attempt',
        'storage_backend',
        'recording_status',
        'location_mode',
        'uploaded_chunks',
        'total_size_bytes',
        'retention_expires_at',
    )
    list_filter = ('storage_backend', 'recording_status', 'location_mode')
    search_fields = ()
    readonly_fields = [f.name for f in ProctoringRecording._meta.fields]

    def has_module_permission(self, request):
        return bool(request.user and request.user.is_active and request.user.is_superuser)

    def has_view_permission(self, request, obj=None):
        return bool(request.user and request.user.is_active and request.user.is_superuser)

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return bool(request.user and request.user.is_active and request.user.is_superuser)

    def change_view(self, request, object_id, form_url='', extra_context=None):
        if self.has_view_permission(request):
            obj = self.get_object(request, object_id)
            if obj is not None:
                _log_admin_sensitive_read(
                    request,
                    action='view_proctoring_recording_location',
                    target_type='proctoring_recording',
                    target_id=str(obj.id),
                    details={
                        'attempt_id': str(obj.attempt_id),
                        'location_mode': obj.location_mode,
                        'has_coordinates': obj.initial_lat is not None and obj.initial_lng is not None,
                    },
                )
        return super().change_view(request, object_id, form_url=form_url, extra_context=extra_context)


@admin.register(ProctoringRecordingChunk)
class ProctoringRecordingChunkAdmin(admin.ModelAdmin):
    list_display = ('recording', 'chunk_index', 'size_bytes', 'upload_status', 'verified_at')
    list_filter = ('upload_status',)


@admin.register(ProctoringLocationSample)
class ProctoringLocationSampleAdmin(admin.ModelAdmin):
    # Keep raw latitude/longitude strictly out of admin list displays and search fields.
    list_display = ('id', 'candidate', 'attempt', 'accuracy_m', 'captured_at', 'source')
    list_filter = ('source',)
    search_fields = ()
    readonly_fields = [f.name for f in ProctoringLocationSample._meta.fields]

    def has_module_permission(self, request):
        return bool(request.user and request.user.is_active and request.user.is_superuser)

    def has_view_permission(self, request, obj=None):
        return bool(request.user and request.user.is_active and request.user.is_superuser)

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def change_view(self, request, object_id, form_url='', extra_context=None):
        if self.has_view_permission(request):
            obj = self.get_object(request, object_id)
            if obj is not None:
                _log_admin_sensitive_read(
                    request,
                    action='view_proctoring_location_sample',
                    target_type='proctoring_location_sample',
                    target_id=str(obj.id),
                    details={
                        'attempt_id': str(obj.attempt_id),
                        'source': obj.source,
                        'accuracy_m': obj.accuracy_m,
                    },
                )
        return super().change_view(request, object_id, form_url=form_url, extra_context=extra_context)


@admin.register(ProctoringEvent)
class ProctoringEventAdmin(admin.ModelAdmin):
    list_display = ('attempt', 'event_type', 'severity', 'occurred_at', 'acknowledged_by')
    list_filter = ('event_type', 'severity')


@admin.register(ProctoringReview)
class ProctoringReviewAdmin(admin.ModelAdmin):
    list_display = ('id', 'candidate', 'attempt', 'reviewer_email', 'reviewer_role', 'previous_status', 'review_status', 'created_at')
    list_filter = ('review_status', 'reviewer_role')
    search_fields = ('reviewer_email',)
    readonly_fields = [f.name for f in ProctoringReview._meta.fields]

    def has_module_permission(self, request):
        return bool(request.user and request.user.is_active and request.user.is_superuser)

    def has_view_permission(self, request, obj=None):
        return bool(request.user and request.user.is_active and request.user.is_superuser)

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def change_view(self, request, object_id, form_url='', extra_context=None):
        if self.has_view_permission(request):
            obj = self.get_object(request, object_id)
            if obj is not None:
                _log_admin_sensitive_read(
                    request,
                    action='view_proctoring_review',
                    target_type='proctoring_review',
                    target_id=str(obj.id),
                    details={
                        'attempt_id': str(obj.attempt_id),
                        'review_status': obj.review_status,
                    },
                )
        return super().change_view(request, object_id, form_url=form_url, extra_context=extra_context)


@admin.register(VerificationReview)
class VerificationReviewAdmin(admin.ModelAdmin):
    list_display = ('attempt', 'reviewer_email', 'reviewer_role', 'verdict', 'created_at')
    list_filter = ('verdict', 'reviewer_role')
    search_fields = ('reviewer_email',)


@admin.register(CandidatePortalSession)
class CandidatePortalSessionAdmin(admin.ModelAdmin):
    list_display = ('normalized_email', 'expires_at', 'revoked_at', 'last_used_at', 'created_at')
    search_fields = ('normalized_email',)


@admin.register(DataDeletionRequest)
class DataDeletionRequestAdmin(admin.ModelAdmin):
    list_display = ('normalized_email', 'request_type', 'status', 'requested_at', 'processed_by', 'processed_at')
    list_filter = ('request_type', 'status')
    search_fields = ('normalized_email',)


@admin.register(Interview)
class InterviewAdmin(admin.ModelAdmin):
    list_display = ('round_label', 'candidate', 'session', 'scheduled_at', 'mode', 'status', 'interviewer_email')
    list_filter = ('status', 'mode')
    search_fields = ('round_label', 'interviewer_email', 'interviewer_name')


@admin.register(InterviewFeedback)
class InterviewFeedbackAdmin(admin.ModelAdmin):
    list_display = ('interview', 'author_email', 'recommendation', 'score', 'is_internal', 'updated_at')
    list_filter = ('recommendation', 'is_internal')
    search_fields = ('author_email', 'author_name')
