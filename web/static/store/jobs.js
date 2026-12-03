/**
 * CSF Jobs & Task Execution Store
 * Manages background Celery/local operations, job history, and cancellations.
 */

export function createJobsStore(Alpine, showToast) {
    return {
        jobs: [],
        activeJobId: null,

        async fetchJobs(apiUrl, headers) {
            try {
                const res = await fetch(`${apiUrl}/api/v1/jobs?limit=100`, { headers });
                if (res.ok) {
                    const data = await res.json();
                    this.jobs = Array.isArray(data?.items) ? data.items : [];
                }
            } catch (err) {
                console.error('Jobs fetch failed', err);
            }
        },

        async triggerTask(action, appId = null, force = false, buildId = null, { apiUrl, headers, onScan, cleanAfter, purgeAfter, clean, prune } = {}) {
            try {
                const body = {
                    ...(appId ? { app_id: appId } : {}),
                    ...(buildId ? { build_id: buildId } : {}),
                    ...(force ? { force } : {}),
                    ...(clean !== undefined && clean !== null ? { clean } : {}),
                    ...(prune !== undefined && prune !== null ? { prune } : {}),
                    ...(cleanAfter !== undefined && cleanAfter !== null ? { clean_after: cleanAfter } : {}),
                    ...(purgeAfter !== undefined && purgeAfter !== null ? { purge_after: purgeAfter } : {}),
                };
                const endpoint = action === 'scan'
                    ? `${apiUrl}/api/v1/collection/scan`
                    : `${apiUrl}/api/v1/operations/${encodeURIComponent(action)}`;

                const res = await fetch(endpoint, {
                    method: 'POST',
                    headers,
                    body: JSON.stringify(body),
                });

                if (!res.ok) {
                    const err = await res.json().catch(() => ({}));
                    const detail = err?.error?.message
                        || (typeof err?.detail === "string" && err.detail ? err.detail : null)
                        || err?.message;
                    if (res.status === 409) {
                        showToast(detail || "A conflicting job is already running", "error");
                        return;
                    }
                    showToast(detail || `Failed to start job '${action}' (HTTP ${res.status})`, "error");
                    return;
                }
                const job = await res.json();

                if (action === 'scan') {
                    if (onScan) await onScan();
                } else if (job && job.id) {
                    const event = new CustomEvent("jobStarted", {
                        detail: { job_id: job.id, command: job.command, job }
                    });
                    document.body.dispatchEvent(event);
                    await this.fetchJobs(apiUrl, headers);
                }
                return job;
            } catch (err) {
                console.error(err);
                showToast(`Failed to start job '${action}'`, "error");
            }
        },

        async clearJobLog(onlyCompleted = false, { apiUrl, headers } = {}) {
            const msg = onlyCompleted
                ? 'Clear all completed and failed tasks from history?'
                : 'Permanently delete ALL job history?';
            if (!confirm(msg)) return;
            try {
                const res = await fetch(`${apiUrl}/api/v1/jobs?only_completed=${Boolean(onlyCompleted)}`, {
                    method: 'DELETE',
                    headers,
                });
                if (res.ok) {
                    await this.fetchJobs(apiUrl, headers);
                    showToast("Job log cleared", "info");
                } else {
                    const errData = await res.json().catch(() => ({}));
                    showToast(errData?.error?.message || "Failed to clear job log", "error");
                }
            } catch {
                showToast('Failed to clear job log', "error");
            }
        },

        async cancelJob(jobId, { apiUrl, headers } = {}) {
            if (!confirm(`Cancel background task [${jobId}]?`)) return;
            try {
                const res = await fetch(`${apiUrl}/api/v1/jobs/${encodeURIComponent(jobId)}/cancel`, {
                    method: 'POST',
                    headers,
                });
                if (res.ok) {
                    await this.fetchJobs(apiUrl, headers);
                    showToast("Job cancellation requested", "info");
                } else {
                    const errData = await res.json().catch(() => ({}));
                    showToast(errData?.error?.message || "Failed to cancel job", "error");
                }
            } catch {
                showToast('Failed to cancel job', "error");
            }
        }
    };
}
