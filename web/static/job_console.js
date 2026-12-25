"use strict";

(() => {
    const TERMINAL_STATUSES = new Set(["completed", "failed", "cancelled"]);
    const PY_LOG_PREFIX_RE = /^(?:\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}(?:[.,]\d+)?(?:Z|[+-]\d{2}:?\d{2})?\s+(CRITICAL|FATAL|ERROR|WARNING|WARN|INFO|DEBUG)\b|(CRITICAL|FATAL|ERROR|WARNING|WARN|INFO|DEBUG):)/;
    const PY_TRACEBACK_RE = /^Traceback \(most recent call last\):/;
    const ANSI_RE = /\x1b\[([0-9;]*)m/g;
    const NON_SGR_ANSI_RE = /\x1b\[[0-9;?]*[A-Za-ln-z~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)/g;

    const ANSI_FG_CLASS = {
        30: "text-slate-500",
        31: "text-rose-400",
        32: "text-emerald-400",
        33: "text-amber-300",
        34: "text-sky-400",
        35: "text-fuchsia-400",
        36: "text-cyan-300",
        37: "text-slate-200",
        90: "text-slate-400",
        91: "text-rose-300",
        92: "text-emerald-300",
        93: "text-amber-200",
        94: "text-sky-300",
        95: "text-fuchsia-300",
        96: "text-cyan-200",
        97: "text-white",
    };

    const STATUS_META = {
        pending: { label: "Pending", badge: "badge-info", dot: "bg-sky-400 animate-pulse" },
        running: { label: "Running", badge: "badge-info", dot: "bg-sky-400 animate-pulse" },
        completed: { label: "Completed", badge: "badge-success", dot: "bg-emerald-400" },
        failed: { label: "Failed", badge: "badge-error", dot: "bg-rose-500" },
        cancelled: { label: "Cancelled", badge: "badge-neutral", dot: "bg-slate-400" },
    };

    const svgIcon = (paths, sizeClass = "h-3.5 w-3.5") =>
        `<svg xmlns="http://www.w3.org/2000/svg" class="${sizeClass}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${paths}</svg>`;

    const ICONS = {
        rail: svgIcon('<rect width="18" height="18" x="3" y="3" rx="2"/><path d="M9 3v18"/>'),
        errors: svgIcon('<path d="M10.29 3.86 1.82 18a2 2 0 0 0 1.71 3h16.94a2 2 0 0 0 1.71-3L13.71 3.86a2 2 0 0 0-3.42 0Z"/><path d="M12 9v4"/><path d="M12 17h.01"/>'),
        copy: svgIcon('<rect width="14" height="14" x="8" y="8" rx="2"/><path d="M4 16c-1.1 0-2-.9-2-2V4c0-1.1.9-2 2-2h10c1.1 0 2 .9 2 2"/>'),
        check: svgIcon('<path d="M20 6 9 17l-5-5"/>'),
        stop: svgIcon('<rect width="12" height="12" x="6" y="6" rx="2"/>', "h-3 w-3"),
        expand: svgIcon('<path d="m18 15-6-6-6 6"/>'),
        collapse: svgIcon('<path d="m6 9 6 6 6-6"/>'),
        close: svgIcon('<path d="M18 6 6 18"/><path d="m6 6 12 12"/>'),
        closeSm: svgIcon('<path d="M18 6 6 18"/><path d="m6 6 12 12"/>', "h-3 w-3"),
        trash: svgIcon('<path d="M3 6h18"/><path d="M8 6V4h8v2"/><path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6"/>', "h-3 w-3"),
        jumpBottom: svgIcon('<path d="M12 5v14"/><path d="m19 12-7 7-7-7"/>'),
    };

    const escapeHtml = (value) =>
        String(value ?? "")
            .replace(/&/g, "&amp;")
            .replace(/</g, "&lt;")
            .replace(/>/g, "&gt;")
            .replace(/"/g, "&quot;")
            .replace(/'/g, "&#39;");

    const stripAnsi = (value) =>
        String(value ?? "")
            .replace(NON_SGR_ANSI_RE, "")
            .replace(ANSI_RE, "")
            .replace(/\r/g, "");

    const formatAnsiLine = (rawLine) => {
        const cleaned = String(rawLine ?? "").replace(NON_SGR_ANSI_RE, "").replace(/\r/g, "");
        if (!cleaned.includes("\x1b[")) {
            return escapeHtml(cleaned);
        }
        let html = "";
        let lastIndex = 0;
        let fgClass = "";
        let bold = false;
        let dim = false;
        let italic = false;
        let underline = false;

        const appendChunk = (text) => {
            if (!text) return;
            const classes = [];
            if (fgClass) classes.push(fgClass);
            if (bold) classes.push("font-bold");
            if (dim) classes.push("opacity-70");
            if (italic) classes.push("italic");
            if (underline) classes.push("underline");
            const safe = escapeHtml(text);
            html += classes.length ? `<span class="${classes.join(" ")}">${safe}</span>` : safe;
        };

        ANSI_RE.lastIndex = 0;
        let match;
        while ((match = ANSI_RE.exec(cleaned)) !== null) {
            appendChunk(cleaned.slice(lastIndex, match.index));
            lastIndex = ANSI_RE.lastIndex;
            const codes = match[1] ? match[1].split(";").map((n) => Number.parseInt(n, 10)) : [0];
            for (const code of codes) {
                if (code === 0 || Number.isNaN(code)) {
                    fgClass = "";
                    bold = false;
                    dim = false;
                    italic = false;
                    underline = false;
                } else if (code === 1) {
                    bold = true;
                } else if (code === 2) {
                    dim = true;
                } else if (code === 3) {
                    italic = true;
                } else if (code === 4) {
                    underline = true;
                } else if (code === 22) {
                    bold = false;
                    dim = false;
                } else if (code === 39) {
                    fgClass = "";
                } else if (ANSI_FG_CLASS[code]) {
                    fgClass = ANSI_FG_CLASS[code];
                }
            }
        }
        appendChunk(cleaned.slice(lastIndex));
        return html;
    };

    const classifyLine = (plainText, prevSeverity = "info") => {
        const match = PY_LOG_PREFIX_RE.exec(plainText);
        if (match) {
            const level = match[1] || match[2];
            if (level === "ERROR" || level === "CRITICAL" || level === "FATAL") return "error";
            if (level === "WARNING" || level === "WARN") return "warn";
            if (level === "DEBUG") return "debug";
            return "info";
        }
        if (PY_TRACEBACK_RE.test(plainText)) {
            return "error";
        }
        return prevSeverity || "info";
    };

    const lineRowClass = (severity) => {
        if (severity === "error") {
            return "border-l-2 border-rose-500 bg-rose-950/50 pl-2 text-rose-300 whitespace-pre-wrap break-words py-0.5 hover:bg-rose-950/70";
        }
        if (severity === "warn") {
            return "border-l-2 border-amber-500 bg-amber-950/40 pl-2 text-amber-200 whitespace-pre-wrap break-words py-0.5 hover:bg-amber-950/60";
        }
        if (severity === "debug") {
            return "pl-2.5 text-slate-400 whitespace-pre-wrap break-words py-0.5 hover:bg-slate-900/70";
        }
        return "pl-2.5 text-slate-200 whitespace-pre-wrap break-words py-0.5 hover:bg-slate-900/70";
    };

    const defaultFormatJobTitle = (job) => {
        if (job?.title) return String(job.title);
        const cmd = String(job?.command || "").trim() || String(job?.operation || "").trim() || "Task";
        if (cmd.includes(":")) {
            const parts = cmd.split(":");
            const action = parts[0].replace(/_/g, " ").replace(/\b\w/g, (c) => c.toUpperCase());
            const scope = parts.slice(1).join(" · ");
            return `${action} · ${scope}`;
        }
        return cmd;
    };

    const formatRelativeTime = (epochSeconds) => {
        if (!epochSeconds) return "";
        const diffSec = Math.max(0, Math.floor(Date.now() / 1000 - epochSeconds));
        if (diffSec < 15) return "Just now";
        if (diffSec < 60) return `${diffSec}s ago`;
        if (diffSec < 3600) return `${Math.floor(diffSec / 60)}m ago`;
        if (diffSec < 86400) return `${Math.floor(diffSec / 3600)}h ago`;
        return `${Math.floor(diffSec / 86400)}d ago`;
    };

    const formatDuration = (createdAt, finishedAt, isActive) => {
        if (!createdAt) return "";
        const end = !isActive && finishedAt ? finishedAt : Date.now() / 1000;
        const total = Math.max(0, Math.floor(end - createdAt));
        const hrs = Math.floor(total / 3600);
        const mins = Math.floor((total % 3600) / 60);
        const secs = total % 60;
        if (hrs > 0) return `${hrs}h ${String(mins).padStart(2, "0")}m`;
        if (mins > 0) return `${mins}m ${String(secs).padStart(2, "0")}s`;
        return `${secs}s`;
    };

    const parseSseFrame = (block) => {
        let eventName = "message";
        let eventId = null;
        const dataParts = [];

        for (const line of String(block ?? "").split("\n")) {
            if (line.startsWith(":")) continue;
            const colonIdx = line.indexOf(":");
            const field = colonIdx === -1 ? line : line.slice(0, colonIdx);
            const val = colonIdx === -1 ? "" : line.slice(colonIdx + 1).replace(/^ /, "");
            if (field === "event") eventName = val;
            else if (field === "id") eventId = val;
            else if (field === "data") dataParts.push(val);
        }

        return {
            eventName,
            eventId,
            data: dataParts.length > 0 ? dataParts.join("\n") : null,
        };
    };

    const createJobConsole = (userOptions = {}) => {
        const opts = {
            rootEl: null,
            drawerEl: null,
            navStatusEl: null,
            apiPrefix: "/api/v1",
            buildUrl: (path) => path,
            getHeaders: () => ({}),
            canConnect: () => true,
            supportsInput: false,
            autoOpenOnPrompt: false,
            maxLines: 5000,
            maxCachedLogs: 8,
            pollIntervalMs: 3000,
            idlePollIntervalMs: 10000,
            formatJobTitle: defaultFormatJobTitle,
            shouldAutoOpen: null,
            onJobTerminal: null,
            onJobsSynced: null,
            onActiveJobChanged: null,
            onRequestOpen: null,
            onRequestClose: null,
            notify: null,
            ...userOptions,
        };

        const state = {
            jobOrder: [],
            jobsById: new Map(),
            logsByJob: new Map(),
            promptsByJob: new Map(),
            streamsByJob: new Map(),
            reconnectTimers: new Map(),
            activeJobId: null,
            drawerOpen: false,
            drawerExpanded: false,
            railOpen: typeof window !== "undefined" ? window.innerWidth >= 640 : true,
            jobFilter: "all",
            errorsOnly: false,
            follow: true,
            confirmCancelJobId: null,
            confirmCancelTimer: null,
            copyResetTimer: null,
            unseenFailureIds: new Set(),
            autoOpenedIds: new Set(),
            activePollTimer: null,
            activePollIntervalMs: 0,
            idlePollTimer: null,
            durationTimer: null,
            eventsConnected: false,
            lastJobListSignature: "",
            scrollRaf: null,
            flushRaf: null,
            pendingLines: [],
            syncInFlight: false,
            syncQueuedReason: null,
            promptSending: false,
            lastPromptKey: null,
            destroyed: false,
        };

        const els = {};

        const isTerminal = (status) => TERMINAL_STATUSES.has(status);
        const isActive = (status) => status === "running" || status === "pending";
        const apiUrl = (subPath) => opts.buildUrl(`${opts.apiPrefix}${subPath}`);
        const extractApiError = (payload, fallback) =>
            payload?.error?.message
            || (typeof payload?.detail === "string" && payload.detail ? payload.detail : null)
            || payload?.message
            || fallback;

        const emitNotice = (message, type = "info") => {
            if (typeof opts.notify === "function") {
                opts.notify(message, type);
            }
        };

        const evictOldLogBuckets = () => {
            if (!opts.maxCachedLogs || opts.maxCachedLogs <= 0) return;
            if (state.logsByJob.size <= opts.maxCachedLogs) return;
            for (const id of state.logsByJob.keys()) {
                if (state.logsByJob.size <= opts.maxCachedLogs) break;
                if (id === state.activeJobId || state.streamsByJob.has(id)) continue;
                state.logsByJob.delete(id);
            }
        };

        const getOrCreateLogBucket = (jobId) => {
            let bucket = state.logsByJob.get(jobId);
            if (bucket) {
                state.logsByJob.delete(jobId);
                state.logsByJob.set(jobId, bucket);
                return bucket;
            }
            bucket = {
                lines: [],
                seenKeys: new Set(),
                seenSeqs: new Set(),
                lastCursor: null,
                historyLoaded: false,
                streamError: null,
                streamPermanentError: false,
            };
            state.logsByJob.set(jobId, bucket);
            evictOldLogBuckets();
            return bucket;
        };

        const appendLineToBucket = (jobId, rawEntry) => {
            const bucket = getOrCreateLogBucket(jobId);
            const rawText = String(rawEntry.data ?? "");
            const seqVal = rawEntry.seq !== undefined && rawEntry.seq !== null ? Number(rawEntry.seq) : null;
            const hasSeq = seqVal !== null && Number.isFinite(seqVal);
            const cursor = rawEntry.cursor !== undefined && rawEntry.cursor !== null
                ? String(rawEntry.cursor)
                : (hasSeq ? String(seqVal) : null);

            if (hasSeq && bucket.seenSeqs.has(seqVal)) {
                if (cursor !== null) {
                    bucket.seenKeys.add(cursor);
                    bucket.lastCursor = cursor;
                }
                return null;
            }
            if (cursor !== null) {
                if (bucket.seenKeys.has(cursor)) {
                    return null;
                }
                bucket.seenKeys.add(cursor);
                bucket.lastCursor = cursor;
            }
            if (hasSeq) {
                bucket.seenSeqs.add(seqVal);
            }

            const prevSeverity = bucket.lines.length > 0 ? bucket.lines[bucket.lines.length - 1].severity : "info";
            const plain = stripAnsi(rawText);
            const item = {
                key: cursor ?? `idx-${bucket.lines.length}`,
                seq: hasSeq ? seqVal : null,
                raw: rawText,
                plain,
                html: formatAnsiLine(rawText),
                severity: classifyLine(plain, prevSeverity),
                source: rawEntry.source || "log",
            };
            bucket.lines.push(item);

            if (bucket.lines.length > opts.maxLines) {
                const excess = bucket.lines.length - opts.maxLines;
                bucket.lines.splice(0, excess);
                if (bucket.seenKeys.size > opts.maxLines * 2) {
                    bucket.seenKeys = new Set(bucket.lines.map((l) => l.key));
                }
                if (bucket.seenSeqs.size > opts.maxLines * 2) {
                    bucket.seenSeqs = new Set(bucket.lines.map((l) => l.seq).filter((s) => s !== null));
                }
                return { item, trimmed: true };
            }
            return { item, trimmed: false };
        };

        const lineMatchesFilter = (item) => (
            !state.errorsOnly || item.severity === "error" || item.severity === "warn"
        );

        const sortJobOrder = () => {
            state.jobOrder.sort((aId, bId) => {
                const a = state.jobsById.get(aId);
                const b = state.jobsById.get(bId);
                const aActive = a && isActive(a.status) ? 1 : 0;
                const bActive = b && isActive(b.status) ? 1 : 0;
                if (aActive !== bActive) return bActive - aActive;
                return (b?.created_at || 0) - (a?.created_at || 0);
            });
        };

        const buildDomShell = () => {
            const root = opts.rootEl;
            if (!root) return;
            root.innerHTML = `
                <div class="bg-base-200 border-base-300 flex shrink-0 items-center justify-between gap-2 border-b px-3 py-1.5">
                    <div class="flex min-w-0 flex-1 items-center gap-2">
                        <button type="button" data-jc="toggle-rail"
                            class="btn btn-xs btn-ghost gap-1 px-1.5 font-medium"
                            title="Show or hide job history list"
                            aria-label="Toggle job list">
                            ${ICONS.rail}
                            <span data-jc="jobs-count" class="text-base-content/60 font-mono text-[11px] tabular-nums">0</span>
                        </button>
                        <div class="border-base-300 h-4 shrink-0 border-l"></div>
                        <span data-jc="header-dot" class="hidden h-2 w-2 shrink-0 rounded-full"></span>
                        <span data-jc="header-title" class="truncate text-xs font-semibold sm:text-sm">Console</span>
                        <span data-jc="header-status-badge" class="badge badge-xs hidden shrink-0 font-semibold uppercase"></span>
                        <span data-jc="header-conn" class="hidden shrink-0 items-center gap-1 rounded px-1.5 py-0.5 text-[11px] font-medium"></span>
                    </div>
                    <div class="flex shrink-0 items-center gap-1">
                        <button type="button" data-jc="cancel-job"
                            class="btn btn-xs btn-error btn-outline hidden gap-1 px-2 font-semibold"
                            title="Cancel active job">
                            ${ICONS.stop}
                            <span data-jc="cancel-job-label">Cancel</span>
                        </button>
                        <div data-jc="cancel-divider" class="border-base-300 hidden h-4 shrink-0 border-l"></div>
                        <button type="button" data-jc="toggle-errors"
                            class="btn btn-xs btn-ghost btn-square"
                            aria-pressed="false"
                            aria-label="Toggle warnings and errors filter"
                            title="Show only warnings & errors">
                            ${ICONS.errors}
                        </button>
                        <span data-jc="filter-match-count" class="text-warning hidden px-1 font-mono text-[11px] tabular-nums"></span>
                        <button type="button" data-jc="copy-logs"
                            class="btn btn-xs btn-ghost btn-square"
                            aria-label="Copy visible logs"
                            title="Copy visible log lines">
                            ${ICONS.copy}
                        </button>
                        <div class="border-base-300 h-4 shrink-0 border-l"></div>
                        <button type="button" data-jc="toggle-expand"
                            class="btn btn-xs btn-ghost btn-square"
                            aria-expanded="false"
                            aria-label="Expand console height"
                            title="Expand console height">
                            ${ICONS.expand}
                        </button>
                        <button type="button" data-jc="close-drawer"
                            class="btn btn-xs btn-ghost btn-square text-base-content/60 hover:text-error"
                            aria-label="Close console drawer"
                            title="Close console">
                            ${ICONS.close}
                        </button>
                    </div>
                </div>

                <div class="flex min-h-0 flex-1 overflow-hidden">
                    <aside data-jc="rail"
                        class="bg-base-200/60 border-base-300 flex min-h-0 w-52 shrink-0 flex-col overflow-hidden border-r sm:w-64 lg:w-72">
                        <div class="border-base-300 flex shrink-0 items-center justify-between gap-1 border-b px-2 py-1.5">
                            <div class="flex items-center gap-0.5">
                                <button type="button" data-jc="filter-all" class="btn btn-xs px-2 text-[11px]">All</button>
                                <button type="button" data-jc="filter-failed" class="btn btn-xs px-2 text-[11px]">Failed</button>
                            </div>
                            <button type="button" data-jc="clear-finished"
                                class="btn btn-xs btn-ghost text-base-content/60 hover:text-error gap-1 px-1.5 text-[11px] font-medium disabled:opacity-35"
                                aria-label="Clear finished jobs"
                                title="Clear finished jobs">
                                ${ICONS.trash}
                                <span data-jc="clear-finished-count" class="hidden tabular-nums"></span>
                            </button>
                        </div>
                        <div data-jc="job-list" class="divide-base-300 flex-1 divide-y overflow-y-auto"></div>
                    </aside>

                    <div class="relative flex min-h-0 min-w-0 flex-1 flex-col overflow-hidden bg-slate-950 text-slate-200">
                        <div data-jc="viewport"
                            class="flex-1 overflow-y-auto px-3 py-2 font-mono text-[12px] leading-5 select-text"></div>
                        <button type="button" data-jc="jump-bottom"
                            class="btn btn-xs btn-circle btn-primary absolute right-4 bottom-3 z-10 hidden shadow-lg"
                            aria-label="Jump to bottom"
                            title="Jump to bottom & follow">
                            ${ICONS.jumpBottom}
                        </button>
                        <form data-jc="prompt-bar"
                            class="hidden shrink-0 flex-wrap items-center gap-2 border-t border-amber-500/50 bg-amber-950/90 px-3 py-2">
                            <span class="badge badge-xs badge-warning font-bold uppercase">Input Required</span>
                            <span data-jc="prompt-message" class="min-w-0 flex-1 truncate text-xs font-medium text-amber-100"></span>
                            <div class="flex w-full items-center gap-1.5 sm:w-auto">
                                <input type="text" data-jc="prompt-input" placeholder="Enter response…"
                                    class="input input-xs input-bordered w-full border-amber-500/60 bg-slate-900 font-mono text-xs text-white sm:w-64" />
                                <button type="submit" data-jc="prompt-submit"
                                    class="btn btn-xs btn-warning shrink-0 font-bold">Send</button>
                            </div>
                        </form>
                    </div>
                </div>
            `;

            root.querySelectorAll("[data-jc]").forEach((node) => {
                els[node.dataset.jc] = node;
            });

            bindShellEvents();
            renderAll();
        };

        const bindShellEvents = () => {
            els["toggle-rail"]?.addEventListener("click", () => {
                state.railOpen = !state.railOpen;
                renderRailVisibility();
                renderToolbar();
                if (state.railOpen) {
                    renderJobList();
                }
            });

            els["filter-all"]?.addEventListener("click", () => {
                state.jobFilter = "all";
                renderJobList();
            });
            els["filter-failed"]?.addEventListener("click", () => {
                state.jobFilter = "failed";
                renderJobList();
            });

            els["clear-finished"]?.addEventListener("click", () => {
                clearFinishedJobs();
            });

            els["toggle-errors"]?.addEventListener("click", () => {
                state.errorsOnly = !state.errorsOnly;
                renderToolbar();
                renderViewport();
            });

            els["jump-bottom"]?.addEventListener("click", () => {
                state.follow = true;
                renderFollowControls();
                scrollToBottomNow();
            });

            els["copy-logs"]?.addEventListener("click", () => {
                copyVisibleLogs();
            });

            els["cancel-job"]?.addEventListener("click", () => {
                handleCancelButtonClick();
            });

            els["toggle-expand"]?.addEventListener("click", () => {
                toggleExpandDrawer();
            });

            els["close-drawer"]?.addEventListener("click", () => {
                closeDrawer();
            });

            els["viewport"]?.addEventListener("scroll", () => {
                const vp = els["viewport"];
                if (!vp) return;
                const distanceFromBottom = vp.scrollHeight - vp.scrollTop - vp.clientHeight;
                const atBottom = distanceFromBottom <= 36;
                if (!atBottom && state.follow) {
                    state.follow = false;
                    renderFollowControls();
                } else if (atBottom && !state.follow) {
                    state.follow = true;
                    renderFollowControls();
                }
            }, { passive: true });

            els["job-list"]?.addEventListener("click", (e) => {
                const delBtn = e.target.closest("[data-jc-delete]");
                if (delBtn) {
                    e.stopPropagation();
                    deleteSingleJob(delBtn.dataset.jcDelete);
                    return;
                }
                const row = e.target.closest("[data-jc-job-id]");
                if (row) {
                    selectJob(row.dataset.jcJobId);
                }
            });

            els["prompt-bar"]?.addEventListener("submit", (e) => {
                e.preventDefault();
                submitPromptInput();
            });
        };

        const renderRailVisibility = () => {
            if (!els["rail"]) return;
            els["rail"].classList.toggle("hidden", !state.railOpen);
        };

        const renderNavStatus = () => {
            const badgeEl = opts.navStatusEl;
            if (!badgeEl) return;

            const activeCount = Array.from(state.jobsById.values()).filter((j) => isActive(j.status)).length;
            const hasPrompt = state.promptsByJob.size > 0 && opts.supportsInput;
            const failedCount = state.unseenFailureIds.size;

            badgeEl.className = "hidden";
            badgeEl.textContent = "";

            if (hasPrompt) {
                badgeEl.className = "badge badge-xs badge-warning font-bold animate-pulse";
                badgeEl.textContent = "Input";
            } else if (activeCount > 0) {
                badgeEl.className = "badge badge-xs badge-info font-semibold animate-pulse";
                badgeEl.textContent = activeCount === 1 ? "Running" : `${activeCount} running`;
            } else if (failedCount > 0) {
                badgeEl.className = "badge badge-xs badge-error font-semibold";
                badgeEl.textContent = failedCount === 1 ? "Failed" : `${failedCount} failed`;
            }
        };

        const renderFollowControls = () => {
            const jump = els["jump-bottom"];
            if (jump) {
                jump.classList.toggle("hidden", state.follow || !state.activeJobId);
            }
        };

        const renderToolbar = () => {
            const job = state.activeJobId ? state.jobsById.get(state.activeJobId) : null;
            const dot = els["header-dot"];
            const title = els["header-title"];
            const statusBadge = els["header-status-badge"];
            const connEl = els["header-conn"];
            const cancelBtn = els["cancel-job"];
            const cancelDivider = els["cancel-divider"];
            const cancelLabel = els["cancel-job-label"];
            const errBtn = els["toggle-errors"];
            const expandBtn = els["toggle-expand"];

            if (els["jobs-count"]) {
                els["jobs-count"].textContent = String(state.jobOrder.length);
            }

            if (errBtn) {
                errBtn.classList.toggle("text-warning", state.errorsOnly);
                errBtn.classList.toggle("bg-warning/15", state.errorsOnly);
                errBtn.setAttribute("aria-pressed", String(state.errorsOnly));
            }

            if (expandBtn) {
                expandBtn.innerHTML = state.drawerExpanded ? ICONS.collapse : ICONS.expand;
                const expandLabel = state.drawerExpanded ? "Restore console height" : "Expand console height";
                expandBtn.title = expandLabel;
                expandBtn.setAttribute("aria-label", expandLabel);
            }

            if (!job) {
                if (dot) dot.className = "hidden";
                if (title) {
                    title.textContent = "Console";
                    title.title = "";
                }
                if (statusBadge) statusBadge.className = "hidden";
                if (connEl) connEl.className = "hidden";
                if (cancelBtn) cancelBtn.classList.add("hidden");
                if (cancelDivider) cancelDivider.classList.add("hidden");
                renderFollowControls();
                return;
            }

            const meta = STATUS_META[job.status] || {
                label: String(job.status || "Unknown"),
                badge: "badge-ghost",
                dot: "bg-slate-400",
            };
            const hasPrompt = opts.supportsInput && state.promptsByJob.has(job.id);
            const showJobInHeader = !state.railOpen;

            if (dot) {
                if (showJobInHeader) {
                    dot.className = `h-2 w-2 shrink-0 rounded-full ${hasPrompt ? "bg-amber-400 animate-pulse" : meta.dot}`;
                    dot.title = hasPrompt ? "Input Required" : meta.label;
                } else {
                    dot.className = "hidden";
                    dot.title = "";
                }
            }
            if (title) {
                if (showJobInHeader) {
                    const formatted = opts.formatJobTitle(job);
                    title.textContent = formatted;
                    title.title = `${job.command || formatted} (${job.id})`;
                } else {
                    title.textContent = "Console";
                    title.title = "";
                }
            }
            if (statusBadge) {
                if (hasPrompt) {
                    statusBadge.className = "badge badge-xs shrink-0 font-semibold uppercase badge-warning animate-pulse";
                    statusBadge.textContent = "Input";
                } else {
                    statusBadge.className = "hidden";
                    statusBadge.textContent = "";
                }
            }

            if (connEl) {
                const stream = state.streamsByJob.get(job.id);
                if (isActive(job.status) && stream?.state === "reconnecting") {
                    connEl.className = "inline-flex shrink-0 items-center gap-1 rounded bg-amber-500/15 px-1.5 py-0.5 text-[11px] font-medium text-amber-500";
                    connEl.textContent = "Reconnecting…";
                } else {
                    connEl.className = "hidden";
                    connEl.textContent = "";
                }
            }

            if (cancelBtn) {
                if (isActive(job.status)) {
                    cancelBtn.classList.remove("hidden");
                    if (cancelDivider) cancelDivider.classList.remove("hidden");
                    const confirming = state.confirmCancelJobId === job.id;
                    if (cancelLabel) cancelLabel.textContent = confirming ? "Confirm?" : "Cancel";
                    cancelBtn.classList.toggle("btn-outline", !confirming);
                } else {
                    cancelBtn.classList.add("hidden");
                    if (cancelDivider) cancelDivider.classList.add("hidden");
                    if (cancelLabel) cancelLabel.textContent = "Cancel";
                    cancelBtn.classList.add("btn-outline");
                }
            }

            renderFollowControls();
        };

        const formatJobSubtitle = (job, meta, hasPrompt) => {
            const rel = formatRelativeTime(job.created_at);
            const dur = formatDuration(job.created_at, job.finished_at, isActive(job.status));
            const subParts = [];
            if (hasPrompt) subParts.push("Input Required");
            else if (job.status !== "completed") subParts.push(meta.label);
            if (dur) subParts.push(dur);
            if (rel) subParts.push(rel);
            if (!subParts.length) subParts.push(meta.label);
            return subParts.join(" · ");
        };

        const updateJobListTimestamps = () => {
            const listEl = els["job-list"];
            if (!listEl) return;
            const nodes = listEl.querySelectorAll("[data-jc-job-sub]");
            for (const node of nodes) {
                const jobId = node.dataset.jcJobSub;
                const job = state.jobsById.get(jobId);
                if (!job) continue;
                const meta = STATUS_META[job.status] || { label: job.status || "Unknown", dot: "bg-slate-400" };
                const hasPrompt = opts.supportsInput && state.promptsByJob.has(job.id);
                const nextText = formatJobSubtitle(job, meta, hasPrompt);
                if (node.textContent !== nextText) {
                    node.textContent = nextText;
                }
            }
        };

        const renderJobList = () => {
            const listEl = els["job-list"];
            if (!listEl) return;

            const setFilterBtnClass = (btn, selected) => {
                if (!btn) return;
                btn.className = selected
                    ? "btn btn-xs btn-primary px-2 text-[11px] font-semibold"
                    : "btn btn-xs btn-ghost px-2 text-[11px] font-medium";
            };
            setFilterBtnClass(els["filter-all"], state.jobFilter === "all");
            setFilterBtnClass(els["filter-failed"], state.jobFilter === "failed");

            const allJobs = state.jobOrder.map((id) => state.jobsById.get(id)).filter(Boolean);
            const finishedCount = allJobs.filter((j) => isTerminal(j.status)).length;
            if (els["clear-finished"]) {
                els["clear-finished"].disabled = finishedCount === 0;
                els["clear-finished"].title = finishedCount > 0
                    ? `Clear ${finishedCount} finished job${finishedCount === 1 ? "" : "s"}`
                    : "No finished jobs to clear";
            }
            if (els["clear-finished-count"]) {
                els["clear-finished-count"].textContent = finishedCount > 0 ? String(finishedCount) : "";
                els["clear-finished-count"].classList.toggle("hidden", finishedCount === 0);
            }

            const filtered = allJobs.filter((job) => {
                if (state.jobFilter === "failed") return job.status === "failed" || job.status === "cancelled";
                return true;
            });

            const listSig = filtered.length
                ? `${state.jobFilter}|${state.activeJobId || ""}|` + filtered
                    .map((job) => {
                        const hasPrompt = opts.supportsInput && state.promptsByJob.has(job.id) ? "1" : "0";
                        return `${job.id}:${job.status}:${job.title || job.command || ""}:${hasPrompt}:${job.finished_at || ""}`;
                    })
                    .join(",")
                : `empty:${state.jobFilter}:${allJobs.length}`;

            if (listSig === state.lastJobListSignature) {
                updateJobListTimestamps();
                return;
            }
            state.lastJobListSignature = listSig;

            if (!filtered.length) {
                const emptyText = allJobs.length === 0
                    ? "No jobs yet"
                    : "No failed jobs";
                listEl.innerHTML = `<div class="text-base-content/50 px-3 py-6 text-center text-xs">${escapeHtml(emptyText)}</div>`;
                return;
            }

            listEl.innerHTML = filtered
                .map((job) => {
                    const selected = job.id === state.activeJobId;
                    const meta = STATUS_META[job.status] || { label: job.status || "Unknown", dot: "bg-slate-400" };
                    const hasPrompt = opts.supportsInput && state.promptsByJob.has(job.id);
                    const dotClass = hasPrompt ? "bg-amber-400 animate-pulse" : meta.dot;
                    const title = opts.formatJobTitle(job);
                    const subtitle = formatJobSubtitle(job, meta, hasPrompt);

                    const rowClasses = selected
                        ? "group flex cursor-pointer items-start gap-2 border-l-2 border-primary bg-primary/10 px-2.5 py-2 transition-colors"
                        : "group flex cursor-pointer items-start gap-2 border-l-2 border-transparent px-2.5 py-2 transition-colors hover:bg-base-300/60";

                    const deleteButton = isTerminal(job.status)
                        ? `<button type="button" data-jc-delete="${escapeHtml(job.id)}"
                            class="btn btn-xs btn-ghost text-base-content/50 hover:text-error h-5 min-h-0 px-1 opacity-0 transition-opacity group-hover:opacity-100 focus:opacity-100"
                            title="Dismiss job from history" aria-label="Dismiss job">${ICONS.closeSm}</button>`
                        : "";

                    return `
                        <div data-jc-job-id="${escapeHtml(job.id)}" class="${rowClasses}" title="${escapeHtml(job.command || title)} — ${escapeHtml(job.id)}">
                            <span class="mt-1.5 h-2 w-2 shrink-0 rounded-full ${dotClass}"></span>
                            <div class="min-w-0 flex-1">
                                <div class="truncate text-xs font-medium">${escapeHtml(title)}</div>
                                <div data-jc-job-sub="${escapeHtml(job.id)}" class="text-base-content/60 mt-0.5 truncate text-[11px] tabular-nums">${escapeHtml(subtitle)}</div>
                            </div>
                            ${deleteButton}
                        </div>
                    `;
                })
                .join("");
        };

        const createLineElement = (item) => {
            const div = document.createElement("div");
            div.className = lineRowClass(item.severity);
            div.dataset.key = item.key;
            div.innerHTML = item.html ?? formatAnsiLine(item.raw);
            return div;
        };

        const scrollToBottomNow = () => {
            const vp = els["viewport"];
            if (!vp) return;
            vp.scrollTop = vp.scrollHeight;
        };

        const scheduleScrollToBottom = () => {
            if (!state.follow || state.scrollRaf !== null) return;
            state.scrollRaf = requestAnimationFrame(() => {
                state.scrollRaf = null;
                if (state.follow) {
                    scrollToBottomNow();
                }
            });
        };

        const renderFilterMatchBadge = (shownCount, totalCount) => {
            const el = els["filter-match-count"];
            if (!el) return;
            if (state.activeJobId && state.errorsOnly) {
                el.textContent = `${shownCount}/${totalCount}`;
                el.classList.remove("hidden");
            } else {
                el.classList.add("hidden");
                el.textContent = "";
            }
        };

        const renderViewport = () => {
            if (state.flushRaf !== null) {
                cancelAnimationFrame(state.flushRaf);
                state.flushRaf = null;
            }
            state.pendingLines = [];
            const vp = els["viewport"];
            if (!vp) return;

            if (!state.activeJobId) {
                vp.innerHTML = `<div class="px-1 py-4 text-slate-400">Select a job or run a task to view logs</div>`;
                renderFilterMatchBadge(0, 0);
                return;
            }

            const job = state.jobsById.get(state.activeJobId);
            const bucket = getOrCreateLogBucket(state.activeJobId);
            const matching = bucket.lines.filter(lineMatchesFilter);
            renderFilterMatchBadge(matching.length, bucket.lines.length);

            vp.innerHTML = "";
            if (!matching.length) {
                if (bucket.lines.length > 0) {
                    vp.innerHTML = `<div class="px-1 py-4 text-slate-400">No warnings or errors</div>`;
                } else if (job && isActive(job.status)) {
                    let msg;
                    if (bucket.streamError) {
                        msg = bucket.streamPermanentError
                            ? `Stream unavailable (${escapeHtml(bucket.streamError)})`
                            : `Waiting to reconnect stream (${escapeHtml(bucket.streamError)})…`;
                    } else if (job.status === "pending") {
                        msg = "Job queued — waiting to start…";
                    } else {
                        msg = "Connected — waiting for task output…";
                    }
                    vp.innerHTML = `<div class="px-1 py-4 text-slate-400">${msg}</div>`;
                } else {
                    const statusLabel = job ? escapeHtml(job.status) : "finished";
                    if (job?.error) {
                        vp.innerHTML = `<div class="px-1 py-4 text-rose-300">[Task ${statusLabel}: ${escapeHtml(job.error)}]</div>`;
                    } else {
                        vp.innerHTML = `<div class="px-1 py-4 text-slate-500">[Task ${statusLabel} with no logged output]</div>`;
                    }
                }
                return;
            }

            const frag = document.createDocumentFragment();
            for (const item of matching) {
                frag.appendChild(createLineElement(item));
            }
            vp.appendChild(frag);
            if (state.follow) {
                scheduleScrollToBottom();
            }
        };

        const flushPendingLines = () => {
            state.flushRaf = null;
            const batch = state.pendingLines;
            state.pendingLines = [];
            if (!batch.length || !state.activeJobId) return;

            const vp = els["viewport"];
            if (!vp) return;

            const bucket = getOrCreateLogBucket(state.activeJobId);
            if (state.errorsOnly) {
                const matchingCount = bucket.lines.filter(lineMatchesFilter).length;
                renderFilterMatchBadge(matchingCount, bucket.lines.length);
            }

            const frag = document.createDocumentFragment();
            let added = 0;
            for (const item of batch) {
                if (!lineMatchesFilter(item)) continue;
                frag.appendChild(createLineElement(item));
                added += 1;
            }
            if (!added) return;

            if (vp.firstElementChild && !vp.firstElementChild.dataset.key) {
                vp.innerHTML = "";
            }
            vp.appendChild(frag);
            while (vp.childElementCount > opts.maxLines && vp.firstElementChild) {
                vp.firstElementChild.remove();
            }
            if (state.follow) {
                scrollToBottomNow();
            }
        };

        const appendSingleLineToViewport = (jobId, item) => {
            if (jobId !== state.activeJobId) return;
            state.pendingLines.push(item);
            if (state.flushRaf === null) {
                state.flushRaf = requestAnimationFrame(flushPendingLines);
            }
        };

        const renderPromptBar = () => {
            const bar = els["prompt-bar"];
            if (!bar) return;

            const promptText = opts.supportsInput && state.activeJobId
                ? state.promptsByJob.get(state.activeJobId)
                : null;

            if (!promptText) {
                state.lastPromptKey = null;
                bar.classList.add("hidden");
                bar.classList.remove("flex");
                return;
            }

            const promptKey = `${state.activeJobId}:${promptText}`;
            const isNewPrompt = promptKey !== state.lastPromptKey;
            state.lastPromptKey = promptKey;

            els["prompt-message"].textContent = promptText;
            bar.classList.remove("hidden");
            bar.classList.add("flex");
            if (els["prompt-input"]) {
                els["prompt-input"].disabled = state.promptSending;
                if (
                    isNewPrompt
                    && state.drawerOpen
                    && !state.promptSending
                    && document.activeElement !== els["prompt-input"]
                ) {
                    setTimeout(() => els["prompt-input"]?.focus(), 40);
                }
            }
            if (els["prompt-submit"]) {
                els["prompt-submit"].disabled = state.promptSending;
            }
        };

        const renderAll = () => {
            renderRailVisibility();
            renderToolbar();
            renderJobList();
            renderViewport();
            renderPromptBar();
            renderNavStatus();
        };

        const cancelReconnect = (jobId) => {
            const timer = state.reconnectTimers.get(jobId);
            if (timer !== undefined) {
                clearTimeout(timer);
                state.reconnectTimers.delete(jobId);
            }
        };

        const clearCancelConfirm = () => {
            if (state.confirmCancelTimer !== null) {
                clearTimeout(state.confirmCancelTimer);
                state.confirmCancelTimer = null;
            }
            state.confirmCancelJobId = null;
        };

        const closeStream = (jobId) => {
            cancelReconnect(jobId);
            const active = state.streamsByJob.get(jobId);
            if (!active) return;
            active.aborted = true;
            try {
                active.controller.abort();
            } catch (_) { }
            state.streamsByJob.delete(jobId);
        };

        const removeJobState = (jobId) => {
            closeStream(jobId);
            state.jobsById.delete(jobId);
            state.logsByJob.delete(jobId);
            state.promptsByJob.delete(jobId);
            state.unseenFailureIds.delete(jobId);
            state.autoOpenedIds.delete(jobId);
            if (state.confirmCancelJobId === jobId) {
                clearCancelConfirm();
            }
        };

        const closeAllStreams = () => {
            for (const jobId of Array.from(state.streamsByJob.keys())) {
                closeStream(jobId);
            }
        };

        const fetchFallbackLog = async (jobId) => {
            if (!opts.canConnect()) return false;
            try {
                const res = await fetch(apiUrl(`/jobs/${encodeURIComponent(jobId)}/log?limit=${opts.maxLines}`), {
                    headers: opts.getHeaders(),
                });
                if (!res.ok) return false;
                const lines = await res.json();
                if (!Array.isArray(lines)) return false;

                const bucket = getOrCreateLogBucket(jobId);
                let added = false;
                for (const entry of lines) {
                    const result = appendLineToBucket(jobId, entry);
                    if (result) added = true;
                }
                bucket.historyLoaded = true;
                if (jobId === state.activeJobId && (added || bucket.lines.length === 0)) {
                    renderViewport();
                }
                return true;
            } catch (_) {
                return false;
            }
        };

        const loadJobOutput = (jobId) => {
            if (!jobId) return;
            const job = state.jobsById.get(jobId);
            const bucket = getOrCreateLogBucket(jobId);
            if (job && job.status === "running") {
                openSseStream(jobId);
            } else if (job && isTerminal(job.status) && !bucket.historyLoaded) {
                fetchFallbackLog(jobId);
            }
        };

        const applyJobUpdate = (
            incoming,
            { closeActiveStream = true, fetchFallbackOnTerminal = true, sort = true } = {},
        ) => {
            if (!incoming || !incoming.id) return false;
            const jobId = incoming.id;
            const existing = state.jobsById.get(jobId);
            const prevStatus = existing?.status;

            const merged = existing
                ? { ...existing, ...incoming, _provisionalUntil: undefined }
                : { ...incoming };

            state.jobsById.set(jobId, merged);
            if (!state.jobOrder.includes(jobId)) {
                state.jobOrder.push(jobId);
            }
            if (sort) {
                sortJobOrder();
            }

            const becameTerminal = prevStatus && !isTerminal(prevStatus) && isTerminal(merged.status);
            if (isTerminal(merged.status)) {
                if (closeActiveStream) {
                    closeStream(jobId);
                }
                state.promptsByJob.delete(jobId);
                if (state.confirmCancelJobId === jobId) {
                    clearCancelConfirm();
                }
            }

            if (becameTerminal) {
                if (merged.status === "failed" && (!state.drawerOpen || state.activeJobId !== jobId)) {
                    state.unseenFailureIds.add(jobId);
                }
                const terminalBucket = state.logsByJob.get(jobId);
                if (fetchFallbackOnTerminal && jobId === state.activeJobId && !terminalBucket?.historyLoaded) {
                    fetchFallbackLog(jobId);
                }
                if (typeof opts.onJobTerminal === "function") {
                    opts.onJobTerminal(merged);
                }
            }
            return becameTerminal;
        };

        const handleSseEvent = (jobId, eventName, dataText) => {
            let payload = {};
            if (dataText) {
                try {
                    payload = JSON.parse(dataText);
                } catch (_) {
                    payload = { data: dataText };
                }
            }

            const bucket = getOrCreateLogBucket(jobId);

            if (eventName === "snapshot") {
                applyJobUpdate(payload, { closeActiveStream: false, fetchFallbackOnTerminal: false });
                if (opts.supportsInput) {
                    if (payload.pending_prompt) {
                        state.promptsByJob.set(jobId, payload.pending_prompt);
                    } else {
                        state.promptsByJob.delete(jobId);
                    }
                }
                renderToolbar();
                renderJobList();
                renderPromptBar();
                renderNavStatus();
            } else if (eventName === "log") {
                const res = appendLineToBucket(jobId, payload);
                if (res?.item) {
                    appendSingleLineToViewport(jobId, res.item);
                }
            } else if (eventName === "prompt") {
                if (opts.supportsInput && payload.message) {
                    state.promptsByJob.set(jobId, payload.message);
                    if (opts.autoOpenOnPrompt && (!state.drawerOpen || state.activeJobId !== jobId)) {
                        selectJob(jobId, { openDrawer: true });
                    } else {
                        renderToolbar();
                        renderJobList();
                        renderPromptBar();
                        renderNavStatus();
                    }
                }
            } else if (eventName === "prompt_cleared") {
                state.promptsByJob.delete(jobId);
                state.promptSending = false;
                renderToolbar();
                renderJobList();
                renderPromptBar();
                renderNavStatus();
            } else if (eventName === "status") {
                const existing = state.jobsById.get(jobId) || { id: jobId, command: jobId };
                const nextStatus = payload.status || existing.status;
                const terminal = isTerminal(nextStatus);
                applyJobUpdate(
                    {
                        ...existing,
                        status: nextStatus,
                        exit_code: payload.exit_code !== undefined ? payload.exit_code : existing.exit_code,
                        finished_at: payload.finished_at !== undefined ? payload.finished_at : existing.finished_at,
                        result: payload.result !== undefined ? payload.result : existing.result,
                        error: payload.error !== undefined ? payload.error : existing.error,
                    },
                    {
                        closeActiveStream: terminal,
                        fetchFallbackOnTerminal: terminal && bucket.lines.length === 0,
                    },
                );
                if (terminal) {
                    bucket.historyLoaded = bucket.lines.length > 0;
                }
                if (jobId === state.activeJobId && bucket.lines.length === 0) {
                    renderViewport();
                }
                renderToolbar();
                renderJobList();
                renderPromptBar();
                renderNavStatus();
                updatePollingSchedule();
            }
        };

        const openSseStream = async (jobId, attempt = 0) => {
            if (!opts.canConnect()) return;
            const job = state.jobsById.get(jobId);
            const bucket = getOrCreateLogBucket(jobId);
            if (job && isTerminal(job.status) && bucket.historyLoaded) {
                return;
            }
            if (state.streamsByJob.has(jobId)) {
                return;
            }

            const controller = new AbortController();
            const streamMeta = {
                controller,
                aborted: false,
                state: attempt > 0 ? "reconnecting" : "connecting",
            };
            state.streamsByJob.set(jobId, streamMeta);
            if (jobId === state.activeJobId) renderToolbar();

            let reconnectDelay = null;
            try {
                const params = bucket.lastCursor !== null
                    ? `?after=${encodeURIComponent(bucket.lastCursor)}`
                    : "";
                const headers = {
                    ...opts.getHeaders(),
                    Accept: "text/event-stream",
                };
                if (bucket.lastCursor !== null) {
                    headers["Last-Event-ID"] = bucket.lastCursor;
                }

                const res = await fetch(apiUrl(`/jobs/${encodeURIComponent(jobId)}/events${params}`), {
                    headers,
                    signal: controller.signal,
                    cache: "no-store",
                });

                if (res.status === 400 || res.status === 401 || res.status === 403 || res.status === 404 || res.status === 422) {
                    streamMeta.aborted = true;
                    bucket.streamError = `HTTP ${res.status}`;
                    bucket.streamPermanentError = true;
                    if (jobId === state.activeJobId) {
                        renderToolbar();
                        renderViewport();
                    }
                    return;
                }
                if (!res.ok || !res.body) {
                    throw new Error(`HTTP ${res.status}`);
                }

                streamMeta.state = "live";
                bucket.streamError = null;
                bucket.streamPermanentError = false;
                attempt = 0;
                if (jobId === state.activeJobId) renderToolbar();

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
                            bucket.lastCursor = parsed.eventId;
                        }
                        if (parsed.data !== null) {
                            handleSseEvent(jobId, parsed.eventName, parsed.data);
                        }
                    }
                }
            } catch (err) {
                if (!streamMeta.aborted) {
                    bucket.streamError = err?.message || "stream disconnected";
                }
            } finally {
                if (state.streamsByJob.get(jobId) === streamMeta) {
                    state.streamsByJob.delete(jobId);
                }
            }

            const currentJob = state.jobsById.get(jobId);
            if (!state.destroyed && !streamMeta.aborted && currentJob && isActive(currentJob.status)) {
                reconnectDelay = Math.min(750 * Math.pow(1.6, attempt), 15000) + Math.random() * 250;
                if (jobId === state.activeJobId) {
                    renderToolbar();
                    renderViewport();
                }
                cancelReconnect(jobId);
                const timerId = setTimeout(() => {
                    state.reconnectTimers.delete(jobId);
                    if (state.destroyed) return;
                    const latestJob = state.jobsById.get(jobId);
                    if (latestJob && isActive(latestJob.status)) {
                        openSseStream(jobId, attempt + 1);
                    }
                }, reconnectDelay);
                state.reconnectTimers.set(jobId, timerId);
            } else if (!bucket.historyLoaded && currentJob && isTerminal(currentJob.status)) {
                await fetchFallbackLog(jobId);
            }
        };

        const hasActiveJobs = () =>
            Array.from(state.jobsById.values()).some((j) => isActive(j.status));

        const updatePollingSchedule = () => {
            const shouldPoll = hasActiveJobs();
            const sseLive = Boolean(state.eventsConnected);
            const activeInterval = sseLive ? Math.max(opts.pollIntervalMs * 5, 15000) : opts.pollIntervalMs;

            if (shouldPoll) {
                if (state.idlePollTimer !== null) {
                    clearInterval(state.idlePollTimer);
                    state.idlePollTimer = null;
                }
                if (state.activePollTimer === null || state.activePollIntervalMs !== activeInterval) {
                    if (state.activePollTimer !== null) {
                        clearInterval(state.activePollTimer);
                    }
                    state.activePollIntervalMs = activeInterval;
                    state.activePollTimer = setInterval(() => {
                        syncJobs("poll");
                    }, activeInterval);
                }
            } else if (state.activePollTimer !== null) {
                clearInterval(state.activePollTimer);
                state.activePollTimer = null;
                state.activePollIntervalMs = 0;
            }

            if (!shouldPoll && !sseLive && state.idlePollTimer === null && opts.idlePollIntervalMs > 0) {
                state.idlePollTimer = setInterval(() => {
                    if (typeof document !== "undefined" && document.hidden) return;
                    syncJobs("idle");
                }, opts.idlePollIntervalMs);
            } else if ((shouldPoll || sseLive) && state.idlePollTimer !== null) {
                clearInterval(state.idlePollTimer);
                state.idlePollTimer = null;
            }

            if (state.drawerOpen && state.durationTimer === null) {
                state.durationTimer = setInterval(() => {
                    if (state.drawerOpen && state.railOpen) {
                        updateJobListTimestamps();
                    }
                }, 1000);
            } else if (!state.drawerOpen && state.durationTimer !== null) {
                clearInterval(state.durationTimer);
                state.durationTimer = null;
            }
        };

        const setEventsConnected = (connected) => {
            const next = Boolean(connected);
            if (state.eventsConnected === next) return;
            state.eventsConnected = next;
            updatePollingSchedule();
        };

        const syncJobs = async (reason = "manual") => {
            if (!opts.canConnect()) return [];
            if (state.syncInFlight) {
                if (reason === "online" || state.syncQueuedReason !== "online") {
                    state.syncQueuedReason = reason;
                }
                return Array.from(state.jobsById.values());
            }

            const startedAt = Date.now();
            state.syncInFlight = true;

            try {
                const res = await fetch(apiUrl("/jobs?limit=50"), {
                    headers: opts.getHeaders(),
                    cache: "no-store",
                });
                if (!res.ok) return [];
                const payload = await res.json();
                const jobs = Array.isArray(payload) ? payload : (Array.isArray(payload?.items) ? payload.items : []);

                const serverIds = new Set(jobs.map((j) => j.id));
                for (const id of Array.from(state.jobsById.keys())) {
                    const existing = state.jobsById.get(id);
                    const stillProvisional = existing?._provisionalUntil && existing._provisionalUntil > startedAt;
                    if (!serverIds.has(id) && !stillProvisional) {
                        removeJobState(id);
                    }
                }

                const prevActiveId = state.activeJobId;
                state.jobOrder = state.jobOrder.filter((id) => state.jobsById.has(id));
                for (const job of jobs) {
                    applyJobUpdate(job, { sort: false });
                }
                sortJobOrder();

                if (state.activeJobId && !state.jobsById.has(state.activeJobId)) {
                    state.activeJobId = state.jobOrder[0] || null;
                }
                if (!state.activeJobId && state.jobOrder.length > 0) {
                    state.activeJobId = state.jobOrder[0];
                }

                // Open streams only for actively running jobs so pending queues never exhaust HTTP connection limits
                for (const id of state.jobOrder) {
                    const job = state.jobsById.get(id);
                    if (!job) continue;
                    const existingBucket = state.logsByJob.get(job.id);
                    if (reason === "online" && existingBucket) {
                        existingBucket.streamPermanentError = false;
                    }
                    if (job.status === "running" && !existingBucket?.streamPermanentError) {
                        openSseStream(job.id);
                    }
                    if (
                        typeof opts.shouldAutoOpen === "function"
                        && !state.autoOpenedIds.has(job.id)
                        && opts.shouldAutoOpen(job)
                    ) {
                        state.autoOpenedIds.add(job.id);
                        selectJob(job.id, { openDrawer: true });
                    }
                }

                if (state.activeJobId) {
                    loadJobOutput(state.activeJobId);
                }

                if (typeof opts.onJobsSynced === "function") {
                    const orderedJobs = state.jobOrder.map((id) => state.jobsById.get(id)).filter(Boolean);
                    opts.onJobsSynced(orderedJobs);
                }

                renderRailVisibility();
                renderToolbar();
                renderJobList();
                if (state.activeJobId !== prevActiveId) {
                    renderViewport();
                }
                renderPromptBar();
                renderNavStatus();
                updatePollingSchedule();
                return jobs;
            } catch (_) {
                return [];
            } finally {
                state.syncInFlight = false;
                if (!state.destroyed && state.syncQueuedReason !== null) {
                    const queuedReason = state.syncQueuedReason;
                    state.syncQueuedReason = null;
                    syncJobs(queuedReason);
                }
            }
        };

        const selectJob = (jobId, { openDrawer: shouldOpen = false } = {}) => {
            if (!jobId) return;
            state.activeJobId = jobId;
            state.unseenFailureIds.delete(jobId);
            state.follow = true;
            clearCancelConfirm();

            if (typeof opts.onActiveJobChanged === "function") {
                opts.onActiveJobChanged(jobId, state.jobsById.get(jobId) || null);
            }

            if (shouldOpen) {
                openDrawer();
            }

            loadJobOutput(jobId);

            renderAll();
        };

        const registerStartedJob = (jobId, commandOrJob = "Job", { openDrawer: shouldOpen = true } = {}) => {
            if (!jobId) return;
            const nowSec = Date.now() / 1000;
            const existing = state.jobsById.get(jobId);
            const isMetaObj = Boolean(commandOrJob && typeof commandOrJob === "object");
            const command = isMetaObj
                ? String(commandOrJob.command || commandOrJob.operation || "Job")
                : String(commandOrJob || "Job");
            const title = isMetaObj ? (commandOrJob.title || null) : null;
            const operation = isMetaObj ? (commandOrJob.operation || null) : null;
            const category = isMetaObj ? (commandOrJob.category || "job") : "job";
            const status = isMetaObj ? (commandOrJob.status || "running") : "running";
            if (!existing) {
                state.jobsById.set(jobId, {
                    id: jobId,
                    command,
                    title,
                    operation,
                    category,
                    status,
                    exit_code: null,
                    created_at: isMetaObj && commandOrJob.created_at ? commandOrJob.created_at : nowSec,
                    finished_at: null,
                    _provisionalUntil: Date.now() + 5000,
                });
                state.jobOrder.unshift(jobId);
            } else if (isMetaObj) {
                state.jobsById.set(jobId, {
                    ...existing,
                    command: command || existing.command,
                    title: title || existing.title,
                    operation: operation || existing.operation,
                });
            }
            state.autoOpenedIds.add(jobId);
            selectJob(jobId, { openDrawer: shouldOpen });
            updatePollingSchedule();
        };

        const handleCancelButtonClick = async () => {
            const jobId = state.activeJobId;
            if (!jobId) return;
            const job = state.jobsById.get(jobId);
            if (!job || !isActive(job.status)) return;

            if (state.confirmCancelJobId !== jobId) {
                clearCancelConfirm();
                state.confirmCancelJobId = jobId;
                renderToolbar();
                state.confirmCancelTimer = setTimeout(() => {
                    state.confirmCancelJobId = null;
                    state.confirmCancelTimer = null;
                    renderToolbar();
                }, 3500);
                return;
            }

            clearCancelConfirm();
            renderToolbar();
            await cancelJob(jobId);
        };

        const cancelJob = async (jobId) => {
            if (!jobId || !opts.canConnect()) return false;
            try {
                const res = await fetch(apiUrl(`/jobs/${encodeURIComponent(jobId)}/cancel`), {
                    method: "POST",
                    headers: opts.getHeaders(),
                });
                if (res.ok) {
                    emitNotice("Cancelling job…", "info");
                    await syncJobs("cancel");
                    return true;
                }
                const err = await res.json().catch(() => ({}));
                emitNotice(extractApiError(err, "Couldn't cancel job"), "error");
            } catch (_) {
                emitNotice("Couldn't cancel job", "error");
            }
            return false;
        };

        const clearFinishedJobs = async () => {
            if (!opts.canConnect()) return;
            try {
                const res = await fetch(apiUrl("/jobs?only_completed=true"), {
                    method: "DELETE",
                    headers: opts.getHeaders(),
                });
                if (!res.ok) {
                    const err = await res.json().catch(() => ({}));
                    emitNotice(extractApiError(err, "Couldn't clear finished jobs"), "error");
                    return;
                }
                for (const id of Array.from(state.jobsById.keys())) {
                    const job = state.jobsById.get(id);
                    if (job && isTerminal(job.status)) {
                        removeJobState(id);
                    }
                }
                state.jobOrder = state.jobOrder.filter((id) => state.jobsById.has(id));
                if (state.activeJobId && !state.jobsById.has(state.activeJobId)) {
                    state.activeJobId = state.jobOrder[0] || null;
                    if (state.activeJobId) {
                        loadJobOutput(state.activeJobId);
                    }
                }
                if (typeof opts.onJobsSynced === "function") {
                    opts.onJobsSynced(state.jobOrder.map((id) => state.jobsById.get(id)).filter(Boolean));
                }
                renderAll();
                emitNotice("Cleared finished jobs", "info");
            } catch (_) {
                emitNotice("Couldn't clear finished jobs", "error");
            }
        };

        const deleteSingleJob = async (jobId) => {
            if (!jobId || !opts.canConnect()) return;
            try {
                const res = await fetch(apiUrl(`/jobs/${encodeURIComponent(jobId)}`), {
                    method: "DELETE",
                    headers: opts.getHeaders(),
                });
                if (!res.ok) {
                    const err = await res.json().catch(() => ({}));
                    emitNotice(extractApiError(err, "Couldn't remove job"), "error");
                    return;
                }
                removeJobState(jobId);
                state.jobOrder = state.jobOrder.filter((id) => id !== jobId);
                if (state.activeJobId === jobId) {
                    state.activeJobId = state.jobOrder[0] || null;
                    if (state.activeJobId) {
                        loadJobOutput(state.activeJobId);
                    }
                }
                if (typeof opts.onJobsSynced === "function") {
                    opts.onJobsSynced(state.jobOrder.map((id) => state.jobsById.get(id)).filter(Boolean));
                }
                renderAll();
            } catch (_) {
                emitNotice("Couldn't remove job", "error");
            }
        };

        const submitPromptInput = async () => {
            if (!opts.supportsInput || !state.activeJobId || state.promptSending) return;
            const inputEl = els["prompt-input"];
            if (!inputEl) return;
            const value = inputEl.value;
            const jobId = state.activeJobId;

            state.promptSending = true;
            renderPromptBar();

            try {
                const res = await fetch(apiUrl(`/jobs/${encodeURIComponent(jobId)}/input`), {
                    method: "POST",
                    headers: {
                        ...opts.getHeaders(),
                        "Content-Type": "application/json",
                    },
                    body: JSON.stringify({ data: value }),
                });
                if (res.ok) {
                    inputEl.value = "";
                    state.promptsByJob.delete(jobId);
                } else {
                    const err = await res.json().catch(() => ({}));
                    emitNotice(extractApiError(err, "Prompt expired"), "error");
                }
            } catch (_) {
                emitNotice("Couldn't send response", "error");
            } finally {
                state.promptSending = false;
                renderToolbar();
                renderJobList();
                renderPromptBar();
                renderNavStatus();
            }
        };

        const copyVisibleLogs = () => {
            if (!state.activeJobId) return;
            const bucket = state.logsByJob.get(state.activeJobId);
            if (!bucket) return;
            const text = bucket.lines
                .filter(lineMatchesFilter)
                .map((l) => l.plain)
                .join("\n");
            if (!text) {
                emitNotice("Nothing to copy", "info");
                return;
            }
            navigator.clipboard?.writeText(text).then(
                () => {
                    const copyBtn = els["copy-logs"];
                    if (copyBtn) {
                        if (state.copyResetTimer !== null) clearTimeout(state.copyResetTimer);
                        copyBtn.innerHTML = ICONS.check;
                        copyBtn.classList.add("text-emerald-400");
                        state.copyResetTimer = setTimeout(() => {
                            state.copyResetTimer = null;
                            if (els["copy-logs"]) {
                                els["copy-logs"].innerHTML = ICONS.copy;
                                els["copy-logs"].classList.remove("text-emerald-400");
                            }
                        }, 1500);
                    }
                },
                () => emitNotice("Couldn't copy to clipboard", "error")
            );
        };

        const toggleExpandDrawer = () => {
            const drawer = opts.drawerEl;
            if (!drawer) return;
            state.drawerExpanded = !state.drawerExpanded;
            drawer.classList.toggle("h-80", !state.drawerExpanded);
            drawer.classList.toggle("max-h-[55vh]", !state.drawerExpanded);
            drawer.classList.toggle("h-[65vh]", state.drawerExpanded);
            drawer.classList.toggle("max-h-[82vh]", state.drawerExpanded);
            drawer.classList.toggle("jc-drawer-expanded", state.drawerExpanded);
            if (els["toggle-expand"]) {
                els["toggle-expand"].setAttribute("aria-expanded", String(state.drawerExpanded));
            }
            renderToolbar();
        };

        const openDrawer = () => {
            state.drawerOpen = true;
            if (state.activeJobId) {
                state.unseenFailureIds.delete(state.activeJobId);
            }
            if (typeof opts.onRequestOpen === "function") {
                opts.onRequestOpen();
            }
            syncJobs("open");
            updatePollingSchedule();
            renderJobList();
            renderPromptBar();
            renderNavStatus();
        };

        const closeDrawer = () => {
            state.drawerOpen = false;
            clearCancelConfirm();
            if (typeof opts.onRequestClose === "function") {
                opts.onRequestClose();
            }
            renderToolbar();
            updatePollingSchedule();
        };

        const onVisibilityOrFocus = () => {
            if (typeof document !== "undefined" && document.visibilityState === "hidden") {
                return;
            }
            syncJobs("visibility");
        };

        const init = () => {
            buildDomShell();
            if (typeof window !== "undefined") {
                window.addEventListener("focus", onVisibilityOrFocus);
            }
            if (typeof document !== "undefined") {
                document.addEventListener("visibilitychange", onVisibilityOrFocus);
            }
            syncJobs("init");
            updatePollingSchedule();
        };

        const destroy = () => {
            state.destroyed = true;
            closeAllStreams();
            for (const timerId of state.reconnectTimers.values()) {
                clearTimeout(timerId);
            }
            state.reconnectTimers.clear();
            clearCancelConfirm();
            state.syncQueuedReason = null;
            if (state.copyResetTimer !== null) clearTimeout(state.copyResetTimer);
            if (state.activePollTimer !== null) clearInterval(state.activePollTimer);
            if (state.idlePollTimer !== null) clearInterval(state.idlePollTimer);
            if (state.durationTimer !== null) clearInterval(state.durationTimer);
            if (state.scrollRaf !== null) cancelAnimationFrame(state.scrollRaf);
            if (state.flushRaf !== null) cancelAnimationFrame(state.flushRaf);
            state.pendingLines = [];
            if (typeof window !== "undefined") {
                window.removeEventListener("focus", onVisibilityOrFocus);
            }
            if (typeof document !== "undefined") {
                document.removeEventListener("visibilitychange", onVisibilityOrFocus);
            }
        };

        return {
            init,
            destroy,
            syncJobs,
            setEventsConnected,
            selectJob,
            registerStartedJob,
            openDrawer,
            closeDrawer,
            toggleExpandDrawer,
            cancelJob,
            clearFinishedJobs,
            deleteSingleJob,
            getActiveJobId: () => state.activeJobId,
            getDrawerOpen: () => state.drawerOpen,
        };
    };

    const helpers = {
        escapeHtml,
        stripAnsi,
        formatAnsiLine,
        classifyLine,
        lineRowClass,
        defaultFormatJobTitle,
        formatRelativeTime,
        formatDuration,
        parseSseFrame,
    };

    createJobConsole._helpers = helpers;

    const target = typeof globalThis !== "undefined" ? globalThis : window;
    target.createJobConsole = createJobConsole;
    if (typeof module !== "undefined" && module.exports) {
        module.exports = { createJobConsole, helpers };
    }
})();
