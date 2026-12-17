/* ═══════════════════════════════════════════════════════════
   VPX Manager for ES-DE — SPA Router & App Bootstrap  
   ═══════════════════════════════════════════════════════════ */

const App = {
    pages: {
        dashboard: DashboardPage,
        tables: TablesPage,
        upload: UploadPage,
        media: null, // Handled by TablesPage
        resources: ResourcesPage,
        settings: SettingsPage,
        "media-preferences": MediaPreferencesPage,
        patches: null, // Handled by ToolsPage
        tools: ToolsPage,
        "vbs-manager": VbsManagerPage,
        "ini-manager": IniManagerPage,
        "puppack-manager": typeof PupPackManagerPage !== 'undefined' ? PupPackManagerPage : null,
        manuals: ManualsPage,
    },

    currentPage: null,
    lastValidHash: 'dashboard',

    async init() {
        Nav.init();
        if (typeof SetupWizard !== 'undefined') SetupWizard.init();
        
        // Use a flag to prevent rapid-fire hash changes from UI interactions
        this.isNavigating = false;
        
        window.addEventListener('hashchange', (e) => {
            if (this.ignoreNextHashChange) {
                this.ignoreNextHashChange = false;
                return;
            }
            this.route();
        });

        // Global click interceptor to prevent any non-link button from triggering unwanted hash changes
        document.addEventListener('click', (e) => {
            const btn = e.target.closest('button');
            if (btn && btn.type === 'button') {
                // If it's a button, we want to ensure it doesn't accidentally trigger a hash change
                // unless it was intentionally designed to do so (like the Nav links).
                // We no longer use stopPropagation here as it blocks the button's own handlers.
                if (btn.classList.contains('nav-link')) {
                    return;
                }
            }
        });

        this.route();
        this.updateVersion();
    },

    async updateVersion() {
        try {
            const res = await fetch('/api/system/status');
            const info = await res.json();
            const el = document.querySelector('.sidebar-version');
            if (el) {
                const os = info.platform === 'darwin' ? 'macOS' : (info.platform === 'linux' ? 'Linux' : info.platform);
                const versionPrefix = (info.version && !info.version.toLowerCase().startsWith('v') && !isNaN(info.version.charAt(0))) ? 'v' : '';
                el.textContent = `${versionPrefix}${info.version} · ${os}`;
            }
        } catch (e) {
            console.error('Failed to load version', e);
        }
    },

    route() {
        const hash = window.location.hash.replace('#', '') || 'dashboard';

        const unmountCurrent = () => {
            if (this.currentPage) {
                const oldPage = this.pages[this.currentPage];
                if (oldPage && typeof oldPage.unmount === 'function') {
                    oldPage.unmount();
                }
            }
            // Close any injected slide-in panels that belong to specific pages
            const layoutPanel = document.getElementById('puppack-layout-panel');
            if (layoutPanel) {
                layoutPanel.classList.remove('open');
                layoutPanel.remove();
            }
        };

        const reanimate = () => {
            const container = document.getElementById('page-container');
            if (container) {
                container.style.animation = 'none';
                container.offsetHeight; // trigger reflow
                container.style.animation = '';
            }
        };

        // Handle tables/{tableId} route
        const tablesMatch = hash.match(/^tables\/(\d+)$/);
        if (tablesMatch) {
            unmountCurrent();
            this.currentPage = 'tables';
            this.lastValidHash = hash;
            Nav.setActive('tables');
            reanimate();
            
            // Render tables page then show detail
            TablesPage.render().then(() => {
                TablesPage.showDetail(parseInt(tablesMatch[1]));
            });
            return;
        }

        // Handle media/{tableId} route
        const mediaMatch = hash.match(/^media\/(\d+)$/);
        if (mediaMatch) {
            unmountCurrent();
            this.currentPage = 'tables';
            this.lastValidHash = hash;
            Nav.setActive('tables');
            reanimate();
            
            // Render tables page then show media detail
            TablesPage.state.view = 'media';
            TablesPage.render().then(() => {
                TablesPage.showMediaDetail(parseInt(mediaMatch[1]));
            });
            return;
        }

        // Handle upload-to/{tableId} route
        const uploadMatch = hash.match(/^upload-to\/(\d+)$/);
        if (uploadMatch) {
            unmountCurrent();
            this.currentPage = 'upload';
            this.lastValidHash = hash;
            Nav.setActive('upload');
            reanimate();
            
            UploadPage.renderAddFiles(parseInt(uploadMatch[1]));
            return;
        }

        // Handle vbs-manager/{tableId} route
        const vbsMatch = hash.match(/^vbs-manager\/(\d+)$/);
        if (vbsMatch) {
            unmountCurrent();
            this.currentPage = 'vbs-manager';
            this.lastValidHash = hash;
            Nav.setActive('vbs-manager');
            reanimate();
            VbsManagerPage.render(parseInt(vbsMatch[1]));
            return;
        }

        // Handle tables sub-views (deep linking)
        const tablesViewMatch = hash.match(/^tables\/(list|grid|media)$/);
        if (tablesViewMatch) {
            unmountCurrent();
            const view = tablesViewMatch[1];
            const viewMap = { 'list': 'table', 'grid': 'card', 'media': 'media' };
            TablesPage.state.view = viewMap[view];
            this.currentPage = 'tables';
            this.lastValidHash = hash;
            Nav.setActive('tables');
            reanimate();
            
            TablesPage.render();
            return;
        }

        // Handle ini-manager/{tableId} route
        const iniMatch = hash.match(/^ini-manager\/(\d+)$/);
        if (iniMatch) {
            unmountCurrent();
            this.currentPage = 'ini-manager';
            this.lastValidHash = hash;
            Nav.setActive('ini-manager');
            reanimate();
            IniManagerPage.render(parseInt(iniMatch[1]));
            return;
        }

        // Handle puppack-manager/{tableId} route
        const puppackMatch = hash.match(/^puppack-manager\/(\d+)$/);
        if (puppackMatch) {
            unmountCurrent();
            this.currentPage = 'puppack-manager';
            this.lastValidHash = hash;
            Nav.setActive('puppack-manager');
            reanimate();
            if (typeof PupPackManagerPage !== 'undefined') {
                PupPackManagerPage.render(parseInt(puppackMatch[1]));
            }
            return;
        }

        // Handle simple media route
        if (hash === 'media') {
            unmountCurrent();
            this.currentPage = 'tables';
            this.lastValidHash = hash;
            Nav.setActive('tables');
            TablesPage.state.view = 'media';
            TablesPage.render();
            return;
        }

        const page = this.pages[hash];
        if (page) {
            unmountCurrent();
            this.currentPage = hash;
            this.lastValidHash = hash;
            Nav.setActive(hash);
            reanimate();
            page.render();
        } else {
            // CRITICAL FIX: If we have a current page and the hash goes weird, STAY ON THE PAGE.
            if (this.currentPage) {
                console.log(`Hash went to "${hash}", but we are sticking with "${this.lastValidHash}" to prevent accidental dashboard jump.`);
                this.ignoreNextHashChange = true;
                window.location.hash = this.lastValidHash;
                return;
            }

            // Fallback for initial load or total failure
            this.lastValidHash = 'dashboard';
            window.location.hash = 'dashboard';
        }
    },
};

