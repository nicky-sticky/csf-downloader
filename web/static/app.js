import Alpine from 'alpinejs';
import persist from '@alpinejs/persist';

window.Alpine = Alpine;

import { createSettingsStore } from './store/settings.js';
import { createJobsStore } from './store/jobs.js';
import { createCollectionStore } from './store/collection.js';

Alpine.plugin(persist);

// ─────────────────────────────────────────────────────────────────────────────
// Utilities & Helpers
// ─────────────────────────────────────────────────────────────────────────────

const showToast = (message, type = "info") => {
    const text = typeof message === "string" ? message.trim() : String(message ?? "");
    if (!text) return () => {};
    let container = document.getElementById("toast-container");
    if (!container) {
        container = document.createElement("div");
        container.id = "toast-container";
        container.style.cssText = [
            "position:fixed", "bottom:1.5rem", "right:1.5rem", "z-index:9999",
            "display:flex", "flex-direction:column", "align-items:flex-end", "gap:0.5rem",
            "pointer-events:none",
        ].join(";");
        document.body.appendChild(container);
    }
    const colors = { info: "#334155", success: "#14532d", error: "#7f1d1d", warning: "#78350f" };
    const toast = document.createElement("div");
    toast.setAttribute("role", "status");
    toast.setAttribute("aria-live", "polite");
    toast.style.cssText = [
        `background:${colors[type] ?? colors.info}`, "color:#e2e8f0",
        "padding:0.65rem 1.1rem", "border-radius:0.5rem", "font-size:0.8rem",
        "box-shadow:0 4px 12px rgba(0,0,0,0.4)", "max-width:320px",
        "pointer-events:auto", "transition:opacity 0.3s ease",
    ].join(";");
    toast.textContent = text;
    container.appendChild(toast);
    let dismissed = false;
    const remove = () => {
        if (dismissed) return;
        dismissed = true;
        clearTimeout(timer);
        toast.style.opacity = "0";
        setTimeout(() => toast.remove(), 300);
    };
    const timer = setTimeout(remove, 3500);
    return remove;
};

window.showToast = showToast;

