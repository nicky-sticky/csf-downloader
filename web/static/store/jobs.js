/**
 * CSF Jobs & Task Execution Store
 * Manages background Celery/local operations, job history, and cancellations.
 */

export function createJobsStore(Alpine, showToast) {
    return {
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
                    const actionLabel = String(action || "job").replace(/[_-]+/g, " ");
                    if (res.status === 409) {
                        showToast(detail || "Another job is already running", "error");
                        return;
                    }
                    showToast(detail || `Couldn't start ${actionLabel} (${res.status})`, "error");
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
                }
                return job;
            } catch (err) {
                console.error(err);
                const actionLabel = String(action || "job").replace(/[_-]+/g, " ");
                showToast(`Couldn't start ${actionLabel}`, "error");
            }
        }
    };
}