// Boot the app
document.addEventListener('DOMContentLoaded', () => App.init());

/**
 * Normalizes and compares version strings.
 * Returns true if mathematically equal (e.g. "1.4.0" == "1.4")
 */
window.versionsAreEqual = function(v1, v2) {
    if (v1 === v2) return true;
    if (v1 == null || v2 == null) return v1 === v2;

    const parts1 = String(v1).split('.');
    const parts2 = String(v2).split('.');
    const length = Math.max(parts1.length, parts2.length);

    for (let i = 0; i < length; i++) {
        let p1 = (parts1[i] || '0').trim();
        let p2 = (parts2[i] || '0').trim();

        if (/^\d+$/.test(p1) && /^\d+$/.test(p2)) {
            if (parseInt(p1, 10) !== parseInt(p2, 10)) return false;
        } else {
            if (p1.toLowerCase() !== p2.toLowerCase()) return false;
        }
    }
    return true;
};

window.isVersionNewer = function(vLatest, vCurrent) {
    if (vLatest === vCurrent) return false;
    if (vLatest == null || vCurrent == null) return false;

    const parts1 = String(vLatest).split('.');
    const parts2 = String(vCurrent).split('.');
    const length = Math.max(parts1.length, parts2.length);

    for (let i = 0; i < length; i++) {
        let p1 = (parts1[i] || '0').trim();
        let p2 = (parts2[i] || '0').trim();

        if (/^\d+$/.test(p1) && /^\d+$/.test(p2)) {
            if (parseInt(p1, 10) > parseInt(p2, 10)) return true;
            if (parseInt(p1, 10) < parseInt(p2, 10)) return false;
        } else {
            if (p1.toLowerCase() > p2.toLowerCase()) return true;
            if (p1.toLowerCase() < p2.toLowerCase()) return false;
        }
    }
    return false;
};

