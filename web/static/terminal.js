"use strict";

(() => {
    let consoleInstance = null;
    let drawerEl = null;
    let globalEventsStream = null;
    let globalEventsReconnectTimer = null;
    let globalEventsLastId = null;
    let globalEventsUrl = "";
    let sseJobSyncTimer = null;
    let sseCollectionRefreshTimer = null;

    const getStore = () => window.Alpine?.store("csf") || null;

    const buildApiUrl = (path) => {
        const baseUrl = String(getStore()?.apiUrl || "").replace(/\/+$/, "");
        return `${baseUrl}${path}`;
    };

    const scheduleSseJobSync = () => {
        if (!consoleInstance) return;
        if (sseJobSyncTimer !== null) {
            clearTimeout(sseJobSyncTimer);
        }
        sseJobSyncTimer = setTimeout(() => {
            sseJobSyncTimer = null;
            consoleInstance?.syncJobs("sse");
        }, 120);
    };

    const scheduleCollectionRefresh = () => {
        if (sseCollectionRefreshTimer !== null) {
            clearTimeout(sseCollectionRefreshTimer);
        }
        sseCollectionRefreshTimer = setTimeout(() => {
            sseCollectionRefreshTimer = null;
            const store = getStore();
            if (store && store.apiStatus === "online") {
                store.fetchCollection?.();
            }
        }, 300);
    };

    const parseSseFrame = (block) => {
        let eventName = "message";
        let eventId = null;
        const dataLines = [];
        for (const rawLine of block.split("\n")) {
            const line = rawLine.trimEnd();
            if (!line || line.startsWith(":")) continue;
            const colonIdx = line.indexOf(":");
            const field = colonIdx === -1 ? line : line.slice(0, colonIdx);
            const value = colonIdx === -1 ? "" : line.slice(colonIdx + 1).replace(/^ /, "");
            if (field === "event") {
                eventName = value || "message";
            } else if (field === "id") {
                eventId = value;
            } else if (field === "data") {
                dataLines.push(value);
            }
        }
        return {
            eventName,
            eventId,
            data: dataLines.length ? dataLines.join("\n") : null,
        };
    };

    const handleGlobalEvent = (eventName) => {
        if (eventName === "job.queued" || eventName === "job.started" || eventName === "job.finished") {
            scheduleSseJobSync();
            return;
        }
        if (eventName === "collection.updated") {
            scheduleCollectionRefresh();
        }
    };

    const disconnectGlobalEvents = () => {
        if (globalEventsReconnectTimer !== null) {
            clearTimeout(globalEventsReconnectTimer);
            globalEventsReconnectTimer = null;
        }
        if (globalEventsStream) {
            globalEventsStream.aborted = true;
            try {
                globalEventsStream.controller.abort();
            } catch (_) { }
            globalEventsStream = null;
        }
        consoleInstance?.setEventsConnected?.(false);
    };

    const connectGlobalEvents = async (attempt = 0) => {
        const store = getStore();
        if (!store || !store.apiUrl || store.apiStatus !== "online") {
            disconnectGlobalEvents();
            return;
        }

        const currentBaseUrl = String(store.apiUrl || "").replace(/\/+$/, "");
        if (globalEventsStream && globalEventsUrl === currentBaseUrl) {
            return;
        }
        if (globalEventsUrl !== currentBaseUrl) {
            globalEventsLastId = null;
        }
        disconnectGlobalEvents();
        globalEventsUrl = currentBaseUrl;

        const controller = new AbortController();
        const streamMeta = { controller, aborted: false };
        globalEventsStream = streamMeta;

        let permanentAuthError = false;
        try {
            const params = globalEventsLastId !== null
                ? `?after=${encodeURIComponent(globalEventsLastId)}`
                : "";
            const headers = {
                ...(store.getHeaders?.() || {}),
                Accept: "text/event-stream",
            };
            if (globalEventsLastId !== null) {
                headers["Last-Event-ID"] = globalEventsLastId;
            }

            const res = await fetch(`${currentBaseUrl}/api/v1/events${params}`, {
                headers,
                signal: controller.signal,
                cache: "no-store",
            });

            if (res.status === 401 || res.status === 403 || res.status === 404) {
                permanentAuthError = true;
                return;
            }
            if (!res.ok || !res.body) {
                throw new Error(`HTTP ${res.status}`);
            }

            attempt = 0;
            consoleInstance?.setEventsConnected?.(true);

            const reader = res.body.getReader();
            const decoder = new TextDecoder("utf-8");
            let rawBuffer = "";

            while (!streamMeta.aborted) {
                const { value, done } = await reader.read();
                if (done) break;
                rawBuffer += decoder.decode(value, { stream: true }).replace(/\r\n/g, "\n");

                let boundary;
                while ((boundary = rawBuffer.indexOf("\n\n")) !== -1) {
                    const block = rawBuffer.slice(0, boundary);
                    rawBuffer = rawBuffer.slice(boundary + 2);
                    if (!block.trim()) continue;

                    const parsed = parseSseFrame(block);
                    if (parsed.eventId !== null) {
                        globalEventsLastId = parsed.eventId;
                    }
                    if (parsed.data !== null) {
                        handleGlobalEvent(parsed.eventName);
                    }
                }
            }
        } catch (_) {
            // Fall through to reconnect / fallback polling
        } finally {
            if (globalEventsStream === streamMeta) {
                globalEventsStream = null;
                consoleInstance?.setEventsConnected?.(false);
            }
        }

        if (streamMeta.aborted || permanentAuthError) return;
        const latestStore = getStore();
        if (!latestStore || !latestStore.apiUrl || latestStore.apiStatus !== "online") return;

        const delayMs = Math.min(10000, 1500 * (2 ** Math.min(attempt, 3)));
        globalEventsReconnectTimer = setTimeout(() => {
            globalEventsReconnectTimer = null;
            connectGlobalEvents(attempt + 1);
        }, delayMs);
    };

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
                window.showToast("Already queued or running", "info");
            }
            return;
        }
        if (data.status === "pending") {
            consoleInstance.registerStartedJob(data.id, jobMeta, { openDrawer: true });
            if (typeof window.showToast === "function") {
                window.showToast("Added to queue", "info");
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
            buildUrl: buildApiUrl,
            getHeaders: () => getStore()?.getHeaders?.() || {},
            canConnect: () => {
                const store = getStore();
                return Boolean(store && store.apiUrl && store.apiStatus === "online");
            },
            supportsInput: false,
            onJobTerminal: () => {
                scheduleCollectionRefresh();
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
                const store = getStore();
                const status = store?.apiStatus;
                const apiUrl = store?.apiUrl;
                if (status === "online" && apiUrl) {
                    consoleInstance?.syncJobs("online");
                    connectGlobalEvents();
                } else {
                    disconnectGlobalEvents();
                }
            });
        });

        window.addEventListener("beforeunload", disconnectGlobalEvents, { once: true });
    };

    if (document.readyState === "loading") {
        document.addEventListener("DOMContentLoaded", init);
    } else {
        init();
    }

    window.toggleTerminalDrawer = toggleDrawer;
    window.refreshJobConsole = () => consoleInstance?.syncJobs("manual");
})();