const csfHelpers = {
    getLatestBid(game) {
        const builds = game?.builds || {};
        const keys = Object.keys(builds);
        if (!keys.length) return null;
        return keys.sort((a, b) => (Number(b) || 0) - (Number(a) || 0))[0];
    },
    getLatestBuild(game) {
        const builds = game?.builds || {};
        const latestBid = this.getLatestBid(game);
        return latestBid ? builds[latestBid] : null;
    },
    getBuildState(game, bId) {
        if (!bId || !game || !game.builds) return null;
        return game.builds[bId] || null;
    },
    isLatestBuild(game, bId) {
        if (!game || !bId) return false;
        const latestBid = this.getLatestBid(game);
        return String(bId) === String(latestBid);
    },
    getManifestState(state) {
        if (state && state.manifests && typeof state.manifests === 'object') {
            return state.manifests;
        }
        if (state && 'harvested' in state) {
            return state;
        }
        return { harvested: false, healthy: null, archived: null };
    },
    getDepotState(state) {
        if (state && state.depots && typeof state.depots === 'object') {
            return state.depots;
        }
        if (state && 'downloaded' in state) {
            return state;
        }
        return { downloaded: false, healthy: null, archived: null };
    },
    isManifestHealthy(state) {
        const m = this.getManifestState(state);
        return m.healthy === true;
    },
    needsManifestForce(state) {
        const m = this.getManifestState(state);
        return Boolean(m.harvested && m.healthy !== true);
    },
    isDepotHealthy(state) {
        const d = this.getDepotState(state);
        return d.healthy === true;
    },
    needsDepotForce(state) {
        const d = this.getDepotState(state);
        return Boolean(d.downloaded && d.healthy !== true);
    },
    isOlderBuildArchived(game, bId) {
        if (!game || !bId || this.isLatestBuild(game, bId)) return false;
        const state = this.getBuildState(game, bId) || {};
        const m = this.getManifestState(state);
        const d = this.getDepotState(state);
        return m.archived === true && d.archived === true;
    },
    isArchived(state) {
        state = state || {};
        const m = this.getManifestState(state);
        const d = this.getDepotState(state);
        return m.archived === true && d.archived === true;
    },
    isRowHidden(state, game = null, bId = null) {
        if (game && bId) {
            return this.isOlderBuildArchived(game, bId);
        }
        return this.isArchived(state);
    },
    isFullyArchived(state, game = null, bId = null) {
        return this.isRowHidden(state, game, bId);
    },
    getStatusPillClass(healthy, processed, type, archived) {
        if (archived) return 'badge-neutral opacity-70';
        if (healthy === true) return 'badge-success';
        if (healthy === false) return 'badge-error';
        if (processed) return 'badge-warning';
        return 'badge-error';
    },
    getStatusPillLabel(healthy, processed, type, archived) {
        if (healthy === true) return 'HEALTHY';
        if (healthy === false) return 'UNHEALTHY';
        if (processed) return type === 'M' ? 'HARVESTED' : 'DOWNLOADED';
        return 'MISSING';
    },
    getManifestStatus(game, bId) {
        const s = this.getBuildState(game, bId);
        const m = this.getManifestState(s);
        const healthy = m.healthy;
        const processed = m.harvested;
        const archived = m.archived === true;
        return {
            cls: this.getStatusPillClass(healthy, processed, 'M', archived),
            label: this.getStatusPillLabel(healthy, processed, 'M', archived)
        };
    },
    getDepotStatus(game, bId) {
        const s = this.getBuildState(game, bId);
        const d = this.getDepotState(s);
        const healthy = d.healthy;
        const processed = d.downloaded;
        const archived = d.archived === true;
        return {
            cls: this.getStatusPillClass(healthy, processed, 'D', archived),
            label: this.getStatusPillLabel(healthy, processed, 'D', archived)
        };
    },
    getPrimaryAction(stats, hasBuilds = true) {
        if (!hasBuilds) return { action: 'harvest', label: 'HARVEST MANIFESTS', cls: 'btn-warning' };
        stats = stats || {};
        const m = this.getManifestState(stats);
        const d = this.getDepotState(stats);

        // 1. Manifest Stage (Prerequisite for depots)
        if (!m.harvested || m.healthy === false) {
            if (m.archived) {
                return { action: 'unarchive_manifest', label: 'UNARCHIVE MANIFESTS', cls: 'btn-warning' };
            }
            return { action: 'harvest', label: 'HARVEST MANIFESTS', cls: 'btn-warning' };
        }
        if (!this.isManifestHealthy(m)) {
            if (m.archived) {
                return { action: 'unarchive_manifest', label: 'UNARCHIVE MANIFESTS', cls: 'btn-warning' };
            }
            return { action: 'filter', label: 'FILTER MANIFESTS', cls: 'btn-warning' };
        }

        // 2. Depots Stage (Manifest is HEALTHY)
        if (!d.downloaded || d.healthy === false) {
            if (d.archived) {
                return { action: 'unarchive_depots', label: 'UNARCHIVE DEPOTS', cls: 'btn-warning' };
            }
            return { action: 'download', label: 'DOWNLOAD DEPOTS', cls: 'btn-success' };
        }
        return { action: 'verify', label: 'VERIFY DEPOTS', cls: 'btn-info' };
    }
};
window.csfHelpers = csfHelpers;

// ─────────────────────────────────────────────────────────────────────────────
// Reusable Alpine Components
// ─────────────────────────────────────────────────────────────────────────────

