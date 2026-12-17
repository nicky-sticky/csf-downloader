/**
 * CSF Settings & Configuration Store
 * Manages API connectivity, credentials, exclusions, and environment configuration.
 */

export function createSettingsStore(Alpine, showToast) {
    return {
        apiUrl: Alpine.$persist(
            window.location.hostname ? `${window.location.protocol}//${window.location.hostname}:58101` : ''
        ).as("csf_api_url"),
        apiKey: Alpine.$persist('').as("csf_api_key"),
        apiStatus: 'offline',
        cleanBuildsAfter: 1,
        purgeBuildsAfter: 0,

        // Modal visibility
        showSettings: false,
        showExcludes: false,
        excludesTab: 'global',
        excludesSelectedAppId: null,

        // Credentials
        githubToken: '',
        githubEnabled: true,
        manifestHubKey: '',
        manifestHubEnabled: true,
        hubcapDbKey: '',
        hubcapDbEnabled: true,
        ryuuKey: '',
        ryuuEnabled: true,

        // Exclusions
        excludes: {},

        getHeaders() {
            return this.apiKey
                ? { 'X-API-Key': this.apiKey, 'Content-Type': 'application/json' }
                : { 'Content-Type': 'application/json' };
        },

        async checkAPIStatus() {
            try {
                const res = await fetch(`${this.apiUrl}/api/v1/collection`, { headers: this.getHeaders() });
                if (res.ok || res.status === 304) {
                    this.apiStatus = 'online';
                    fetch(`${this.apiUrl}/api/v1/system/config`, { headers: this.getHeaders() })
                        .then(r => (r.ok ? r.json() : null))
                        .then(cfg => {
                            if (cfg && typeof cfg.clean_builds_after === 'number') {
                                this.cleanBuildsAfter = cfg.clean_builds_after;
                            }
                            if (cfg && typeof cfg.purge_builds_after === 'number') {
                                this.purgeBuildsAfter = cfg.purge_builds_after;
                            }
                        })
                        .catch(() => {});
                } else if (res.status === 403 || res.status === 401) {
                    this.apiStatus = 'authError';
                } else {
                    this.apiStatus = 'offline';
                }
            } catch {
                this.apiStatus = 'offline';
            }
        },

        async openSettings() {
            try {
                const res = await fetch(`${this.apiUrl}/api/v1/credentials`, { headers: this.getHeaders() });
                if (res.ok) {
                    const c = await res.json();
                    this.githubToken = c.github_token || '';
                    this.githubEnabled = c.github_enabled !== false;
                    this.manifestHubKey = c.manifesthub_api_key || '';
                    this.manifestHubEnabled = c.manifesthub_enabled !== false;
                    this.hubcapDbKey = c.hubcapdb_api_key || '';
                    this.hubcapDbEnabled = c.hubcapdb_enabled !== false;
                    this.ryuuKey = c.ryuu_api_key || '';
                    this.ryuuEnabled = c.ryuu_enabled !== false;
                }
            } catch (err) {
                console.error(err);
                showToast("Couldn't load settings", 'error');
            }
            this.showSettings = true;
        },

        async saveSettings() {
            try {
                const res = await fetch(`${this.apiUrl}/api/v1/credentials`, {
                    method: 'PUT',
                    headers: this.getHeaders(),
                    body: JSON.stringify({
                        github_token: this.githubToken,
                        github_enabled: this.githubEnabled,
                        manifesthub_api_key: this.manifestHubKey,
                        manifesthub_enabled: this.manifestHubEnabled,
                        hubcapdb_api_key: this.hubcapDbKey,
                        hubcapdb_enabled: this.hubcapDbEnabled,
                        ryuu_api_key: this.ryuuKey,
                        ryuu_enabled: this.ryuuEnabled,
                    }),
                });
                if (res.ok) {
                    showToast('Settings saved', 'info');
                    this.showSettings = false;
                } else {
                    const errData = await res.json().catch(() => ({}));
                    showToast(errData?.error?.message || "Couldn't save settings", 'error');
                }
            } catch {
                showToast("Couldn't reach server", 'error');
            }
        },

        getExcludesAppList(collection = {}) {
            const appDict = {};
            Object.values(collection || {}).forEach(app => {
                if (app.app_id) appDict[app.app_id.toString()] = app.app_name || `App ${app.app_id}`;
            });
            Object.entries(this.excludes || {}).forEach(([id, data]) => {
                if (id !== 'global' && data) {
                    if (!appDict[id] || data._appname) {
                        appDict[id] = data._appname || appDict[id] || `App ${id}`;
                    }
                }
            });
            return Object.entries(appDict)
                .map(([id, name]) => ({ id, name }))
                .sort((a, b) => a.name.localeCompare(b.name));
        },

        async openExcludes(collection = {}) {
            try {
                const res = await fetch(`${this.apiUrl}/api/v1/excludes`, { headers: this.getHeaders() });
                if (res.ok) {
                    const data = await res.json();
                    this.excludes = data || {};
                    const list = this.getExcludesAppList(collection);
                    if (list.length > 0 && !list.some(a => a.id === this.excludesSelectedAppId)) {
                        this.excludesSelectedAppId = list[0].id;
                    }
                    this.showExcludes = true;
                } else {
                    const errData = await res.json().catch(() => ({}));
                    showToast(errData?.error?.message || "Couldn't load exclusions", 'error');
                }
            } catch (err) {
                console.error('Failed to open excludes modal', err);
                showToast("Couldn't load exclusions", 'error');
            }
        },

        addExclusionRow(type, collection = {}) {
            if (type === 'global') {
                this.excludes.global = this.excludes.global || {};
                this.excludes.global[''] = '';
            } else if (type === 'app') {
                const id = this.excludesSelectedAppId;
                if (!id) return;
                this.excludes[id] = this.excludes[id] || {};
                this.excludes[id].common = this.excludes[id].common || {};
                const colApp = Object.values(collection || {}).find(g => String(g.app_id) === String(id));
                if (colApp && !this.excludes[id]._appname) {
                    this.excludes[id]._appname = colApp.app_name || '';
                }
                this.excludes[id].common[''] = '';
            }
        },

        removeExclusionRow(type, depotId) {
            if (type === 'global') {
                if (this.excludes.global) delete this.excludes.global[depotId];
            } else if (type === 'app') {
                const id = this.excludesSelectedAppId;
                if (this.excludes[id] && this.excludes[id].common) {
                    delete this.excludes[id].common[depotId];
                }
            }
        },

        sanitizeExcludes(excludes) {
            const clean = {};
            for (const [key, val] of Object.entries(excludes || {})) {
                if (key === 'global') {
                    clean.global = {};
                    for (const [depotId, reason] of Object.entries(val || {})) {
                        const cleanId = String(depotId).trim();
                        if (cleanId && /^\d+$/.test(cleanId)) {
                            clean.global[cleanId] = typeof reason === 'string' ? reason.trim() : reason;
                        }
                    }
                } else {
                    clean[key] = {};
                    if (val && typeof val === 'object') {
                        if (val._appname) clean[key]._appname = val._appname;
                        if (val.common && typeof val.common === 'object') {
                            clean[key].common = {};
                            for (const [depotId, reason] of Object.entries(val.common)) {
                                const cleanId = String(depotId).trim();
                                if (cleanId && /^\d+$/.test(cleanId)) {
                                    clean[key].common[cleanId] = typeof reason === 'string' ? reason.trim() : reason;
                                }
                            }
                        }
                    }
                }
            }
            return clean;
        },

        async saveExcludes() {
            try {
                const cleaned = this.sanitizeExcludes(this.excludes);
                const res = await fetch(`${this.apiUrl}/api/v1/excludes`, {
                    method: 'PUT',
                    headers: this.getHeaders(),
                    body: JSON.stringify(cleaned),
                });
                if (res.ok) {
                    this.excludes = cleaned;
                    showToast('Exclusions saved', 'info');
                    this.showExcludes = false;
                } else {
                    const errData = await res.json().catch(() => ({}));
                    showToast(errData?.error?.message || "Couldn't save exclusions", 'error');
                }
            } catch {
                showToast("Couldn't save exclusions", 'error');
            }
        },
    };
}
