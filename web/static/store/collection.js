/**
 * CSF Collection & Library Store
 * Manages game collection tracking, filtering, sorting, retention, and artifact actions.
 */

export function createCollectionStore(Alpine, showToast, csfHelpers) {
    return {
        collection: {},
        sort: Alpine.$persist('app_name').as("csf_sort_mode"),
        searchQuery: '',
        showArchived: Alpine.$persist(false).as("csf_show_archived"),
        lastSyncTime: null,
        showAddGame: false,
        addGameAppId: '',
        statusFilter: 'all',

        get stats() {
            let mHealthy = 0, mUnhealthy = 0, mMissing = 0;
            let dHealthy = 0, dUnhealthy = 0, dMissing = 0;
            const values = Object.values(this.collection || {});
            for (const game of values) {
                const latestBuild = this.gridBid(game);
                const stats = latestBuild ? game.builds[latestBuild] : {};
                const m = csfHelpers.getManifestState(stats);
                const d = csfHelpers.getDepotState(stats);

                // Manifests
                if (csfHelpers.isManifestHealthy(m)) mHealthy++;
                else if (m.healthy === false) mUnhealthy++;
                else mMissing++;

                // Depots
                if (csfHelpers.isDepotHealthy(d)) dHealthy++;
                else if (d.healthy === false) dUnhealthy++;
                else dMissing++;
            }
            return {
                mHealthy, mUnhealthy, mMissing,
                dHealthy, dUnhealthy, dMissing,
                lastSync: this.lastSyncTime || '--:--:--'
            };
        },

        matchesStatusFilter(game) {
            if (!this.statusFilter || this.statusFilter === 'all') return true;
            const latestBuild = this.gridBid(game);
            const state = latestBuild ? game.builds[latestBuild] : {};
            const m = csfHelpers.getManifestState(state);
            const d = csfHelpers.getDepotState(state);
            if (this.statusFilter === 'healthy') {
                return csfHelpers.isManifestHealthy(m) && csfHelpers.isDepotHealthy(d);
            }
            if (this.statusFilter === 'unhealthy') {
                return m.healthy === false || d.healthy === false;
            }
            if (this.statusFilter === 'missing_manifests') {
                return !csfHelpers.isManifestHealthy(m) && m.healthy !== false;
            }
            if (this.statusFilter === 'missing_depots') {
                return !csfHelpers.isDepotHealthy(d) && d.healthy !== false;
            }
            return true;
        },

        get sortedCollection() {
            const query = (this.searchQuery || '').toLowerCase();
            const entries = Object.entries(this.collection || {}).filter(([id, g]) => {
                const matchesQuery = !query || g.app_name?.toLowerCase().includes(query) || id.includes(query);
                return matchesQuery && this.matchesStatusFilter(g);
            });

            if (this.sort === 'app_name') {
                entries.sort((a, b) => (a[1].app_name || '').localeCompare(b[1].app_name || ''));
            } else if (this.sort === 'app_name_desc') {
                entries.sort((a, b) => (b[1].app_name || '').localeCompare(a[1].app_name || ''));
            } else if (this.sort === 'app_id') {
                entries.sort((a, b) => parseInt(a[1].app_id || 0) - parseInt(b[1].app_id || 0));
            } else if (this.sort === 'app_id_desc') {
                entries.sort((a, b) => parseInt(b[1].app_id || 0) - parseInt(a[1].app_id || 0));
            }
            return entries;
        },

        // Helper: Builds honoring the show/hide archived toggle in list view
        buildBids(game) {
            const keys = Object.keys(game.builds || {});
            if (!keys.length) return [null];
            const sorted = keys.sort((a, b) => (Number(b) || 0) - (Number(a) || 0));
            if (this.showArchived) return sorted;
            const [latest, ...oldBuilds] = sorted;
            const visibleOldBuilds = oldBuilds.filter((k) => !csfHelpers.isOlderBuildArchived(game, k));
            return [latest, ...visibleOldBuilds];
        },

        // Helper: Grid cards always display the latest build regardless of list toggle
        gridBid(game) {
            const keys = Object.keys(game.builds || {});
            if (!keys.length) return null;
            return keys.sort((a, b) => (Number(b) || 0) - (Number(a) || 0))[0];
        },

        getPrimaryAction(game, bId = null) {
            const keys = Object.keys(game.builds || {}).sort((a, b) => (Number(b) || 0) - (Number(a) || 0));
            let stats = null;
            const targetBid = bId || this.gridBid(game) || (keys.length ? keys[0] : null);
            if (targetBid && game.builds) {
                stats = game.builds[targetBid];
            }
            return csfHelpers.getPrimaryAction(stats, keys.length > 0);
        },

        handlePrimaryAction(game, bId = null, { jobsStore, settingsStore } = {}) {
            const act = this.getPrimaryAction(game, bId);
            const targetBid = bId || this.gridBid(game) || (Object.keys(game.builds || {})[0] || null);
            if (act.action === 'unarchive_manifest') {
                return this.setArchive(game.app_id, targetBid, true, false, false, { settingsStore });
            }
            if (act.action === 'unarchive_depots') {
                return this.setArchive(game.app_id, targetBid, false, true, false, { settingsStore });
            }
            return jobsStore.triggerTask(act.action, game.app_id, false, targetBid, {
                apiUrl: settingsStore.apiUrl,
                headers: settingsStore.getHeaders(),
                onScan: () => this.fetchCollection(settingsStore.apiUrl, settingsStore.getHeaders())
            });
        },

        // =========================================================================
        // Collection & Discovery Operations
        // =========================================================================

        async fetchCollection(apiUrl, headers) {
            try {
                const res = await fetch(`${apiUrl}/api/v1/collection`, { headers, cache: 'no-store' });
                if (!res.ok) return;
                this.collection = await res.json();
                this.lastSyncTime = new Date().toLocaleTimeString();
            } catch (err) {
                console.error('Collection fetch failed', err);
            }
        },

        async addGame(apiUrl, headers) {
            const id = this.addGameAppId.trim();
            if (!id) return;
            try {
                const res = await fetch(`${apiUrl}/api/v1/collection/games`, {
                    method: 'POST',
                    headers,
                    body: JSON.stringify({ app_id: id }),
                });
                if (res.ok) {
                    this.addGameAppId = '';
                    this.showAddGame = false;
                    showToast('App added to collection', 'info');
                    await this.fetchCollection(apiUrl, headers);
                } else {
                    const errData = await res.json().catch(() => ({}));
                    showToast(errData?.error?.message || 'Failed to add app', 'error');
                }
            } catch {
                showToast('Connection failed', 'error');
            }
        },

        async purgeGame(appId, { settingsStore, apiUrl, headers } = {}) {
            const url = settingsStore?.apiUrl || apiUrl;
            const hdrs = settingsStore?.getHeaders ? settingsStore.getHeaders() : headers;
            const game = this.collection ? Object.values(this.collection).find(g => String(g.app_id) === String(appId)) : null;
            const appName = game ? game.app_name : `App ID ${appId}`;
            if (!confirm(`Permanently delete all files and tracking data for ${appName}? This action cannot be undone.`)) return;
            const dismiss = showToast(`Deleting all files and tracking data for ${appName}`, 'info');
            try {
                const res = await fetch(`${url}/api/v1/collection/games/${encodeURIComponent(appId)}?purge=true`, {
                    method: 'DELETE',
                    headers: hdrs,
                });
                dismiss?.();
                if (res.ok) {
                    showToast(`Permanently deleted all files and tracking data for ${appName}`, 'info');
                    await this.fetchCollection(url, hdrs);
                } else {
                    const errData = await res.json().catch(() => ({}));
                    showToast(errData?.error?.message || `Failed to purge ${appName}`, 'error');
                }
            } catch {
                dismiss?.();
                showToast(`Failed to purge ${appName}`, 'error');
            }
        },

        async purgeBuild(appId, buildId, { settingsStore, apiUrl, headers } = {}) {
            const url = settingsStore?.apiUrl || apiUrl;
            const hdrs = settingsStore?.getHeaders ? settingsStore.getHeaders() : headers;
            const game = this.collection ? Object.values(this.collection).find(g => String(g.app_id) === String(appId)) : null;
            const appName = game ? game.app_name : `App ID ${appId}`;
            if (!confirm(`Permanently delete all files and tracking data for build ${buildId} of ${appName}? This action cannot be undone.`)) return;
            const dismiss = showToast(`Deleting all files and tracking data for build ${buildId} of ${appName}`, 'info');
            try {
                const res = await fetch(
                    `${url}/api/v1/collection/games/${encodeURIComponent(appId)}/builds/${encodeURIComponent(buildId)}?purge=true`,
                    {
                        method: 'DELETE',
                        headers: hdrs,
                    }
                );
                dismiss?.();
                if (res.ok) {
                    showToast(`Permanently deleted all files and tracking data for build ${buildId} of ${appName}`, 'info');
                    await this.fetchCollection(url, hdrs);
                } else {
                    const errData = await res.json().catch(() => ({}));
                    showToast(errData?.error?.message || `Failed to purge build ${buildId} of ${appName}`, 'error');
                }
            } catch {
                dismiss?.();
                showToast(`Failed to purge build ${buildId} of ${appName}`, 'error');
            }
        },

        // =========================================================================
        // Retention & Archiving Operations
        // =========================================================================

        async setArchive(appId, buildId, manifests, depots, archive, { settingsStore } = {}) {
            const dims = [];
            if (manifests) dims.push('Manifests');
            if (depots) dims.push('Depots');
            const target = dims.join(' + ') || 'Build';
            try {
                const base = `${settingsStore.apiUrl}/api/v1/collection/games/${encodeURIComponent(appId)}/archive`;
                let res;
                if (archive) {
                    res = await fetch(base, {
                        method: 'POST',
                        headers: settingsStore.getHeaders(),
                        body: JSON.stringify({ build_id: buildId, manifests: !!manifests, depots: !!depots }),
                    });
                } else {
                    const params = new URLSearchParams({
                        manifests: String(!!manifests),
                        depots: String(!!depots),
                    });
                    if (buildId !== null && buildId !== undefined && buildId !== '') {
                        params.set('build_id', String(buildId));
                    }
                    res = await fetch(`${base}?${params.toString()}`, {
                        method: 'DELETE',
                        headers: settingsStore.getHeaders(),
                    });
                }
                if (!res.ok) {
                    const errData = await res.json().catch(() => ({}));
                    showToast(
                        errData?.error?.message || `Failed to ${archive ? 'archive' : 'unarchive'} ${target.toLowerCase()} for build ${buildId}`,
                        'error'
                    );
                    return;
                }
                showToast(`${archive ? 'Archived' : 'Unarchived'} ${target.toLowerCase()} for build ${buildId}`, 'info');
                await this.fetchCollection(settingsStore.apiUrl, settingsStore.getHeaders());
            } catch {
                showToast('Connection failed', 'error');
            }
        },

        async cleanBuilds(appId, buildId = null, { jobsStore, settingsStore } = {}) {
            const game = this.collection ? Object.values(this.collection).find(g => String(g.app_id) === String(appId)) : null;
            const appName = game ? game.app_name : `App ID ${appId}`;

            if (buildId) {
                if (!confirm(`Clean Build ${buildId} for ${appName}? This will archive manifests and delete unarchived depots.`)) return;
                await jobsStore.triggerTask('clean', appId, false, buildId, {
                    apiUrl: settingsStore.apiUrl,
                    headers: settingsStore.getHeaders(),
                    onScan: () => this.fetchCollection(settingsStore.apiUrl, settingsStore.getHeaders())
                });
            } else {
                const n = settingsStore?.cleanBuildsAfter ?? 1;
                const p = settingsStore?.purgeBuildsAfter ?? 0;
                let prompt = `Clean old builds for ${appName}? This will archive manifests and delete unarchived depots older than the newest ${n} healthy builds.`;
                if (p > 0) {
                    prompt = `Clean old builds for ${appName}? This will archive manifests and delete unarchived depots older than the newest ${n} healthy builds, and permanently purge all files and tracking older than the newest ${p} healthy builds.`;
                }
                if (!confirm(prompt)) return;
                await jobsStore.triggerTask('clean', appId, false, null, {
                    apiUrl: settingsStore.apiUrl,
                    headers: settingsStore.getHeaders(),
                    onScan: () => this.fetchCollection(settingsStore.apiUrl, settingsStore.getHeaders())
                });
            }
        },

        async deleteArtifacts(appId, buildId, manifests, depots, { settingsStore, apiUrl, headers } = {}) {
            const item = manifests ? 'manifest' : 'depot';
            if (!confirm(`Delete ${item} files for build ${buildId}? This action will retain tracking data.`)) return;
            const dismiss = showToast(`Deleting ${item} files for build ${buildId}`, 'info');
            try {
                const url = settingsStore?.apiUrl || apiUrl;
                const hdrs = settingsStore?.getHeaders ? settingsStore.getHeaders() : headers;
                const params = new URLSearchParams({
                    manifests: String(!!manifests),
                    depots: String(!!depots),
                });
                const res = await fetch(
                    `${url}/api/v1/collection/games/${encodeURIComponent(appId)}/builds/${encodeURIComponent(buildId)}/artifacts?${params.toString()}`,
                    {
                        method: 'DELETE',
                        headers: hdrs,
                    }
                );
                dismiss?.();
                if (res.ok) {
                    showToast(`Deleted ${item} files for build ${buildId}`, 'info');
                    await this.fetchCollection(url, hdrs);
                } else {
                    const errData = await res.json().catch(() => ({}));
                    showToast(errData?.error?.message || `Failed to delete ${item} files for build ${buildId}`, 'error');
                }
            } catch {
                dismiss?.();
                showToast('Connection failed', 'error');
            }
        }
    };
}