Alpine.data("gameActionMenu", (gameOrId, buildId = null, isLatest = true, slug = null) => {
    const appId = String(typeof gameOrId === 'object' ? gameOrId?.app_id : gameOrId);
    return {
        appId,
        slug,
        _fallbackGame: typeof gameOrId === 'object' ? gameOrId : null,
        _buildId: buildId,
        isLatest,
        closeDropdown() {
            if (this.$el && this.$el.tagName === 'DETAILS') {
                this.$el.removeAttribute('open');
            } else {
                this.$el?.closest('details')?.removeAttribute('open');
            }
        },
        get game() {
            const coll = Alpine.store("collection")?.collection || Alpine.store("csf")?.collection || {};
            if (this.slug && coll[this.slug]) return coll[this.slug];
            const found = Object.values(coll).find(g => String(g.app_id) === String(this.appId));
            return found || this._fallbackGame || {};
        },
        get buildId() {
            return this._buildId ?? Alpine.store("csf").gridBid(this.game);
        },
        get isFirst() {
            return this.isLatest;
        },
        get buildState() {
            return (this.buildId && this.game.builds) ? this.game.builds[this.buildId] : {};
        },
        get manifests() {
            return csfHelpers.getManifestState(this.buildState);
        },
        get depots() {
            return csfHelpers.getDepotState(this.buildState);
        },
        get isManifestHealthy() {
            return csfHelpers.isManifestHealthy(this.manifests);
        },
        get needsManifestForce() {
            return csfHelpers.needsManifestForce(this.manifests);
        },
        get isDepotHealthy() {
            return csfHelpers.isDepotHealthy(this.depots);
        },
        get needsDepotForce() {
            return csfHelpers.needsDepotForce(this.depots);
        },
        syncSteam() {
            this.closeDropdown();
            Alpine.store("csf").syncSteam(this.game.app_id);
        },
        harvestManifests() {
            this.closeDropdown();
            Alpine.store("csf").harvestManifests(this.game.app_id);
        },
        filterManifests() {
            this.closeDropdown();
            Alpine.store("csf").filterManifests(this.game.app_id, this.buildId);
        },
        downloadDepots() {
            this.closeDropdown();
            Alpine.store("csf").downloadDepots(this.game.app_id, this.buildId);
        },
        verifyDepots(clean = true) {
            this.closeDropdown();
            Alpine.store("csf").verifyDepots(this.game.app_id, this.buildId, clean);
        },
        archiveManifests(archive) {
            this.closeDropdown();
            Alpine.store("csf").setArchive(this.game.app_id, this.buildId, true, false, archive);
        },
        archiveDepots(archive) {
            this.closeDropdown();
            Alpine.store("csf").setArchive(this.game.app_id, this.buildId, false, true, archive);
        },
        deleteManifests() {
            this.closeDropdown();
            Alpine.store("csf").deleteArtifacts(this.game.app_id, this.buildId, true, false);
        },
        deleteDepots() {
            this.closeDropdown();
            Alpine.store("csf").deleteArtifacts(this.game.app_id, this.buildId, false, true);
        },
        clean() {
            this.closeDropdown();
            if (this.isFirst) {
                Alpine.store("csf").cleanBuilds(this.game.app_id);
            } else {
                Alpine.store("csf").cleanBuilds(this.game.app_id, this.buildId);
            }
        },
        purgeBuild() {
            this.closeDropdown();
            Alpine.store("csf").purgeBuild(this.game.app_id, this.buildId);
        },
        purgeGame() {
            this.closeDropdown();
            Alpine.store("csf").purgeGame(this.game.app_id);
        }
    };
});

// ─────────────────────────────────────────────────────────────────────────────
// UI App Store
// ─────────────────────────────────────────────────────────────────────────────

Alpine.store("app", {
    isLight: Alpine.$persist(false).as("app_is_light"),
    viewMode: Alpine.$persist("grid").as("app_view_mode"),

    init() {
        Alpine.effect(() => {
            document.documentElement.setAttribute("data-theme", this.isLight ? "light" : "dark");
        });
    }
});

// ─────────────────────────────────────────────────────────────────────────────
// Domain Stores: Settings, Jobs, Collection
// ─────────────────────────────────────────────────────────────────────────────

const settingsStore = createSettingsStore(Alpine, showToast);
const jobsStore = createJobsStore(Alpine, showToast);
const collectionStore = createCollectionStore(Alpine, showToast, csfHelpers);

