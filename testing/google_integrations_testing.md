# How to Test & Explain Google Integrations (Gmail, Drive, Forms)

This guide explains how to demonstrate and verify the **Gmail**, **Google Drive**, and **Google Forms** resume synchronization pipelines in **Between**.

---

## 1. Gmail Resume Sync

### How to Demonstrate
1. **Prepare a Test Email:**
   * Send an email with 1–2 candidate PDF/DOCX resumes attached to the connected Gmail account.
   * Use keywords such as `"Resume"`, `"CV"`, or `"Job Application"` in the subject/body.
2. **Connect & Sync:**
   * Open **Recruiter Dashboard -> Session Workspace (`/dashboard/sessions/:id`) -> Upload Resumes**.
   * Click **Connect Gmail** (Google OAuth 2.0) and complete authorization.
   * Click **Sync Gmail** (`POST /api/v1/ingest/gmail/sync`).
3. **Verify the Output:**
   * UI polls `GET /api/v1/ingest/status/<job_id>` while Celery imports attachments.
   * Parsed candidates appear in the session candidate pipeline.

### Behind the Scenes
* **OAuth Credentials:** Stored on the company/session configuration (`gmail_tokens`).
* **Celery Task (`sync_gmail_resumes` in `backend/workers/celery_worker.py`):** Queries unread Gmail messages matching resume attachments, downloads file bytes, runs `ResumeParsingAgent` + skill normalization, and persists `Candidate` records.

---

## 2. Google Drive Resume Sync

### How to Demonstrate
1. **Prepare a Drive Folder:**
   * Upload sample PDF/DOCX resumes into a Google Drive folder and copy its folder URL (`https://drive.google.com/drive/folders/<folder_id>`).
2. **Connect & Sync:**
   * In the **Google Drive** tab of Session Upload, paste the folder URL or Folder ID and click **Sync Google Drive** (`POST /api/v1/ingest/gdrive/sync`).
3. **Verify the Output:**
   * Parsed candidates populate into the active hiring session after `IngestJob` completes.

### Behind the Scenes
* **Celery Task (`sync_gdrive_resumes`):** Parses the Folder ID, lists PDF/DOCX files via Google Drive API, downloads bytes cleanly without persistent local storage assumptions, and runs the multi-agent parsing + matching pipeline.

---

## 3. Google Form Resume Sync

### How to Demonstrate
1. **Prepare a Google Form:**
   * Create a form with Name, Email, and a File Upload question for resumes; submit a test response.
2. **Sync in Dashboard:**
   * Select the **Google Form** option (`POST /api/v1/ingest/google-form`), enter the Form URL/ID, and click **Sync Responses**.
3. **Verify the Output:**
   * Submitted respondent details and uploaded resume files are parsed into candidates inside the active session.

### Behind the Scenes
* **Celery Task (`sync_google_form_resumes`):** Reads form responses, extracts Drive file IDs attached to file-upload answers, downloads bytes, and creates structured `Candidate` entries.

---

## Summary Sequence Diagram

```mermaid
sequenceDiagram
    actor Recruiter
    participant FE as React Frontend
    participant DJ as Django Backend
    participant Redis as Redis Queue
    participant Worker as Celery Worker
    participant Google as Google APIs (Gmail / Drive / Forms)

    Recruiter->>FE: Click Sync (Gmail / Drive / Form)
    FE->>DJ: POST /api/v1/ingest/gmail/sync {session_id}
    Note over DJ: Create IngestJob (status: pending)
    DJ->>Redis: Enqueue sync_gmail_resumes.delay()
    DJ-->>FE: Return job_id (202 Accepted)

    Worker->>Redis: Pick up sync job
    Worker->>Google: Fetch matching files via OAuth credentials
    Google-->>Worker: Return resume file bytes

    loop For each resume
        Worker->>Worker: Parse resume text & extract skills
        Worker->>Worker: Normalize skills & save Candidate to PostgreSQL
    end

    Note over Worker: Mark IngestJob completed
    FE->>DJ: Poll GET /api/v1/ingest/status/{job_id}
    DJ-->>FE: Job completed
    FE-->>Recruiter: Refresh session candidates list
```
