"""
API URL Configuration
Wires all Django views to their HTTP routes,
mirroring the original FastAPI router layout.
"""
from django.urls import path
from api.views import (
    recruiter_auth,
    sessions,
    candidates,
    chat,
    export,
    ingest,
    apikey_auth,
    jobs,
    seeker_auth,
    seeker_resume,
    seeker_jobs,
    parse,
    google_auth,
    github_auth,
    companies,
    seeker_resume_builder,
    recruiter_billing,
    seeker_billing,
    password_reset,
    round_views,
    proctoring,
    ml_views,
    verification,
    admin_views,
    admin_mail_studio,
    admin_pipeline,
    admin_reviews,
    admin_proctoring,
    admin_invitations,
    admin_interviews,
    documents,
    reviews,
)
from api.views.developer import (
    auth as dev_auth,
    keys as dev_keys,
    usage as dev_usage,
    billing as dev_billing,
    webhooks as dev_webhooks,
    embed as dev_embed,
)

urlpatterns = [
    # ── Private Document Serving (auth or short-lived HMAC signed URL) ────────
    path('api/v1/documents/<str:doc_kind>/<str:record_id>', documents.serve_private_document, name='private-document-serve'),

    # ── Health Check ──────────────────────────────────────────────────────────
    path('health', recruiter_auth.health_check, name='health-check'),
    path('api/v1/dynamic-data', recruiter_auth.dynamic_data, name='dynamic-data'),

    # ── Recruiter Auth ─────────────────────────────────────────────────────────
    path('api/v1/auth/register', recruiter_auth.register, name='auth-register'),
    path('api/v1/auth/login', recruiter_auth.login, name='auth-login'),
    path('api/v1/auth/login-google', google_auth.recruiter_auth_google, name='auth-login-google'),
    path('api/v1/auth/login-github', github_auth.recruiter_auth_github, name='auth-login-github'),
    path('api/v1/auth/cross-login', recruiter_auth.cross_portal_login, name='auth-cross-login'),
    path('api/v1/auth/me', recruiter_auth.me, name='auth-me'),
    path('api/v1/auth/logout', recruiter_auth.logout, name='auth-logout'),
    path('api/v1/auth/change-password', recruiter_auth.change_password, name='auth-change-password'),
    path('api/v1/auth/update-profile', recruiter_auth.update_profile, name='auth-update-profile'),
    path('api/v1/auth/delete-account', recruiter_auth.delete_account, name='auth-delete-account'),
    
    # ── User Verification Endpoints ───────────────────────────────────────────
    path('api/v1/auth/verification/send-email-otp', verification.send_email_otp, name='verification-send-email-otp'),
    path('api/v1/auth/verification/verify-email-otp', verification.verify_email_otp, name='verification-verify-email-otp'),
    path('api/v1/auth/verification/send-phone-otp', verification.send_phone_otp, name='verification-send-phone-otp'),
    path('api/v1/auth/verification/verify-phone-otp', verification.verify_phone_otp, name='verification-verify-phone-otp'),
    path('api/v1/auth/upload-logo', recruiter_auth.upload_logo, name='auth-upload-logo'),
    path('api/v1/auth/notifications', recruiter_auth.get_recruiter_notifications, name='auth-notifications'),
    path('api/v1/auth/notifications/read-all', recruiter_auth.mark_all_recruiter_notifications_read, name='auth-notifications-read-all'),
    path('api/v1/auth/notifications/<str:notif_id>/read', recruiter_auth.mark_recruiter_notification_read, name='auth-notification-read'),
    path('api/v1/auth/forgot-password', password_reset.forgot_password_recruiter, name='auth-forgot-password'),
    path('api/v1/auth/reset-password', password_reset.reset_password_recruiter, name='auth-reset-password'),

    # Recruiter portal API-key management
    # Frontend calls: POST /auth/api-keys/generate, GET /auth/api-keys, DELETE /auth/api-keys/{id}
    path('api/v1/auth/api-keys/generate', recruiter_auth.generate_api_key, name='auth-api-keys-generate'),
    path('api/v1/auth/api-keys', recruiter_auth.get_api_keys, name='auth-get-api-keys'),
    path('api/v1/auth/api-keys/<str:key_id>', recruiter_auth.revoke_api_key, name='auth-revoke-api-key'),

    # ── API Key ↔ JWT Auth ─────────────────────────────────────────────────────
    path('api/v1/auth/generate-key', apikey_auth.generate_key_endpoint, name='auth-generate-key'),
    path('api/v1/auth/token-from-key', apikey_auth.token_from_key, name='auth-token-from-key'),
    path('api/v1/auth/verify', apikey_auth.verify_token, name='auth-verify-token'),

    # ── Sessions ───────────────────────────────────────────────────────────────
    # session_root handles both GET (list) and POST (create)
    path('api/v1/sessions', sessions.session_root, name='sessions-root'),
    path('api/v1/sessions/generate-jd', sessions.generate_jd, name='sessions-generate-jd'),
    path('api/v1/sessions/upload-question-paper', round_views.upload_question_paper, name='sessions-upload-question-paper'),
    # session_detail handles GET (retrieve), PATCH (update), DELETE (archive)
    path('api/v1/sessions/<str:session_id>', sessions.session_detail, name='sessions-detail'),
    path('api/v1/sessions/<str:session_id>/criteria', sessions.set_criteria, name='sessions-criteria'),
    path('api/v1/sessions/<str:session_id>/infer-skills', sessions.infer_skills, name='sessions-infer-skills'),
    # Frontend calls: POST /sessions/{id}/match-all
    path('api/v1/sessions/<str:session_id>/match-all', sessions.trigger_match_all, name='sessions-match-all'),

    # ── Candidates ─────────────────────────────────────────────────────────────
    path('api/v1/sessions/<str:session_id>/candidates',
         candidates.list_candidates, name='candidates-list'),
    path('api/v1/sessions/<str:session_id>/candidates/bulk-reject',
         candidates.bulk_reject, name='candidates-bulk-reject'),
    path('api/v1/sessions/<str:session_id>/candidate-clusters',
         candidates.candidate_clusters, name='candidates-clusters'),
    # Frontend: GET /candidates/{id} → get_candidate, DELETE /candidates/{id} → delete_candidate
    # Both handled in get_candidate view (dispatches by method)
    path('api/v1/sessions/<str:session_id>/candidates/<str:cand_id>',
         candidates.get_candidate, name='candidates-get'),
    path('api/v1/sessions/<str:session_id>/candidates/<str:cand_id>/action',
         candidates.candidate_action, name='candidates-action'),

    path('api/v1/candidates',
         candidates.list_candidates_no_session, name='candidates-list-no-session'),
    path('api/v1/candidates/<str:cand_id>',
         candidates.get_candidate_no_session, name='candidates-get-no-session'),

    # ── Chat ───────────────────────────────────────────────────────────────────
    path('api/v1/sessions/<str:session_id>/chat', chat.chat, name='chat'),
    # Frontend: GET /chat/history → get history, DELETE /chat/history → clear history
    # Both handled in get_chat_history view (dispatches by method)
    path('api/v1/sessions/<str:session_id>/chat/history', chat.get_chat_history, name='chat-history'),

    # ── Export ─────────────────────────────────────────────────────────────────
    # Frontend calls: /sessions/{id}/export/candidates and /sessions/{id}/export/report
    path('api/v1/sessions/<str:session_id>/export/candidates', export.export_candidates, name='export-candidates'),
    path('api/v1/sessions/<str:session_id>/export/report', export.export_report, name='export-report'),

    # ── Ingest / Upload ────────────────────────────────────────────────────────
    path('api/v1/ingest/upload', ingest.upload_resumes, name='ingest-upload'),
    path('api/v1/ingest/zip', ingest.upload_zip, name='ingest-zip'),
    path('api/v1/ingest/gmail/connect', ingest.gmail_connect, name='ingest-gmail-connect'),
    path('api/v1/ingest/gmail/sync', ingest.gmail_sync, name='ingest-gmail-sync'),
    path('api/v1/ingest/gmail', ingest.gmail_sync, name='ingest-gmail-sync-direct'),
    path('api/v1/ingest/gdrive/connect', ingest.gdrive_connect, name='ingest-gdrive-connect'),
    path('api/v1/ingest/gdrive/sync', ingest.gdrive_sync, name='ingest-gdrive-sync'),
    path('api/v1/ingest/drive', ingest.gdrive_sync, name='ingest-gdrive-sync-direct'),
    path('api/v1/ingest/google-form', ingest.google_form, name='ingest-google-form'),
    path('api/v1/ingest/ats-import', ingest.ats_import, name='ingest-ats-import'),
    path('api/v1/ingest/ats', ingest.ats_import, name='ingest-ats-import-direct'),
    path('api/v1/ingest/oauth/google/url', ingest.get_google_oauth_url, name='ingest-oauth-url'),
    path('api/v1/ingest/status/<str:job_id>', ingest.get_job_status, name='ingest-status'),

    # ── Developer Portal — Auth ────────────────────────────────────────────────
    path('api/developer/auth/register', dev_auth.register, name='dev-auth-register'),
    path('api/developer/auth/login', dev_auth.login, name='dev-auth-login'),
    path('api/developer/auth/login-google', google_auth.developer_auth_google, name='dev-auth-login-google'),
    path('api/developer/auth/login-github', github_auth.developer_auth_github, name='dev-auth-login-github'),
    path('api/developer/auth/me', dev_auth.get_me, name='dev-auth-me'),
    path('api/developer/auth/profile', dev_auth.patch_me, name='dev-auth-patch-me'),
    path('api/developer/auth/upload-avatar', dev_auth.upload_avatar, name='dev-auth-upload-avatar'),
    path('api/v1/developer/auth/upload-avatar', dev_auth.upload_avatar, name='dev-v1-auth-upload-avatar'),
    path('api/developer/auth/delete-account', dev_auth.delete_account, name='dev-auth-delete-account'),
    path('api/developer/auth/forgot-password', password_reset.forgot_password_developer, name='dev-auth-forgot-password'),
    path('api/developer/auth/reset-password', password_reset.reset_password_developer, name='dev-auth-reset-password'),

    # ── Developer Portal — API Keys ────────────────────────────────────────────
    path('api/developer/keys', dev_keys.keys_root, name='dev-keys-root'),
    path('api/developer/keys/generate', dev_keys.keys_root, name='dev-keys-generate'),
    path('api/developer/keys/<str:key_id>', dev_keys.key_operations, name='dev-keys-ops'),
    path('api/developer/keys/<str:key_id>/rotate', dev_keys.rotate_key, name='dev-keys-rotate'),
    path('api/developer/keys/<str:key_id>/usage', dev_keys.key_usage, name='dev-keys-usage'),

    # ── Developer Portal — Usage ───────────────────────────────────────────────
    path('api/developer/usage', dev_usage.usage_summary, name='dev-usage-summary'),
    path('api/developer/usage/summary', dev_usage.usage_summary, name='dev-usage-summary-alias'),
    path('api/developer/usage/timeline', dev_usage.usage_timeline, name='dev-usage-timeline'),
    path('api/developer/usage/endpoints', dev_usage.usage_endpoints, name='dev-usage-endpoints'),
    path('api/developer/usage/history', dev_usage.usage_history, name='dev-usage-history'),

    # ── Developer Portal — Billing ─────────────────────────────────────────────
    path('api/developer/billing/plans', dev_billing.get_plans, name='dev-billing-plans'),
    path('api/developer/billing/subscribe', dev_billing.subscribe, name='dev-billing-subscribe'),
    path('api/developer/billing/verify-payment', dev_billing.verify_payment, name='dev-billing-verify'),
    path('api/developer/billing/subscription', dev_billing.current_subscription, name='dev-billing-subscription'),
    path('api/developer/billing/current', dev_billing.current_subscription, name='dev-billing-current'),
    path('api/developer/billing/cancel', dev_billing.cancel_subscription, name='dev-billing-cancel'),

    # ── Recruiter Billing ──────────────────────────────────────────────────────
    path('api/v1/billing/plans', recruiter_billing.get_plans, name='recruiter-billing-plans'),
    path('api/v1/billing/subscribe', recruiter_billing.subscribe, name='recruiter-billing-subscribe'),
    path('api/v1/billing/verify-payment', recruiter_billing.verify_payment, name='recruiter-billing-verify'),
    path('api/v1/billing/subscription', recruiter_billing.current_subscription, name='recruiter-billing-subscription'),
    path('api/v1/billing/current', recruiter_billing.current_subscription, name='recruiter-billing-current'),
    path('api/v1/billing/cancel', recruiter_billing.cancel_subscription, name='recruiter-billing-cancel'),


    # ── Developer Portal — Webhooks ────────────────────────────────────────────
    path('api/developer/webhooks', dev_webhooks.webhooks_root, name='dev-webhooks-root'),
    path('api/developer/webhooks/<str:webhook_id>', dev_webhooks.webhook_operations, name='dev-webhooks-ops'),
    path('api/developer/webhooks/<str:webhook_id>/test', dev_webhooks.test_webhook, name='dev-webhooks-test'),
    path('api/developer/webhooks/<str:webhook_id>/test-ping', dev_webhooks.test_webhook, name='dev-webhooks-test-ping'),
    path('api/developer/webhooks/<str:webhook_id>/logs', dev_webhooks.webhook_logs, name='dev-webhooks-logs'),

    # ── Developer Portal — Embed ───────────────────────────────────────────────
    path('api/developer/embed/tokens', dev_embed.tokens_root, name='dev-embed-tokens'),
    path('api/developer/embed/tokens/<str:token_id>', dev_embed.revoke_embed_token, name='dev-embed-revoke-direct'),
    path('api/developer/embed/tokens/<str:token_id>/revoke', dev_embed.revoke_embed_token, name='dev-embed-revoke'),
    path('api/developer/embed/validate', dev_embed.validate_embed_token, name='dev-embed-validate'),

    # ── Public Job Seeker Portal ───────────────────────────────────────────────
    path('api/v1/public/jobs', jobs.list_public_jobs, name='public-jobs-list'),
    path('api/v1/public/jobs/<str:session_id>', jobs.get_public_job, name='public-jobs-detail'),
    path('api/v1/public/jobs/<str:session_id>/apply', jobs.apply_public_job, name='public-jobs-apply'),

    # ── Reviews & Testimonials ────────────────────────────────────────────────
    path('api/v1/public/platform-stats', reviews.public_platform_stats, name='public-platform-stats'),
    path('api/v1/public/reviews', reviews.public_list_reviews, name='public-reviews-list'),
    path('api/v1/public/companies/<str:company_id>/reviews', reviews.public_company_reviews, name='public-company-reviews'),
    path('api/v1/public/seekers/<str:seeker_id>', reviews.public_seeker_profile, name='public-seeker-profile'),
    path('api/v1/public/developers/<str:dev_id>', reviews.public_developer_profile, name='public-developer-profile'),
    path('api/v1/reviews/<str:review_id>/reply', reviews.reply_to_review, name='reviews-reply'),
    path('api/v1/seeker/reviews', reviews.seeker_reviews_root, name='seeker-reviews-root'),
    path('api/v1/seeker/reviews/mine', reviews.seeker_my_reviews, name='seeker-reviews-mine'),
    path('api/v1/seeker/reviews/<str:review_id>', reviews.seeker_review_detail, name='seeker-reviews-detail'),
    path('api/v1/developer/reviews', reviews.developer_reviews_root, name='dev-reviews-root'),
    path('api/v1/developer/reviews/<str:review_id>', reviews.developer_review_detail, name='dev-reviews-detail'),
    path('api/v1/recruiter/reviews', reviews.recruiter_reviews_root, name='recruiter-reviews-root'),
    path('api/v1/recruiter/reviews/<str:review_id>', reviews.recruiter_review_detail, name='recruiter-reviews-detail'),
    path('api/v1/recruiter/company-reviews/<str:review_id>', reviews.company_manage_review, name='company-manage-review'),

    # ── Parse / Match / Chat (API-key gated) ─────────────────────────────────
    path('api/v1/parse', parse.parse_resume, name='api-parse'),
    path('api/v1/match', parse.global_match, name='api-global-match'),
    path('api/v1/chat', parse.global_chat, name='api-global-chat'),

    # ── Job Seeker Auth ────────────────────────────────────────────────────────
    path('api/v1/seeker/auth/register', seeker_auth.register, name='seeker-auth-register'),
    path('api/v1/seeker/auth/login', seeker_auth.login, name='seeker-auth-login'),
    path('api/v1/seeker/auth/login-google', google_auth.seeker_auth_google, name='seeker-auth-login-google'),
    path('api/v1/seeker/auth/login-github', github_auth.seeker_auth_github, name='seeker-auth-login-github'),
    path('api/v1/seeker/auth/me', seeker_auth.me, name='seeker-auth-me'),
    path('api/v1/seeker/auth/profile', seeker_auth.update_profile, name='seeker-auth-profile'),
    path('api/v1/seeker/auth/upload-avatar', seeker_auth.upload_avatar, name='seeker-auth-upload-avatar'),
    path('api/v1/seeker/auth/delete-account', seeker_auth.delete_account, name='seeker-auth-delete-account'),
    path('api/v1/seeker/auth/forgot-password', password_reset.forgot_password_seeker, name='seeker-auth-forgot-password'),
    path('api/v1/seeker/auth/reset-password', password_reset.reset_password_seeker, name='seeker-auth-reset-password'),

    # ── Job Seeker Resume ──────────────────────────────────────────────────────
    path('api/v1/seeker/resume', seeker_resume.get_resume, name='seeker-resume-get'),
    path('api/v1/seeker/resume/upload', seeker_resume.upload_resume, name='seeker-resume-upload'),
    path('api/v1/seeker/resume/enhance', seeker_resume.enhance_resume, name='seeker-resume-enhance'),
    path('api/v1/seeker/resume/download', seeker_resume.download_enhanced_resume_file, name='seeker-resume-download'),
    path('api/v1/seeker/resume/check-ats', seeker_resume.check_ats_score, name='seeker-resume-check-ats'),

    # ── Job Seeker Jobs & Applications ─────────────────────────────────────────
    path('api/v1/seeker/jobs', seeker_jobs.list_jobs, name='seeker-jobs-list'),
    path('api/v1/seeker/jobs/saved', seeker_jobs.get_saved_jobs, name='seeker-jobs-saved'),
    path('api/v1/seeker/jobs/generate-cover-letter', seeker_jobs.generate_cover_letter, name='seeker-generate-cover-letter'),
    path('api/v1/seeker/jobs/<str:session_id>', seeker_jobs.job_detail, name='seeker-jobs-detail'),
    path('api/v1/seeker/jobs/<str:session_id>/save', seeker_jobs.save_job, name='seeker-jobs-save'),
    path('api/v1/seeker/jobs/<str:session_id>/apply', seeker_jobs.apply_job, name='seeker-jobs-apply'),
    path('api/v1/seeker/applications', seeker_jobs.my_applications, name='seeker-applications'),
    path('api/v1/seeker/applications/<str:app_id>', seeker_jobs.application_detail, name='seeker-application-detail'),
    path('api/v1/seeker/applications/<str:app_id>/timeline', seeker_jobs.application_timeline, name='seeker-application-timeline'),
    path('api/v1/seeker/applications/<str:app_id>/rounds/<str:round_id>/launch', seeker_jobs.launch_assessment, name='seeker-application-round-launch'),
    path('api/v1/seeker/applications/<str:app_id>/accept', seeker_jobs.accept_offer, name='seeker-applications-accept'),

    # ── Job Seeker Notifications ───────────────────────────────────────────────
    path('api/v1/seeker/notifications', seeker_jobs.get_notifications, name='seeker-notifications'),
    path('api/v1/seeker/notifications/read-all', seeker_jobs.mark_all_notifications_read, name='seeker-notifications-read-all'),
    path('api/v1/seeker/notifications/<str:notif_id>/read', seeker_jobs.mark_notification_read, name='seeker-notification-read'),

    # ── Public Companies & Health ──────────────────────────────────────────────
    path('health', companies.health_check, name='api-health'),
    path('api/v1/health', companies.health_check, name='api-v1-health'),
    path('api/v1/public/companies', companies.public_list_companies, name='public-companies-list'),
    path('api/v1/public/companies/<str:company_id>', companies.public_get_company, name='public-companies-detail'),
    path('api/v1/public/companies/<str:company_id>/reviews', reviews.public_company_reviews, name='public-company-reviews'),
    path('api/v1/public/market-trends', companies.public_market_trends, name='public-market-trends'),
    path('api/v1/public/parse-resume', parse.public_parse_resume, name='public-parse-resume'),
    path('api/v1/public/reviews', reviews.public_list_reviews, name='public-reviews-list'),
    path('api/v1/public/seekers/<str:seeker_id>/profile', reviews.public_seeker_profile, name='public-seeker-profile'),

    # ── Job Seeker Companies ──────────────────────────────────────────────────
    path('api/v1/seeker/companies', companies.seeker_list_companies, name='seeker-companies-list'),
    path('api/v1/seeker/companies/following', companies.seeker_following_companies, name='seeker-companies-following'),
    path('api/v1/seeker/companies/<str:company_id>', companies.seeker_get_company, name='seeker-companies-detail'),
    path('api/v1/seeker/companies/<str:company_id>/follow', companies.seeker_follow_company, name='seeker-companies-follow'),

    # ── Seeker Resume Builder Additions ───────────────────────────────────────
    path('api/agents/ats-check', seeker_resume_builder.ats_check, name='seeker-ats-check'),
    path('api/v1/seeker/resume/drafts', seeker_resume_builder.manage_drafts, name='seeker-drafts-root'),
    path('api/v1/seeker/resume/drafts/optimize', seeker_resume_builder.optimize_resume_draft, name='seeker-draft-optimize'),
    path('api/v1/seeker/resume/drafts/enhance', seeker_resume_builder.enhance_resume_draft, name='seeker-resume-draft-enhance'),
    path('api/v1/seeker/resume/drafts/import-file', seeker_resume_builder.import_file_draft, name='seeker-draft-import-file'),
    path('api/v1/seeker/resume/drafts/<str:draft_id>', seeker_resume_builder.draft_detail, name='seeker-drafts-detail'),
    path('api/v1/seeker/resume/drafts/<str:draft_id>/activate', seeker_resume_builder.activate_draft, name='seeker-draft-activate'),
    path('api/v1/seeker/resume/drafts/<str:draft_id>/export-pdf', seeker_resume_builder.export_draft_pdf, name='seeker-draft-export-pdf'),
    path('api/v1/seeker/resume/drafts/<str:draft_id>/versions', seeker_resume_builder.manage_versions, name='seeker-draft-versions-root'),
    path('api/v1/seeker/resume/drafts/<str:draft_id>/versions/<str:version_id>/restore', seeker_resume_builder.restore_version, name='seeker-draft-version-restore'),
    path('api/v1/seeker/resume/recommend-templates', seeker_resume_builder.recommend_templates, name='seeker-recommend-templates'),
    path('api/debug/project-relevance', seeker_resume_builder.debug_project_relevance, name='debug-project-relevance'),

    # ── Seeker Billing ─────────────────────────────────────────────────────────
    path('api/v1/seeker/billing/plans', seeker_billing.get_plans, name='seeker-billing-plans'),
    path('api/v1/seeker/billing/subscribe', seeker_billing.subscribe, name='seeker-billing-subscribe'),
    path('api/v1/seeker/billing/verify-payment', seeker_billing.verify_payment, name='seeker-billing-verify'),
    path('api/v1/seeker/billing/current', seeker_billing.current_subscription, name='seeker-billing-current'),
    path('api/v1/seeker/billing/cancel', seeker_billing.cancel_subscription, name='seeker-billing-cancel'),

    # ── Reviews & Testimonials ──────────────────────────────────────────────────
    path('api/v1/seeker/reviews', reviews.seeker_reviews_root, name='seeker-reviews-root'),
    path('api/v1/seeker/reviews/my', reviews.seeker_my_reviews, name='seeker-my-reviews'),
    path('api/v1/seeker/reviews/<str:review_id>', reviews.seeker_review_detail, name='seeker-review-detail'),
    path('api/v1/developer/reviews', reviews.developer_reviews_root, name='developer-reviews-root'),
    path('api/v1/developer/reviews/<str:review_id>', reviews.developer_review_detail, name='developer-review-detail'),
    path('api/v1/recruiter/reviews', reviews.recruiter_reviews_root, name='recruiter-reviews-root'),
    path('api/v1/recruiter/reviews/<str:review_id>', reviews.recruiter_review_detail, name='recruiter-review-detail'),

    # ── Assessment Rounds ──
    # Company side
    path('api/v1/sessions/<str:session_id>/recommend-rounds', round_views.recommend_rounds),
    path('api/v1/sessions/<str:session_id>/rounds', round_views.create_session_rounds),
    path('api/v1/sessions/<str:session_id>/get-rounds', round_views.get_session_rounds),
    path('api/v1/sessions/<str:session_id>/applicant-results', round_views.get_applicant_results),
    path('api/v1/sessions/<str:session_id>/rounds/<str:round_id>/generate-questions', round_views.generate_interview_questions),
    path('api/v1/sessions/<str:session_id>/generate-test-links', round_views.generate_test_links),
    path('api/v1/sessions/upload-question-paper', round_views.upload_question_paper),

    # Candidate side
    path('api/v1/test/validate-token', round_views.validate_test_token),
    path('api/v1/test/mcq-questions', round_views.get_mcq_questions),
    path('api/v1/test/submit-mcq', round_views.submit_mcq),
    path('api/v1/test/coding-problems', round_views.get_coding_problems),
    path('api/v1/test/run-code', round_views.run_code),
    path('api/v1/test/submit-coding', round_views.submit_coding),
    path('api/v1/test/interview-questions', round_views.get_interview_questions),
    path('api/v1/test/submit-interview-answer', round_views.submit_interview_answer),
    path('api/v1/test/finalize-interview', round_views.finalize_interview),
    path('api/v1/test/transcribe-audio', round_views.transcribe_audio),
    path('api/v1/test/proctoring-flag', round_views.save_proctoring_flag),
    path('api/v1/test/proctoring/consent', proctoring.record_proctoring_consent, name='test-proctoring-consent'),
    path('api/v1/test/proctoring/location', proctoring.submit_proctoring_location, name='test-proctoring-location'),
    path('api/v1/test/proctoring/session/init', proctoring.init_proctoring_session, name='test-proctoring-session-init'),
    path('api/v1/test/proctoring/session/start', proctoring.start_proctoring_session, name='test-proctoring-session-start'),
    path('api/v1/test/proctoring/chunks', proctoring.upload_proctoring_chunk, name='test-proctoring-chunks'),
    path('api/v1/test/proctoring/location/samples', proctoring.submit_proctoring_location_sample, name='test-proctoring-location-samples'),
    path('api/v1/test/proctoring/events', proctoring.record_proctoring_event, name='test-proctoring-events'),
    path('api/v1/test/proctoring/session/complete', proctoring.complete_proctoring_session, name='test-proctoring-session-complete'),
    path('api/v1/test/proctoring/session/status', proctoring.get_proctoring_session_status, name='test-proctoring-session-status'),
    path('api/v1/test/mock-submit', round_views.mock_submit),
    path('api/v1/test/mock-switch-round', round_views.mock_switch_round),

    # Seeker Mock Practice Portal
    path('api/v1/seeker/mock-interview/create', round_views.create_mock_attempt),
    path('api/v1/seeker/mock-interview/run-code', round_views.seeker_mock_run_code),
    path('api/v1/seeker/mock-interview/list', round_views.list_mock_attempts),
    path('api/v1/seeker/mock-interview/<str:attempt_id>', round_views.get_mock_attempt),
    path('api/v1/seeker/mock-interview/<str:attempt_id>/progress', round_views.save_mock_progress),
    path('api/v1/seeker/mock-interview/<str:attempt_id>/submit', round_views.submit_mock_attempt),
    path('api/v1/seeker/mock-interview/transcribe-audio', round_views.seeker_transcribe_audio),

    # ── Machine Learning (scikit-learn) endpoints ─────────────────────────────
    path('api/v1/seeker/predict-salary', ml_views.predict_salary_view, name='seeker-predict-salary'),
    path('api/v1/seeker/recommendations', ml_views.recommend_jobs_view, name='seeker-recommendations'),
    path('api/v1/seeker/ats-score', ml_views.ats_score_view, name='seeker-ats-score'),
    path('api/v1/recruiter/cluster-skills', ml_views.cluster_skills_view, name='recruiter-cluster-skills'),

    # ── Developer Embed SDK & Widget Tokens ────────────────────────────────────
    path('embed.js', dev_embed.serve_embed_js, name='dev-embed-js-root'),
    path('api/v1/embed.js', dev_embed.serve_embed_js, name='dev-embed-js'),
    path('api/v1/developer/embed/tokens', dev_embed.tokens_root, name='dev-embed-tokens-root'),
    path('api/v1/developer/embed/tokens/<str:token_id>/revoke', dev_embed.revoke_embed_token, name='dev-embed-tokens-revoke'),
    path('api/v1/developer/embed/validate', dev_embed.validate_embed_token, name='dev-embed-validate'),

    # ── Admin Panel & Support Tickets ──────────────────────────────────────────
    path('api/v1/admin/auth/login', admin_views.admin_login, name='admin-auth-login'),
    path('api/v1/admin/dashboard', admin_views.admin_dashboard, name='admin-dashboard'),
    path('api/v1/admin/users/ban', admin_views.ban_unban_user, name='admin-users-ban'),
    path('api/v1/admin/tickets/resolve', admin_views.resolve_support_ticket, name='admin-tickets-resolve'),
    path('api/v1/admin/tickets/reply', admin_views.admin_ticket_reply, name='admin-ticket-reply'),
    path('api/v1/admin/tickets/unban', admin_views.admin_unban_from_ticket, name='admin-ticket-unban'),
    path('api/v1/admin/llm-status', admin_views.admin_llm_status, name='admin-llm-status'),
    path('api/v1/admin/sessions', admin_views.admin_session_root, name='admin-sessions-list'),
    path('api/v1/admin/sessions/<str:session_id>', admin_views.admin_session_detail, name='admin-session-detail'),
    path('api/v1/admin/sessions/<str:session_id>/rounds', admin_views.admin_session_rounds, name='admin-session-rounds'),
    path('api/v1/admin/audit-logs', admin_views.admin_audit_logs, name='admin-audit-logs'),
    path('api/v1/admin/groq-keys', admin_views.admin_groq_keys, name='admin-groq-keys'),
    path('api/v1/admin/gemini-projects', admin_views.admin_toggle_gemini_project, name='admin-gemini-projects'),
    path('api/v1/admin/agent-config', admin_views.admin_update_agent_config, name='admin-agent-config'),

    # ── Admin Recruitment Mail Studio (Phase 1) ───────────────────────────────
    path('api/v1/admin/recruitment/templates', admin_mail_studio.recruitment_templates_root, name='admin-recruitment-templates'),
    path('api/v1/admin/recruitment/templates/<str:slug>', admin_mail_studio.recruitment_template_detail, name='admin-recruitment-template-detail'),
    path('api/v1/admin/recruitment/templates/<str:slug>/reset', admin_mail_studio.recruitment_template_reset, name='admin-recruitment-template-reset'),
    path('api/v1/admin/recruitment/mail/preview', admin_mail_studio.recruitment_mail_preview, name='admin-recruitment-mail-preview'),
    path('api/v1/admin/recruitment/mail/send-test', admin_mail_studio.recruitment_mail_send_test, name='admin-recruitment-mail-send-test'),
    path('api/v1/admin/recruitment/mail/send', admin_mail_studio.recruitment_mail_send, name='admin-recruitment-mail-send'),
    path('api/v1/admin/recruitment/mail/history', admin_mail_studio.recruitment_mail_history, name='admin-recruitment-mail-history'),
    path('api/v1/admin/recruitment/mail/history/<str:log_id>/reconcile', admin_mail_studio.recruitment_mail_reconcile, name='admin-recruitment-mail-reconcile'),
    path('api/v1/admin/recruitment/storage-status', admin_mail_studio.recruitment_storage_status, name='admin-recruitment-storage-status'),

    # ── Admin Recruitment Pipeline (Phase 2) ──────────────────────────────────
    path('api/v1/admin/recruitment/pipeline/meta', admin_pipeline.pipeline_meta, name='admin-pipeline-meta'),
    path('api/v1/admin/recruitment/pipeline/candidates', admin_pipeline.pipeline_candidates_root, name='admin-pipeline-candidates'),
    path('api/v1/admin/recruitment/pipeline/candidates/check-duplicates', admin_pipeline.pipeline_check_duplicates, name='admin-pipeline-check-duplicates'),
    path('api/v1/admin/recruitment/pipeline/candidates/merge', admin_pipeline.pipeline_merge_candidates, name='admin-pipeline-merge-candidates'),
    path('api/v1/admin/recruitment/pipeline/candidates/<str:cand_id>', admin_pipeline.pipeline_candidate_detail, name='admin-pipeline-candidate-detail'),
    path('api/v1/admin/recruitment/pipeline/candidates/<str:cand_id>/transition', admin_pipeline.pipeline_candidate_transition, name='admin-pipeline-candidate-transition'),
    path('api/v1/admin/recruitment/pipeline/candidates/<str:cand_id>/decision', admin_pipeline.pipeline_candidate_decision, name='admin-pipeline-candidate-decision'),
    path('api/v1/admin/recruitment/pipeline/candidates/<str:cand_id>/history', admin_pipeline.pipeline_candidate_history, name='admin-pipeline-candidate-history'),
    path('api/v1/admin/recruitment/pipeline/candidates/<str:cand_id>/assign', admin_pipeline.pipeline_candidate_assign, name='admin-pipeline-candidate-assign'),
    path('api/v1/admin/recruitment/pipeline/candidates/<str:cand_id>/notes', admin_pipeline.pipeline_candidate_notes, name='admin-pipeline-candidate-notes'),

    # ── Admin Assessment Invitations (Phase 3L) ───────────────────────────────
    path('api/v1/admin/recruitment/invitations', admin_invitations.admin_invitations_root, name='admin-invitations-root'),
    path('api/v1/admin/recruitment/invitations/bulk', admin_invitations.admin_invitations_bulk, name='admin-invitations-bulk'),
    path('api/v1/admin/recruitment/invitations/<str:attempt_id>/resend', admin_invitations.admin_invitation_resend, name='admin-invitation-resend'),
    path('api/v1/admin/recruitment/invitations/<str:attempt_id>/revoke', admin_invitations.admin_invitation_revoke, name='admin-invitation-revoke'),

    # ── Admin Human Interview Scheduling & Feedback (Phase 3L) ────────────────
    path('api/v1/admin/recruitment/interviews', admin_interviews.admin_interviews_root, name='admin-interviews-root'),
    path('api/v1/admin/recruitment/interviews/<str:interview_id>', admin_interviews.admin_interview_detail, name='admin-interview-detail'),
    path('api/v1/admin/recruitment/interviews/<str:interview_id>/reschedule', admin_interviews.admin_interview_reschedule, name='admin-interview-reschedule'),
    path('api/v1/admin/recruitment/interviews/<str:interview_id>/cancel', admin_interviews.admin_interview_cancel, name='admin-interview-cancel'),
    path('api/v1/admin/recruitment/interviews/<str:interview_id>/feedback', admin_interviews.admin_interview_feedback, name='admin-interview-feedback'),

    # ── Admin Assessment Reviews & Result Release (Phase 3B) ──────────────────
    path('api/v1/admin/recruitment/reviews', admin_reviews.reviews_list, name='admin-reviews-list'),
    path('api/v1/admin/recruitment/reviews/<str:attempt_id>', admin_reviews.review_detail, name='admin-review-detail'),
    path('api/v1/admin/recruitment/reviews/<str:attempt_id>/verify-coding', admin_reviews.review_verify_coding, name='admin-review-verify-coding'),
    path('api/v1/admin/recruitment/reviews/<str:attempt_id>/mark-evaluated', admin_reviews.review_mark_evaluated, name='admin-review-mark-evaluated'),
    path('api/v1/admin/recruitment/reviews/<str:attempt_id>/approve-release', admin_reviews.review_approve_release, name='admin-review-approve-release'),
    path('api/v1/admin/recruitment/reviews/<str:attempt_id>/reject-release', admin_reviews.review_reject_release, name='admin-review-reject-release'),
    path('api/v1/admin/recruitment/reviews/<str:attempt_id>/send-email', admin_reviews.review_send_email, name='admin-review-send-email'),
    path('api/v1/admin/recruitment/reviews/<str:attempt_id>/reconcile-email', admin_reviews.review_reconcile_email, name='admin-review-reconcile-email'),
    path('api/v1/admin/recruitment/reviews/<str:attempt_id>/history', admin_reviews.review_history, name='admin-review-history'),

    # ── Admin Continuous Proctoring Evidence Review (Phase 3K) ────────────────
    path('api/v1/admin/recruitment/proctoring/overview', admin_proctoring.get_recruitment_overview, name='admin-proctoring-overview'),
    path('api/v1/admin/recruitment/proctoring/sessions', admin_proctoring.list_proctoring_sessions, name='admin-proctoring-sessions'),
    path('api/v1/admin/recruitment/proctoring/sessions/<str:attempt_id>', admin_proctoring.get_proctoring_session_detail, name='admin-proctoring-session-detail'),
    path('api/v1/admin/recruitment/proctoring/sessions/<str:attempt_id>/video', admin_proctoring.get_video_evidence, name='admin-proctoring-video'),
    path('api/v1/admin/recruitment/proctoring/sessions/<str:attempt_id>/audio', admin_proctoring.get_audio_evidence, name='admin-proctoring-audio'),
    path('api/v1/admin/recruitment/proctoring/sessions/<str:attempt_id>/location', admin_proctoring.get_location_evidence, name='admin-proctoring-location'),
    path('api/v1/admin/recruitment/proctoring/sessions/<str:attempt_id>/timeline', admin_proctoring.get_proctoring_timeline, name='admin-proctoring-timeline'),
    path('api/v1/admin/recruitment/proctoring/sessions/<str:attempt_id>/review', admin_proctoring.submit_proctoring_review, name='admin-proctoring-review'),
    path('api/v1/admin/recruitment/proctoring/evidence/<str:chunk_id>', admin_proctoring.stream_proctoring_evidence, name='admin-proctoring-evidence-stream'),
    path('api/v1/admin/recruitment/proctoring/events/<str:event_id>/acknowledge', admin_proctoring.acknowledge_proctoring_event, name='admin-proctoring-event-acknowledge'),

    path('api/v1/support/ticket', admin_views.create_support_ticket, name='support-ticket-create'),
    path('api/v1/support/lookup', admin_views.public_ticket_lookup, name='support-ticket-lookup'),
    path('api/v1/support/ticket/<str:ticket_id>/reply', admin_views.public_ticket_reply, name='support-ticket-reply'),
]