Alpine.store("settings", settingsStore);
Alpine.store("jobs", jobsStore);
Alpine.store("collection", collectionStore);

// ─────────────────────────────────────────────────────────────────────────────
// Unified CSF Store (Facade & Orchestrator)
// ─────────────────────────────────────────────────────────────────────────────

Alpine.store("csf", {
    // Domain Store References
    _settings: settingsStore,
    _jobs: jobsStore,
    _collection: collectionStore,

    // --- Settings & Connection State ---
    get apiUrl() { return this._settings.apiUrl; },
    set apiUrl(val) { this._settings.apiUrl = val; },
    get apiKey() { return this._settings.apiKey; },
    set apiKey(val) { this._settings.apiKey = val; },
    get apiStatus() { return this._settings.apiStatus; },
    set apiStatus(val) { this._settings.apiStatus = val; },
    get cleanBuildsAfter() { return this._settings.cleanBuildsAfter; },
    set cleanBuildsAfter(val) { this._settings.cleanBuildsAfter = val; },
    get purgeBuildsAfter() { return this._settings.purgeBuildsAfter; },
    set purgeBuildsAfter(val) { this._settings.purgeBuildsAfter = val; },
    get showSettings() { return this._settings.showSettings; },
    set showSettings(val) { this._settings.showSettings = val; },
    get showExcludes() { return this._settings.showExcludes; },
    set showExcludes(val) { this._settings.showExcludes = val; },
    get excludesTab() { return this._settings.excludesTab; },
    set excludesTab(val) { this._settings.excludesTab = val; },
    get excludesSelectedAppId() { return this._settings.excludesSelectedAppId; },
    set excludesSelectedAppId(val) { this._settings.excludesSelectedAppId = val; },
    get githubToken() { return this._settings.githubToken; },
    set githubToken(val) { this._settings.githubToken = val; },
    get githubEnabled() { return this._settings.githubEnabled; },
    set githubEnabled(val) { this._settings.githubEnabled = val; },
    get manifestHubKey() { return this._settings.manifestHubKey; },
    set manifestHubKey(val) { this._settings.manifestHubKey = val; },
    get manifestHubEnabled() { return this._settings.manifestHubEnabled; },
    set manifestHubEnabled(val) { this._settings.manifestHubEnabled = val; },
    get hubcapDbKey() { return this._settings.hubcapDbKey; },
    set hubcapDbKey(val) { this._settings.hubcapDbKey = val; },
    get hubcapDbEnabled() { return this._settings.hubcapDbEnabled; },
    set hubcapDbEnabled(val) { this._settings.hubcapDbEnabled = val; },
    get ryuuKey() { return this._settings.ryuuKey; },
    set ryuuKey(val) { this._settings.ryuuKey = val; },
    get ryuuEnabled() { return this._settings.ryuuEnabled; },
    set ryuuEnabled(val) { this._settings.ryuuEnabled = val; },
    get excludes() { return this._settings.excludes; },
    set excludes(val) { this._settings.excludes = val; },

    getHeaders() { return this._settings.getHeaders(); },
    checkAPIStatus() { return this._settings.checkAPIStatus(); },
    openSettings() { return this._settings.openSettings(); },
    saveSettings() { return this._settings.saveSettings(); },
    openExcludes() { return this._settings.openExcludes(this._collection.collection); },
    saveExcludes() { return this._settings.saveExcludes(); },
    addExclusionRow(type) { return this._settings.addExclusionRow(type, this._collection.collection); },
    removeExclusionRow(type, depotId) { return this._settings.removeExclusionRow(type, depotId); },
    getExcludesAppList() { return this._settings.getExcludesAppList(this._collection.collection); },

    // --- Jobs ---
    triggerTask(action, appId = null, force = false, buildId = null, extra = {}) {
        return this._jobs.triggerTask(action, appId, force, buildId, {
            cleanAfter: this._settings.cleanBuildsAfter,
            purgeAfter: this._settings.purgeBuildsAfter,
            ...extra,
            apiUrl: this._settings.apiUrl,
            headers: this._settings.getHeaders(),
            onScan: () => this.fetchCollection()
        });
    },

    // --- Collection State & Navigation ---
    get collection() { return this._collection.collection; },
    set collection(val) { this._collection.collection = val; },
    get stats() { return this._collection.stats; },
    get sortedCollection() { return this._collection.sortedCollection; },
    get searchQuery() { return this._collection.searchQuery; },
    set searchQuery(val) { this._collection.searchQuery = val; },
    get sort() { return this._collection.sort; },
    set sort(val) { this._collection.sort = val; },
    get statusFilter() { return this._collection.statusFilter; },
    set statusFilter(val) { this._collection.statusFilter = val; },
    get showArchived() { return this._collection.showArchived; },
    set showArchived(val) { this._collection.showArchived = val; },
    get showAddGame() { return this._collection.showAddGame; },
    set showAddGame(val) { this._collection.showAddGame = val; },
    get addGameAppId() { return this._collection.addGameAppId; },
    set addGameAppId(val) { this._collection.addGameAppId = val; },
    get lastSyncTime() { return this._collection.lastSyncTime; },
    set lastSyncTime(val) { this._collection.lastSyncTime = val; },
    get viewMode() { return Alpine.store("app").viewMode; },
    set viewMode(val) { Alpine.store("app").viewMode = val; },

    // Collection Operations
    fetchCollection() {
        return this._collection.fetchCollection(this._settings.apiUrl, this._settings.getHeaders());
    },
    buildBids(game) { return this._collection.buildBids(game); },
    gridBid(game) { return this._collection.gridBid(game); },
    getPrimaryAction(game, bId = null) { return this._collection.getPrimaryAction(game, bId); },
    handlePrimaryAction(game, bId = null) {
        return this._collection.handlePrimaryAction(game, bId, {
            jobsStore: this._jobs,
            settingsStore: this._settings
        });
    },

    // Task Actions
    syncSteam(appId = null) {
        return this.triggerTask('sync', appId, true);
    },
    harvestManifests(appId = null) {
        return this.triggerTask('harvest', appId, true);
    },
    filterManifests(appId = null, bId = null) {
        return this.triggerTask('filter', appId, true, bId);
    },
    downloadDepots(appId = null, bId = null) {
        return this.triggerTask('download', appId, true, bId);
    },
    verifyDepots(appId = null, bId = null, clean = true) {
        return this.triggerTask('verify', appId, true, bId, { clean });
    },
    setArchive(appId, bId, manifests, depots, archive) {
        return this._collection.setArchive(appId, bId, manifests, depots, archive, { settingsStore: this._settings });
    },
    deleteArtifacts(appId, bId, manifests, depots) {
        return this._collection.deleteArtifacts(appId, bId, manifests, depots, { settingsStore: this._settings });
    },
    cleanBuilds(appId = null, bId = null) {
        return this._collection.cleanBuilds(appId, bId, { jobsStore: this._jobs, settingsStore: this._settings });
    },
    addGame() {
        return this._collection.addGame(this._settings.apiUrl, this._settings.getHeaders());
    },
    purgeBuild(appId, buildId) {
        return this._collection.purgeBuild(appId, buildId, { apiUrl: this._settings.apiUrl, headers: this._settings.getHeaders() });
    },
    purgeGame(appId) {
        return this._collection.purgeGame(appId, { apiUrl: this._settings.apiUrl, headers: this._settings.getHeaders() });
    },

    // Lifecycle Init
    async init() {
        await this.checkAPIStatus();
        if (this.apiStatus === 'online') {
            await this.fetchCollection();
        }

        // Auto-refresh when tab gains focus or periodically (every 30s)
        window.addEventListener('focus', () => {
            if (this.apiStatus === 'online') {
                this.fetchCollection();
            }
        });
        setInterval(() => {
            if (this.apiStatus === 'online' && document.visibilityState === 'visible') {
                this.fetchCollection();
            }
        }, 30000);
    }
});

export default Alpine;
export { Alpine };
