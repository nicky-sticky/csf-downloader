"use strict";

(() => {
    let consoleInstance = null;
    let drawerEl = null;

    const getStore = () => window.Alpine?.store("csf") || null;

    const applyOpenDrawerClasses = () => {
        drawerEl = drawerEl || document.getElementById("terminal-drawer");
        if (!drawerEl) return;
        drawerEl.classList.remove("translate-y-full", "pointer-events-none");
    };

    const applyCloseDrawerClasses = () => {
        drawerEl = drawerEl || document.getElementById("terminal-drawer");
        if (!drawerEl) return;
        drawerEl.classList.add("translate-y-full", "pointer-events-none");
    };

    const openDrawer = () => {
        if (consoleInstance) {
            consoleInstance.openDrawer();
        } else {
            applyOpenDrawerClasses();
        }
    };

    const closeDrawer = () => {
        if (consoleInstance) {
            consoleInstance.closeDrawer();
        } else {
            applyCloseDrawerClasses();
        }
    };

    const toggleDrawer = () => {
        drawerEl = drawerEl || document.getElementById("terminal-drawer");
        if (!drawerEl) return;
        if (drawerEl.classList.contains("translate-y-full")) {
            openDrawer();
        } else {
            closeDrawer();
        }
    };

    const cancelActiveJob = () => {
        const activeId = consoleInstance?.getActiveJobId();
        if (activeId) {
            consoleInstance.cancelJob(activeId);
        }
    };

    const handleJobApiResponse = (data) => {
        if (!data || !data.id || !consoleInstance) return;
        const jobMeta = {
            command: data.command,
            title: data.title,
            category: data.category,
            status: data.status,
            created_at: data.created_at,
        };
        if (data.deduplicated) {
            consoleInstance.registerStartedJob(data.id, jobMeta, { openDrawer: true });
            if (typeof window.showToast === "function") {
                window.showToast("Equivalent job already queued or active", "info");
            }
            return;
        }
        if (data.status === "pending") {
            consoleInstance.registerStartedJob(data.id, jobMeta, { openDrawer: true });
            if (typeof window.showToast === "function") {
                window.showToast("Job queued behind active task", "info");
            }
            return;
        }
        consoleInstance.registerStartedJob(data.id, jobMeta, { openDrawer: true });
    };

    const init = () => {
        drawerEl = document.getElementById("terminal-drawer");
        const rootEl = document.getElementById("job-console-root");
        const navStatusEl = document.getElementById("terminal-nav-status");
        if (!rootEl || typeof window.createJobConsole !== "function") return;

        consoleInstance = window.createJobConsole({
            rootEl,
            drawerEl,
            navStatusEl,
            apiPrefix: "/api/v1",
            buildUrl: (path) => {
                const baseUrl = String(getStore()?.apiUrl || "").replace(/\/+$/, "");
                return `${baseUrl}${path}`;
            },
            getHeaders: () => getStore()?.getHeaders?.() || {},
            canConnect: () => {
                const store = getStore();
                return Boolean(store && store.apiUrl && store.apiStatus === "online");
            },
            supportsInput: false,
            onJobsSynced: (jobs) => {
                const store = getStore();
                if (store) {
                    store.jobs = jobs;
                }
            },
            onActiveJobChanged: (jobId) => {
                const store = getStore();
                if (store) {
                    store.activeJobId = jobId;
                }
            },
            onJobTerminal: () => {
                const store = getStore();
                if (!store) return;
                store.fetchCollection?.();
                store.fetchJobs?.();
            },
            onRequestOpen: applyOpenDrawerClasses,
            onRequestClose: applyCloseDrawerClasses,
            notify: (msg, type) => {
                if (typeof window.showToast === "function") {
                    window.showToast(msg, type);
                }
            },
        });

        consoleInstance.init();

        document.body.addEventListener("jobStarted", ({ detail = {} }) => {
            if (detail.job && detail.job.id) {
                handleJobApiResponse(detail.job);
                return;
            }
            const jobId = detail.job_id;
            const command = detail.command || "Job";
            if (!jobId) return;
            consoleInstance?.registerStartedJob(jobId, command, { openDrawer: true });
        });

        document.addEventListener("alpine:initialized", () => {
            const Alpine = window.Alpine;
            if (!Alpine?.effect) return;
            Alpine.effect(() => {
                const status = getStore()?.apiStatus;
                if (status === "online") {
                    consoleInstance?.syncJobs("online");
                }
            });
        });

        window.TerminalUI = {
            ...consoleInstance,
            reconnect: () => consoleInstance.syncJobs("reconnect"),
        };
    };

    if (document.readyState === "loading") {
        document.addEventListener("DOMContentLoaded", init);
    } else {
        init();
    }

    window.toggleTerminalDrawer = toggleDrawer;
    window.openTerminalDrawer = openDrawer;
    window.closeTerminalDrawer = closeDrawer;
    window.cancelActiveJob = cancelActiveJob;
    window.handleJobApiResponse = handleJobApiResponse;
})();