/**
 * Robust fetch wrapper that handles non-JSON responses and HTTP errors gracefully.
 */
window.apiFetch = async function(url, options = {}) {
    try {
        const res = await fetch(url, options);
        const contentType = res.headers.get('content-type');
        
        let data;
        if (contentType && contentType.includes('application/json')) {
            data = await res.json();
        } else {
            // Not JSON, probably an error page or plain text
            const text = await res.text();
            if (!res.ok) {
                // If it looks like HTML, give a cleaner error
                if (text.includes('<!DOCTYPE html>') || text.includes('<html>')) {
                    throw new Error(`Server returned an HTML error page (Status ${res.status}). Check backend logs.`);
                }
                throw new Error(text || `Server returned ${res.status}: ${res.statusText}`);
            }
            return text; // Return as text if not JSON but OK
        }

        if (!res.ok) {
            // Handle structured error from API if available
            const errorMsg = data.detail || data.error || data.message || `Server error (${res.status})`;
            throw new Error(errorMsg);
        }

        return data;
    } catch (e) {
        // Pass through existing Error objects, wrap others
        if (e instanceof TypeError && e.message === 'Failed to fetch') {
            throw new Error('Network error: Could not connect to the server.');
        }
        throw e;
    }
};

/**
 * POST a FormData body with real upload progress (fetch cannot report
 * how much of a request body has been sent; XMLHttpRequest can).
 * Resolves with the parsed JSON body like apiFetch, rejects with an
 * Error whose message mirrors apiFetch's. The returned promise has an
 * `.xhr` property so callers can abort the transfer.
 */
window.uploadWithProgress = function(url, formData, options = {}) {
    const { onProgress, headers } = options;
    let xhr = null;
    const promise = new Promise((resolve, reject) => {
        xhr = new XMLHttpRequest();
        xhr.open('POST', url);
        if (headers) {
            for (const [key, value] of Object.entries(headers)) {
                xhr.setRequestHeader(key, value);
            }
        }
        if (xhr.upload && onProgress) {
            xhr.upload.onprogress = (event) => {
                try { onProgress(event); } catch (e) { /* never break the transfer */ }
            };
        }
        xhr.onload = () => {
            let data = null;
            const text = xhr.responseText || '';
            try { data = text ? JSON.parse(text) : null; } catch (e) { data = null; }
            if (xhr.status >= 200 && xhr.status < 300) {
                resolve(data !== null ? data : text);
                return;
            }
            if (data && (data.detail || data.error || data.message)) {
                reject(new Error(data.detail || data.error || data.message));
            } else if (text.includes('<!DOCTYPE html>') || text.includes('<html')) {
                reject(new Error(`Server returned an HTML error page (Status ${xhr.status}). Check backend logs.`));
            } else {
                reject(new Error(text || `Server error (${xhr.status})`));
            }
        };
        xhr.onerror = () => reject(new Error('Network error: Could not connect to the server.'));
        xhr.onabort = () => {
            const err = new Error('Upload cancelled');
            err.aborted = true;
            reject(err);
        };
        xhr.send(formData);
    });
    promise.xhr = xhr;
    return promise;
};
