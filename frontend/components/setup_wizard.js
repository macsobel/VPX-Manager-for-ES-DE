class SetupWizard {
    // Steps are keyed by NAME everywhere (savers, renderers, labels)
    // so reordering or splitting a step is never a renumbering job.
    static steps = [
        { name: 'welcome', label: 'Welcome' },
        { name: 'vpx', label: 'VPX' },
        { name: 'esde-app', label: 'ES-DE' },
        { name: 'tables-media', label: 'Tables & Media' },
        { name: 'displays', label: 'Displays' },
        { name: 'nvram', label: 'NVRAM' },
        { name: 'scraper', label: 'Scraper' },
        { name: 'database', label: 'Database' },
        { name: 'finish', label: 'Finish' },
    ];

    static state = {
        currentStep: 1,
        totalSteps: 9, // === steps.length; refreshed in show()
        config: null,
        sysStatus: null,
        // Server-side setup state mirrored from AppConfig:
        // 'pending' | 'dismissed' | 'completed'.
        setupState: 'pending',
        // Tool install jobs currently being watched from a step.
        runningInstalls: {},
        // DIY path fields only save when the user actually edited
        // them, so a managed install's reported path is never
        // overwritten by a stale field.
        vpxPathEdited: false,
        esdePathEdited: false,
        vpxInstallChannel: null,
        vpxStatus: null,
        esdeStatus: null,
    };

    static _polls = {}; // tool kind -> timeout id
    static _pollStarted = {}; // tool kind -> epoch ms (elapsed timer)
    static _visHandler = null;

    static _hashChangeListener = () => {
        SetupWizard.hide();
    };

    static async init() {
        // Auto-open only while the server-side setup state is
        // 'pending'. The state lives in AppConfig, so every device
        // agrees and a new phone or laptop is never re-prompted once
        // setup was finished or dismissed anywhere.
        try {
            const cfg = await apiFetch('/api/settings');
            this.state.config = cfg;
            this.state.setupState = cfg.setup_state || 'pending';
            if (this.state.setupState === 'pending') {
                await this.show();
            }
        } catch (e) {
            console.warn('Setup wizard prompt check failed', e);
        }
    }

    static async show() {
        try {
            this.state.config = await apiFetch('/api/settings');
            this.state.setupState = this.state.config.setup_state || 'pending';
            try {
                this.state.sysStatus = await apiFetch('/api/system/status');
            } catch(e) {
                this.state.sysStatus = null;
            }
            this.state.currentStep = 1;
            this.state.totalSteps = this.steps.length;
            this.state.vpxPathEdited = false;
            this.state.esdePathEdited = false;
            this.render();

            // Set animation class
            requestAnimationFrame(() => {
                const drawer = document.getElementById('setup-wizard-drawer');
                if (drawer) drawer.classList.add('open');
                const overlay = document.getElementById('setup-wizard-overlay');
                if (overlay) overlay.style.opacity = '1';
            });

            window.addEventListener('hashchange', SetupWizard._hashChangeListener, { once: true });

        } catch (e) {
            console.error('Failed to load config for setup wizard', e);
            Toast.show('Failed to start setup guide', 'error');
        }
    }

    static hide() {
        // Closing the drawer on its own changes nothing: the X is
        // dismiss(), and every other way out (overlay click, hash
        // change, finish) lands here without touching server state.
        for (const kind of Object.keys(this._polls)) {
            clearTimeout(this._polls[kind]);
        }
        this._polls = {};
        if (this._visHandler) {
            document.removeEventListener('visibilitychange', this._visHandler);
            this._visHandler = null;
        }
        const installWasRunning = Object.keys(this.state.runningInstalls).length > 0;
        this.state.runningInstalls = {};

        const drawer = document.getElementById('setup-wizard-drawer');
        const overlay = document.getElementById('setup-wizard-overlay');

        if (drawer) {
            drawer.removeAttribute('id');
            drawer.classList.remove('open');
            setTimeout(() => drawer.remove(), 300);
        }

        if (overlay) {
            overlay.removeAttribute('id');
            overlay.style.opacity = '0';
            setTimeout(() => overlay.remove(), 300);
        }

        window.removeEventListener('hashchange', SetupWizard._hashChangeListener);

        if (installWasRunning) {
            // The job itself keeps running server-side; only the
            // watching stops.
            Toast.info('The install is still running on the cabinet. You can watch it in Tools.');
        }
    }

    static async dismiss() {
        // Deliberate dismissal only (the X, or "Skip setup for now").
        // Only a pending setup can be dismissed; dismissing a re-run
        // of a finished or dismissed setup just closes the drawer.
        if (this.state.setupState === 'pending') {
            try {
                await this._putSettings({ setup_state: 'dismissed' });
                this.state.setupState = 'dismissed';
            } catch (e) {
                console.warn('Failed to record setup dismissal', e);
            }
            const note = document.getElementById('setup-dismiss-note');
            if (note) {
                note.textContent = 'You can finish setup anytime from Settings.';
                note.style.display = 'block';
                setTimeout(() => this.hide(), 1500);
                return;
            }
        }
        this.hide();
    }

    static async finish() {
        try {
            await this._putSettings({ setup_state: 'completed' });
            this.state.setupState = 'completed';
        } catch (e) {
            console.warn('Failed to record setup completion', e);
        }
        this.hide();
        Toast.show('Setup completed!', 'success');

        // Refresh whatever page we're on to reflect new paths
        if (App.currentPage && App.pages[App.currentPage]) {
            App.pages[App.currentPage].render();
        }
    }

    static next() {
        if (this.state.currentStep < this.state.totalSteps) {
            this.state.currentStep++;
            this.renderContent();
        } else {
            this.finish();
        }
    }

    static async prev() {
        if (this.state.currentStep > 1) {
            this.state.currentStep--;
            this.renderContent();
        }
    }

    static async gotoStep(step) {
        if (step >= 1 && step <= this.state.totalSteps) {
            try {
                await this.saveCurrentStepData();
            } catch (e) {
                console.warn('Failed to auto-save step data:', e);
            }
            this.state.currentStep = step;
            this.renderContent();
        }
    }

    static async pickPath(inputId, pickFiles = false) {
        try {
            const prompt = pickFiles ? 'Select%20File' : 'Select%20Folder';
            const res = await apiFetch(`/api/settings/pick-path?prompt=${prompt}&pick_files=${pickFiles}`, { method: 'POST' });
            if (res.path) {
                document.getElementById(inputId).value = res.path;
            }
        } catch (e) {
            Toast.show(pickFiles ? 'File selection not supported on this platform' : 'Folder selection not supported on this platform', 'warning');
        }
    }

    static _esc(s) {
        return String(s == null ? '' : s).replace(/[&<>"']/g, (c) => ({
            '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
        }[c]));
    }

    static async _putSettings(body) {
        await apiFetch('/api/settings', {
            method: 'PUT',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(body)
        });
        // Keep the local copy in step (null means "leave unchanged"
        // to the settings route, so it is not merged locally either).
        if (this.state.config) {
            for (const [key, value] of Object.entries(body)) {
                if (value !== null && value !== undefined) {
                    this.state.config[key] = value;
                }
            }
        }
    }

    static _wireSaveNext(btnNext) {
        btnNext.onclick = async () => {
            if (btnNext.disabled) return;
            const original = btnNext.innerHTML;
            try {
                btnNext.disabled = true;
                btnNext.style.opacity = '0.7';
                btnNext.innerHTML = '<i class="fas fa-spinner fa-spin"></i> Saving...';
                await this.saveCurrentStepData();
                btnNext.disabled = false;
                btnNext.style.opacity = '1';
                btnNext.innerHTML = original;
                this.next();
            } catch (e) {
                Toast.show(e.message, 'error');
                btnNext.disabled = false;
                btnNext.style.opacity = '1';
                btnNext.innerHTML = original;
            }
        };
    }

    static async saveCurrentStepData() {
        const stepName = this.steps[this.state.currentStep - 1]?.name;

        switch (stepName) {
            case 'vpx': {
                // Only an edited path is saved; an untouched field
                // must not overwrite the path a managed install
                // reported (see _syncManagedPath).
                if (this.state.vpxPathEdited) {
                    const vpx = document.getElementById('wiz-vpx-path')?.value?.trim();
                    if (vpx) {
                        await this._putSettings({ vpx_standalone_app_path: vpx });
                        this.state.vpxPathEdited = false;
                    }
                }
                break;
            }
            case 'esde-app': {
                if (this.state.esdePathEdited) {
                    const appPath = document.getElementById('wiz-esde-app-path')?.value?.trim();
                    if (appPath) {
                        await this._putSettings({ esde_app_path: appPath });
                        this.state.esdePathEdited = false;
                    }
                }
                break;
            }
            case 'tables-media': {
                const tables = document.getElementById('wiz-tables-path')?.value;
                const strategy = document.getElementById('wiz-esde-media-strategy')?.value;
                const esdeMediaDir = document.getElementById('wiz-esde-media-dir')?.value;

                if (tables !== undefined) {
                    await this._putSettings({
                        tables_dir: tables || null,
                        media_storage_mode: strategy,
                        esde_media_dir: strategy === 'standard' ? (esdeMediaDir || null) : null
                    });
                }
                break;
            }
            case 'displays': {
                // The cursor switch lives outside the async displays
                // container, so it saves even if the display list has
                // not loaded yet. macOS only: on other platforms the
                // element is never rendered and neither key is sent.
                const cursorEl = document.getElementById('wiz-hide-cursor');
                if (this.state.config.platform === 'darwin' && cursorEl) {
                    await this._putSettings({
                        hide_cursor_enabled: cursorEl.checked,
                        hide_cursor_configured: true
                    });
                }

                const container = document.getElementById('wiz-displays-container');
                const pfSelect = document.getElementById('wiz-pf-display');
                const bgSelect = document.getElementById('wiz-bg-display');
                const dmdSelect = document.getElementById('wiz-dmd-display');
                const bgCompanion = document.getElementById('wiz-bg-companion-enabled');
                const orientSelect = document.getElementById('wiz-master-orientation');

                if (!container || !pfSelect) break;

                const sysDisplays = container.sysDisplays || [];
                const displaysConfig = [];

                const processSelect = (selectElem) => {
                    if (!selectElem) return;
                    const uuid = selectElem.value;
                    const role = selectElem.dataset.role;
                    if (uuid) {
                        const sysDisplay = sysDisplays.find(d => d.uuid === uuid);
                        if (sysDisplay) {
                            const baseConfig = {
                                index: sysDisplay.index,
                                name: sysDisplay.name,
                                uuid: sysDisplay.uuid,
                                width: sysDisplay.width,
                                height: sysDisplay.height,
                                x: sysDisplay.x || 0,
                                y: sysDisplay.y || 0,
                                scale_factor: sysDisplay.scale_factor
                            };
                            if (role === 'DMD_FullDMD') {
                                displaysConfig.push({ ...baseConfig, role: 'DMD' });
                                displaysConfig.push({ ...baseConfig, role: 'FullDMD' });
                            } else {
                                displaysConfig.push({ ...baseConfig, role: role });
                            }
                        }
                    }
                };

                processSelect(pfSelect);
                processSelect(bgSelect);
                processSelect(dmdSelect);

                await this._putSettings({
                    displays: displaysConfig,
                    master_orientation: orientSelect?.value || '',
                    dmd_enabled: !!(dmdSelect && dmdSelect.value),
                    backglass_enabled: bgCompanion?.checked
                });
                break;
            }
            case 'scraper': {
                const user = document.getElementById('wiz-ss-user')?.value;
                const pass = document.getElementById('wiz-ss-pass')?.value;
                if (user !== undefined && pass !== undefined) {
                    await this._putSettings({ screenscraper_username: user, screenscraper_password: pass });
                }
                break;
            }
        }
    }

    static render() {
        // Remove existing if any
        const existing = document.getElementById('setup-wizard-drawer');
        if (existing) existing.remove();
        const existingOverlay = document.getElementById('setup-wizard-overlay');
        if (existingOverlay) existingOverlay.remove();

        const html = `
            <div id="setup-wizard-overlay" onclick="SetupWizard.hide()" style="position: fixed; top: 0; left: 0; width: 100vw; height: 100vh; background: rgba(0,0,0,0.5); backdrop-filter: blur(8px); -webkit-backdrop-filter: blur(8px); z-index: 998; opacity: 0; transition: opacity 0.3s ease;"></div>
            <div id="setup-wizard-drawer" class="snapshot-drawer" style="z-index: 999; box-shadow: -10px 0 30px rgba(0,0,0,0.5);">
                <div class="snapshot-drawer-header">
                    <div>
                        <h2 style="margin:0; font-size: 1.1rem;">Initial Setup Guide</h2>
                        <span style="font-size: 0.8rem; color: var(--text-secondary);">Configure your environment for the best experience.</span>
                    </div>
                    <button class="btn btn-secondary btn-icon" onclick="SetupWizard.dismiss()" style="width: 32px; height: 32px; padding: 0; display: flex; align-items: center; justify-content: center;">
                        <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><line x1="18" y1="6" x2="6" y2="18"></line><line x1="6" y1="6" x2="18" y2="18"></line></svg>
                    </button>
                </div>

                <div class="wizard-stepper">
                    ${this.renderStepper()}
                </div>
                <div class="wizard-stepper-compact" id="wizard-stepper-compact">
                    ${this.renderCompactStepper()}
                </div>

                <div class="snapshot-drawer-body" id="setup-wizard-body" style="padding-top: 0;">
                    <!-- Content injected here -->
                </div>

                <div id="setup-dismiss-note" style="display: none; padding: 0.75rem 1.25rem; font-size: 0.85rem; color: var(--text-secondary); border-top: 1px solid var(--glass-border);"></div>

                <div class="snapshot-drawer-footer" style="justify-content: space-between; gap: 12px;">
                    <button class="btn btn-secondary" id="setup-btn-prev" onclick="SetupWizard.prev()" style="display:none; min-width: 80px;">Back</button>
                    <button class="btn btn-secondary" id="setup-btn-dismiss" onclick="SetupWizard.dismiss()" style="display: none; font-size: 0.8rem; color: var(--text-secondary);">Skip setup for now</button>
                    <div style="flex:1;"></div>
                    <button class="btn btn-secondary" id="setup-btn-skip" onclick="SetupWizard.next()" style="min-width: 80px; display: none;">Skip</button>
                    <button class="btn btn-primary" id="setup-btn-next" onclick="SetupWizard.next()" style="min-width: 80px;">Next</button>
                </div>
            </div>

            <style>
                .wizard-stepper {
                    display: flex;
                    justify-content: center;
                    padding: 2rem 1rem;
                    background: rgba(0,0,0,0.2);
                    border-bottom: 1px solid var(--glass-border);
                    position: relative;
                }

                .wizard-step-line {
                    position: absolute;
                    top: 50%;
                    left: 40px;
                    right: 40px;
                    height: 2px;
                    background: var(--glass-border);
                    transform: translateY(-50%);
                    z-index: 1;
                }

                .wizard-step-node {
                    width: 32px;
                    height: 32px;
                    border-radius: 50%;
                    background: var(--bg-surface);
                    border: 2px solid var(--glass-border);
                    display: flex;
                    align-items: center;
                    justify-content: center;
                    font-size: 0.85rem;
                    font-weight: 600;
                    color: var(--text-tertiary);
                    z-index: 2;
                    position: relative;
                    margin: 0 8px;
                    cursor: pointer;
                    transition: all 0.2s ease;
                }
                .wizard-step-node:hover {
                    border-color: var(--accent-blue);
                    color: var(--text-primary);
                }

                .wizard-step-node.active {
                    background: rgba(59, 130, 246, 0.15);
                    border-color: var(--accent-blue);
                    color: var(--accent-blue);
                }

                .wizard-step-node.completed {
                    background: var(--accent-blue);
                    border-color: var(--accent-blue);
                    color: white;
                }

                .wizard-step-label {
                    position: absolute;
                    bottom: -24px;
                    font-size: 0.75rem;
                    white-space: nowrap;
                    color: var(--text-secondary);
                    font-weight: 500;
                }

                .wizard-content-step {
                    animation: fadeIn 0.3s ease-out;
                }

                /* Compact stepper for narrow (phone) screens */
                .wizard-stepper-compact {
                    display: none;
                    padding: 1rem 1.25rem 0.85rem;
                    background: rgba(0,0,0,0.2);
                    border-bottom: 1px solid var(--glass-border);
                }
                .wizard-compact-bar {
                    height: 4px;
                    background: var(--glass-border);
                    border-radius: 2px;
                    margin-top: 0.5rem;
                    overflow: hidden;
                }
                .wizard-compact-fill {
                    height: 100%;
                    background: var(--accent-blue);
                    transition: width 0.3s ease;
                }
                @media (max-width: 640px) {
                    .wizard-stepper { display: none; }
                    .wizard-stepper-compact { display: block; }
                }

                /* Install progress shared by the VPX / ES-DE / VPMU cards */
                .wiz-progress-track {
                    height: 6px;
                    background: var(--glass-border);
                    border-radius: 3px;
                    overflow: hidden;
                }
                .wiz-progress-bar {
                    height: 100%;
                    width: 0%;
                    background: var(--accent-blue);
                    transition: width 0.3s;
                }
                .wiz-progress-indeterminate .wiz-progress-bar {
                    width: 40% !important;
                    transition: none;
                    animation: wiz-progress-slide 1.2s ease-in-out infinite;
                }
                @keyframes wiz-progress-slide {
                    0% { transform: translateX(-110%); }
                    100% { transform: translateX(260%); }
                }
            </style>
        `;

        document.body.insertAdjacentHTML('beforeend', html);
        this.renderContent();
    }

    static renderStepper() {
        let html = '<div class="wizard-step-line"></div><div style="display:flex; z-index: 2;">';

        this.steps.forEach((stepDef, idx) => {
            const i = idx + 1;
            let className = 'wizard-step-node';
            if (i < this.state.currentStep) className += ' completed';
            if (i === this.state.currentStep) className += ' active';

            const label = i === this.state.currentStep
                ? `<div class="wizard-step-label">${stepDef.label}</div>`
                : '';

            html += `<div class="${className}" onclick="SetupWizard.gotoStep(${i})">${i}${label}</div>`;
        });

        html += '</div>';
        return html;
    }

    static renderCompactStepper() {
        const cur = this.state.currentStep;
        const total = this.steps.length;
        const label = this.steps[cur - 1]?.label || '';
        const pct = Math.round((cur / total) * 100);
        return `
            <div style="display: flex; justify-content: space-between; font-size: 0.8rem; color: var(--text-secondary);">
                <span>Step ${cur} of ${total}</span><span>${label}</span>
            </div>
            <div class="wizard-compact-bar"><div class="wizard-compact-fill" style="width: ${pct}%;"></div></div>
        `;
    }

    static renderContent() {
        // Step-scoped listeners from the previous step do not follow.
        if (this._visHandler) {
            document.removeEventListener('visibilitychange', this._visHandler);
            this._visHandler = null;
        }

        // Update Stepper visually
        const stepperContainer = document.querySelector('.wizard-stepper');
        if (stepperContainer) {
            stepperContainer.innerHTML = this.renderStepper();
        }
        const compact = document.getElementById('wizard-stepper-compact');
        if (compact) {
            compact.innerHTML = this.renderCompactStepper();
        }

        const body = document.getElementById('setup-wizard-body');
        const btnPrev = document.getElementById('setup-btn-prev');
        const btnNext = document.getElementById('setup-btn-next');
        const btnSkip = document.getElementById('setup-btn-skip');
        const btnDismiss = document.getElementById('setup-btn-dismiss');

        btnPrev.style.display = this.state.currentStep > 1 ? 'flex' : 'none';
        btnNext.style.display = 'flex';
        btnSkip.style.display = (this.state.currentStep > 1 && this.state.currentStep < this.state.totalSteps) ? 'flex' : 'none';
        if (btnDismiss) {
            btnDismiss.style.display = this.state.setupState === 'pending' ? 'flex' : 'none';
        }

        // Reset button state
        btnNext.innerHTML = this.state.currentStep === this.state.totalSteps ? 'Finish' : 'Next';
        btnNext.disabled = false;
        btnNext.style.opacity = '1';

        btnNext.onclick = () => this.next();
        if (btnSkip) btnSkip.onclick = () => this.next();

        const stepName = this.steps[this.state.currentStep - 1]?.name;
        switch (stepName) {
            case 'welcome': this._stepWelcome(body, btnNext); break;
            case 'vpx': this._stepVpx(body, btnNext); break;
            case 'esde-app': this._stepEsdeApp(body, btnNext); break;
            case 'tables-media': this._stepTablesMedia(body, btnNext); break;
            case 'displays': this._stepDisplays(body, btnNext); break;
            case 'nvram': this._stepNvram(body, btnNext); break;
            case 'scraper': this._stepScraper(body, btnNext); break;
            case 'database': this._stepDatabase(body, btnNext); break;
            case 'finish': this._stepFinish(body, btnNext); break;
        }
    }

    // ── Shared install machinery for the VPX / ES-DE / VPMU cards ──
    // The wizard calls the exact endpoints the Tools drawers use and
    // watches the same task-registry progress payload; the wizard and
    // the drawers are two views of the same server-side job.

    static _toolUrls(kind) {
        switch (kind) {
            case 'vpx':
                return {
                    status: '/api/tools/vpx-standalone/status',
                    progress: '/api/tools/vpx-standalone/update/progress',
                    install: '/api/tools/vpx-standalone/update/install',
                    prefix: 'wiz-vpx',
                };
            case 'esde':
                return {
                    status: '/api/tools/esde-app/update/status',
                    progress: '/api/tools/esde-app/update/progress',
                    install: '/api/tools/esde-app/update/install',
                    prefix: 'wiz-esde',
                };
            case 'vpmu':
                return {
                    status: '/api/tools/vpmu/update/status',
                    progress: '/api/tools/vpmu/update/progress',
                    install: '/api/tools/vpmu/update/install',
                    prefix: 'wiz-vpmu',
                };
        }
        return {};
    }

    static _toolIds(kind) {
        const p = this._toolUrls(kind).prefix;
        return {
            status: `${p}-status`,
            install: `${p}-install`,
            installLabel: `${p}-install-label`,
            progress: `${p}-progress`,
            bar: `${p}-progress-bar`,
            text: `${p}-progress-text`,
            elapsed: `${p}-progress-elapsed`,
            outcome: `${p}-outcome`,
            retry: `${p}-retry`,
        };
    }

    static _toolName(kind) {
        return { vpx: 'VPX', esde: 'ES-DE', vpmu: 'VPMU' }[kind] || 'The tool';
    }

    static _progressHtml(kind) {
        const ids = this._toolIds(kind);
        return `
            <div id="${ids.progress}" style="display: none; margin-bottom: 1rem;">
                <div class="wiz-progress-track"><div id="${ids.bar}" class="wiz-progress-bar"></div></div>
                <div style="display: flex; justify-content: space-between; margin-top: 0.35rem; font-size: 0.82rem; color: var(--text-tertiary);">
                    <span id="${ids.text}"></span><span id="${ids.elapsed}"></span>
                </div>
            </div>
        `;
    }

    static async _enterTool(kind) {
        // Attach on entry: if an install is already running (started
        // from the Tools page, or from this wizard on another device),
        // watch it instead of offering a duplicate install.
        if (this._polls[kind]) return;
        const urls = this._toolUrls(kind);
        const ids = this._toolIds(kind);
        const statusEl = document.getElementById(ids.status);
        if (statusEl) statusEl.textContent = 'Checking…';
        try {
            const data = await apiFetch(urls.progress);
            const task = (data && data.task) || {};
            if (task.status === 'running') {
                if (statusEl) {
                    statusEl.textContent = 'An install is already running on the cabinet.';
                }
                this._startToolPoll(kind);
                return;
            }
        } catch (e) {
            // Progress check failed; the status load below reports
            // the state as best it can.
        }
        await this._loadToolStatus(kind);
    }

    static async _loadToolStatus(kind) {
        const urls = this._toolUrls(kind);
        try {
            const data = await apiFetch(urls.status);
            if (kind === 'vpx') this._renderVpxCard(data);
            else if (kind === 'esde') this._renderEsdeCard(data);
            else this._renderVpmuCard(data);
        } catch (e) {
            const el = document.getElementById(this._toolIds(kind).status);
            if (el) el.textContent = 'Could not check the current state.';
        }
    }

    static async _startToolInstall(kind) {
        const urls = this._toolUrls(kind);
        const ids = this._toolIds(kind);
        const outcome = document.getElementById(ids.outcome);
        if (outcome) outcome.textContent = '';
        const retry = document.getElementById(ids.retry);
        if (retry) retry.style.display = 'none';
        try {
            if (kind === 'vpx') {
                await apiFetch(urls.install, {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ track: 'release', channel: this.state.vpxInstallChannel || undefined })
                });
            } else {
                await apiFetch(urls.install, { method: 'POST' });
            }
            this._startToolPoll(kind);
        } catch (e) {
            if (outcome) {
                outcome.style.color = '#ef4444';
                outcome.textContent = 'Could not start the install: ' + e.message;
            }
        }
    }

    static _lockStepNav(locked) {
        const btnNext = document.getElementById('setup-btn-next');
        const btnSkip = document.getElementById('setup-btn-skip');
        if (btnNext) btnNext.disabled = locked;
        if (btnSkip) btnSkip.disabled = locked;
    }

    static _elapsedText(kind) {
        const started = this._pollStarted[kind];
        if (!started) return '';
        const secs = Math.max(0, Math.floor((Date.now() - started) / 1000));
        const m = Math.floor(secs / 60);
        const s = String(secs % 60).padStart(2, '0');
        return `${m}:${s}`;
    }

    static _startToolPoll(kind) {
        if (this._polls[kind]) return;
        const urls = this._toolUrls(kind);
        const ids = this._toolIds(kind);
        const wrap = document.getElementById(ids.progress);
        const bar = document.getElementById(ids.bar);
        const text = document.getElementById(ids.text);
        const elapsed = document.getElementById(ids.elapsed);
        const installBtn = document.getElementById(ids.install);
        if (wrap) wrap.style.display = '';
        if (installBtn) installBtn.disabled = true;
        this.state.runningInstalls[kind] = true;
        this._pollStarted[kind] = Date.now();
        this._lockStepNav(true);

        const tick = async () => {
            if (wrap && !wrap.isConnected) {
                this._endToolPoll(kind, false);
                return;
            }
            try {
                const data = await apiFetch(urls.progress);
                if (wrap && !wrap.isConnected) {
                    this._endToolPoll(kind, false);
                    return;
                }
                const task = (data && data.task) || {};
                if (bar && wrap) {
                    if (task.total > 0) {
                        wrap.classList.remove('wiz-progress-indeterminate');
                        bar.style.width = `${task.percentage || 0}%`;
                    } else {
                        // No real denominator yet: slide instead of
                        // sitting at 0%.
                        wrap.classList.add('wiz-progress-indeterminate');
                    }
                }
                if (text) text.textContent = task.message || '';
                if (elapsed) elapsed.textContent = this._elapsedText(kind);
                if (task.status === 'running' || task.status === 'idle') {
                    this._polls[kind] = setTimeout(tick, 750);
                    return;
                }
                this._endToolPoll(kind, true);
                await this._onToolSettled(kind, task);
            } catch (e) {
                this._endToolPoll(kind, true);
            }
        };
        tick();
    }

    static _endToolPoll(kind, hideWrap) {
        if (this._polls[kind]) {
            clearTimeout(this._polls[kind]);
            delete this._polls[kind];
        }
        delete this.state.runningInstalls[kind];
        delete this._pollStarted[kind];
        const ids = this._toolIds(kind);
        if (hideWrap) {
            const wrap = document.getElementById(ids.progress);
            if (wrap) wrap.style.display = 'none';
        }
        const installBtn = document.getElementById(ids.install);
        if (installBtn) installBtn.disabled = false;
        if (Object.keys(this._polls).length === 0) {
            this._lockStepNav(false);
        }
    }

    static async _onToolSettled(kind, task) {
        const ids = this._toolIds(kind);
        const outcome = document.getElementById(ids.outcome);
        const name = this._toolName(kind);
        if (outcome) {
            if (task.status === 'completed') {
                outcome.style.color = 'var(--accent-emerald)';
                outcome.textContent = task.message || `${name} installed.`;
                Toast.success(task.message || `${name} installed`);
            } else if (task.status === 'deferred') {
                // e.g. ES-DE refuses while it is running: say so and
                // offer a direct retry.
                outcome.style.color = 'var(--text-secondary)';
                outcome.textContent = task.message || `Close ${name} on the cabinet, then try again.`;
                const retry = document.getElementById(ids.retry);
                if (retry) retry.style.display = '';
            } else {
                outcome.style.color = '#ef4444';
                outcome.textContent = task.error || task.message || `${name} install failed.`;
            }
        }
        await this._loadToolStatus(kind);
        if (task.status === 'completed' && (kind === 'vpx' || kind === 'esde')) {
            await this._syncManagedPath(kind);
        }
    }

    static async _syncManagedPath(kind) {
        // After a managed install, settings should point at the copy
        // the tool reports, not at whatever the (possibly stale) DIY
        // field happens to hold.
        const info = kind === 'vpx' ? this.state.vpxStatus : this.state.esdeStatus;
        const path = info && info.install_path;
        if (!path) return;
        const key = kind === 'vpx' ? 'vpx_standalone_app_path' : 'esde_app_path';
        if (this.state.config[key] === path) return;
        try {
            await this._putSettings({ [key]: path });
            const field = document.getElementById(kind === 'vpx' ? 'wiz-vpx-path' : 'wiz-esde-app-path');
            if (field) field.value = path;
            if (kind === 'vpx') this.state.vpxPathEdited = false;
            else this.state.esdePathEdited = false;
        } catch (e) {
            console.warn('Failed to sync managed install path', e);
        }
    }

    static async _checkVpxAgain() {
        // The path write must land before the status re-check, or
        // the backend probes the old path.
        const field = document.getElementById('wiz-vpx-path');
        const value = field ? field.value.trim() : '';
        if (value) {
            await this._putSettings({ vpx_standalone_app_path: value });
            this.state.vpxPathEdited = false;
        }
        await this._enterTool('vpx');
    }

    static async _checkEsdeAgain() {
        const field = document.getElementById('wiz-esde-app-path');
        const value = field ? field.value.trim() : '';
        if (value) {
            await this._putSettings({ esde_app_path: value });
            this.state.esdePathEdited = false;
        }
        await this._enterTool('esde');
    }

    static _watchVisibility(kind) {
        // Coming back to this tab after installing by hand in
        // Finder/Terminal re-checks the state without hunting for
        // the Check again button.
        this._visHandler = () => {
            if (!document.hidden) this._enterTool(kind);
        };
        document.addEventListener('visibilitychange', this._visHandler);
    }

    // ── Status cards (one layout for VPX, ES-DE App, and VPMU) ─────

    static _cardShell(kind) {
        return {
            status: document.getElementById(`${this._toolUrls(kind).prefix}-status`),
            install: document.getElementById(`${this._toolUrls(kind).prefix}-install`),
            installLabel: document.getElementById(`${this._toolUrls(kind).prefix}-install-label`),
        };
    }

    static _renderVpxCard(info) {
        const els = this._cardShell('vpx');
        if (!els.status) return;
        this.state.vpxStatus = info;
        const esc = this._esc;
        const switchBtn = document.getElementById('wiz-vpx-switch');
        const switchWarn = document.getElementById('wiz-vpx-switch-warning');
        if (switchBtn) switchBtn.style.display = 'none';
        if (switchWarn) switchWarn.style.display = 'none';
        els.install.style.display = 'none';
        this.state.vpxInstallChannel = null;

        const display = info.installed_display || info.installed_version || '';
        const rel = info.release || null;
        let html = '';
        let diyOpen = false;

        if (info.separate_install) {
            // Settings point at a copy outside the managed location.
            // That copy is what ES-DE launches; never offer to
            // silently download a second one as the primary action.
            html = `VPX found at <strong style="color: var(--text-primary);">${esc(info.separate_install)}</strong>${display ? ` (${esc(display)})` : ''}. That is the copy ES-DE launches, so you are ready to continue.`;
            if (switchBtn) {
                switchBtn.textContent = 'Switch to managed install';
                switchBtn.style.display = '';
            }
        } else if (info.state === 'disabled') {
            html = info.install_exists
                ? `VPX ${esc(display)} is installed. Update checks are turned off, so VPX Manager cannot install or update VPX here. You can install it yourself below.`
                : 'Update checks are turned off, so VPX Manager cannot install VPX here. You can install it yourself below.';
            diyOpen = true;
        } else if (!info.install_exists) {
            if (info.asset_supported === false) {
                html = `Automatic VPX downloads are not available for this device.${info.unsupported_reason ? ' ' + esc(info.unsupported_reason) : ''} You can install VPX yourself below.`;
                diyOpen = true;
            } else if (!rel && info.check_error) {
                html = 'VPX is not installed yet. We cannot reach the download server right now. You can install it yourself below.';
                diyOpen = true;
            } else {
                html = 'VPX is not installed yet.';
                els.installLabel.textContent = 'Install VPX for me';
                els.install.style.display = '';
                this.state.vpxInstallChannel = rel ? (rel.channel || null) : null;
            }
        } else if (info.track === 'nightly') {
            html = `VPX ${esc(display)} is installed (nightly track). Nightly updates are managed from the Tools page.`;
        } else if (rel && rel.relation === 'update_available') {
            html = `VPX ${esc(display)} is installed. Version ${esc(rel.display)} is available.`;
            els.installLabel.textContent = 'Update for me';
            els.install.style.display = '';
            this.state.vpxInstallChannel = rel.channel || null;
        } else if (rel && rel.relation === 'up_to_date') {
            html = `<span style="color: var(--accent-emerald); font-weight: 700;">✓</span> VPX ${esc(display)} is installed and up to date.`;
        } else if (!display || !info.track) {
            html = 'VPX found (version unknown). You are ready to continue.';
            if (switchBtn) {
                switchBtn.textContent = 'Switch to a managed copy';
                switchBtn.style.display = '';
            }
        } else {
            html = `VPX ${esc(display)} is installed.`;
            if (info.check_error) {
                html += ' We could not check for updates just now.';
            }
        }

        if (info.install_path && !info.separate_install && info.install_exists) {
            html += `<div style="color: var(--text-tertiary); font-size: 0.82rem; margin-top: 0.25rem;">${esc(info.install_path)}</div>`;
        }
        els.status.innerHTML = html;
        if (diyOpen) {
            const diy = document.getElementById('wiz-vpx-diy');
            if (diy) diy.open = true;
        }
    }

    static _renderEsdeCard(info) {
        const els = this._cardShell('esde');
        if (!els.status) return;
        this.state.esdeStatus = info;
        const esc = this._esc;
        const switchBtn = document.getElementById('wiz-esde-switch');
        const switchWarn = document.getElementById('wiz-esde-switch-warning');
        if (switchBtn) switchBtn.style.display = 'none';
        if (switchWarn) switchWarn.style.display = 'none';
        els.install.style.display = 'none';

        const installed = info.installed_version || '';
        let html = '';
        let diyOpen = false;

        if (info.state === 'not_installed') {
            if (info.asset_supported === false) {
                html = `Automatic ES-DE downloads are not available for this device.${info.unsupported_reason ? ' ' + esc(info.unsupported_reason) : ''} You can install ES-DE yourself below.`;
                diyOpen = true;
            } else if (!info.latest_version) {
                html = 'ES-DE is not installed yet. We cannot reach the download server right now. You can install it yourself below.';
                diyOpen = true;
            } else {
                html = 'ES-DE is not installed yet.';
                els.installLabel.textContent = 'Install ES-DE for me';
                els.install.style.display = '';
            }
        } else if (info.state === 'update_available') {
            html = `ES-DE ${esc(installed)} is installed. Version ${esc(info.latest_version)} is available.`;
            els.installLabel.textContent = 'Update for me';
            els.install.style.display = '';
        } else if (info.state === 'up_to_date') {
            html = `<span style="color: var(--accent-emerald); font-weight: 700;">✓</span> ES-DE ${esc(installed)} is installed and up to date.`;
        } else if (info.state === 'unknown_version') {
            html = 'ES-DE found (we could not read its version). You are ready to continue. If you would like VPX Manager to check for ES-DE updates for you, you can replace it with a managed copy:';
            if (switchBtn) {
                switchBtn.textContent = 'Switch to a managed copy';
                switchBtn.style.display = '';
            }
        } else if (info.state === 'disabled') {
            html = installed
                ? `ES-DE ${esc(installed)} is installed. Update checks are turned off.`
                : 'Update checks are turned off, so VPX Manager cannot install ES-DE here. You can install it yourself below.';
            diyOpen = !installed;
        } else {
            // 'error': split the message so an installed copy is
            // never presented as a dead end.
            html = installed
                ? `ES-DE ${esc(installed)} is installed. We could not check for updates just now.`
                : 'ES-DE is not installed yet. We cannot reach the download server right now. You can install it yourself below.';
            diyOpen = !installed;
        }

        if (info.install_path && info.state !== 'not_installed') {
            html += `<div style="color: var(--text-tertiary); font-size: 0.82rem; margin-top: 0.25rem;">Installed at ${esc(info.install_path)}</div>`;
        }
        els.status.innerHTML = html;
        if (diyOpen) {
            const diy = document.getElementById('wiz-esde-diy');
            if (diy) diy.open = true;
        }
    }

    static _renderVpmuCard(info) {
        const els = this._cardShell('vpmu');
        if (!els.status) return;
        const esc = this._esc;
        els.install.style.display = 'none';

        const installed = info.installed_version || '';
        let html = '';

        if (info.state === 'not_installed') {
            if (info.asset_supported === false) {
                html = 'Automatic VPMU install is not available for this system. You can get VPMU from its official releases page and install it from the Tools page instead.';
            } else if (!info.latest_version) {
                html = 'VPMU is not installed yet. We cannot reach the download server right now.';
            } else {
                html = 'VPMU is not installed yet.';
                els.installLabel.textContent = 'Install VPMU for me';
                els.install.style.display = '';
            }
        } else if (info.state === 'update_available') {
            html = `VPMU ${esc(installed)} is installed. Version ${esc(info.latest_version)} is available.`;
            els.installLabel.textContent = 'Update for me';
            els.install.style.display = '';
        } else if (info.state === 'up_to_date') {
            html = `<span style="color: var(--accent-emerald); font-weight: 700;">✓</span> VPMU ${esc(installed)} is installed and up to date.`;
        } else if (info.state === 'unknown_version') {
            html = `VPMU is installed, but its version could not be determined. The latest release is ${esc(info.latest_version || '')}.`;
            if (info.latest_version) {
                els.installLabel.textContent = 'Update for me';
                els.install.style.display = '';
            }
        } else if (info.state === 'disabled') {
            html = installed
                ? `VPMU ${esc(installed)} is installed. Update checks are turned off.`
                : 'VPMU update checks are turned off.';
        } else {
            html = installed
                ? `VPMU ${esc(installed)} is installed. We could not check for updates just now.`
                : 'VPMU is not installed yet. We cannot reach the download server right now.';
        }

        els.status.innerHTML = html;
    }

    // ── Steps ───────────────────────────────────────────────────────

    static _stepWelcome(body, btnNext) {
        body.innerHTML = `
            <div class="wizard-content-step" style="text-align: center; padding-top: 2rem;">
                <img src="/static/favicon.png" width="80" style="margin-bottom: 1rem; border-radius: 16px; box-shadow: 0 10px 25px rgba(0,0,0,0.5);">
                <h2 style="margin-bottom: 1rem;">Welcome to VPX Manager</h2>
                <p style="color: var(--text-secondary); line-height: 1.6; margin-bottom: 1rem;">
                    This setup guide will help you configure Visual Pinball X, organize your table paths, configure your displays, and optionally integrate with Emulation Station.
                </p>
                <p style="color: var(--text-secondary); line-height: 1.6; margin-bottom: 2rem;">
                    If you opened this guide from your phone or another computer, everything here still happens on the cabinet computer itself. Installs and settings apply there, not on the device in your hand.
                </p>

                <div style="text-align: left; background: rgba(255,255,255,0.03); padding: 1.5rem; border-radius: var(--radius-lg); border: 1px solid var(--glass-border);">
                    <h4 style="color: var(--accent-blue); margin-top: 0; margin-bottom: 1rem;">What we'll do:</h4>
                    <ul style="color: var(--text-secondary); line-height: 1.8; margin: 0; padding-left: 1.2rem;">
                        <li>Install Visual Pinball and Emulation Station: DE</li>
                        <li>Scan and match your existing tables</li>
                        <li>Login to ScreenScraper</li>
                        <li>Preload NVRAM files</li>
                    </ul>
                </div>
            </div>
        `;
    }

    static _stepVpx(body, btnNext) {
        const isLinux = this.state.config.platform === 'linux';
        body.innerHTML = `
            <div class="wizard-content-step">
                <h4 style="color: var(--text-primary); margin-top: 1rem; margin-bottom: 1rem; border-bottom: 1px solid var(--border-color); padding-bottom: 8px;">
                    <i class="fas fa-layer-group" style="margin-right: 8px;"></i>Install Visual Pinball X
                </h4>

                <div style="background: rgba(255,255,255,0.03); padding: 1.5rem; border-radius: var(--radius-lg); border: 1px solid var(--glass-border); margin-bottom: 1.5rem;">
                    <div id="wiz-vpx-status" style="color: var(--text-secondary); font-size: 0.95rem; line-height: 1.5; margin-bottom: 1rem;">Checking…</div>
                    ${this._progressHtml('vpx')}
                    <div style="display: flex; gap: 0.75rem; flex-wrap: wrap; align-items: center;">
                        <button class="btn btn-primary" id="wiz-vpx-install" style="display: none;">
                            <span id="wiz-vpx-install-label">Install VPX for me</span>
                        </button>
                        <button class="btn btn-secondary" id="wiz-vpx-switch" style="display: none;"></button>
                        <button class="btn btn-secondary" id="wiz-vpx-retry" style="display: none;">Retry</button>
                    </div>
                    <div id="wiz-vpx-switch-warning" style="display: none; margin-top: 1rem; background: rgba(234, 179, 8, 0.08); border: 1px solid rgba(234, 179, 8, 0.35); padding: 1rem; border-radius: 8px;">
                        <p id="wiz-vpx-switch-warning-text" style="font-size: 0.88rem; color: var(--text-secondary); line-height: 1.5; margin: 0 0 0.75rem;"></p>
                        <button class="btn btn-primary" id="wiz-vpx-switch-confirm" style="font-size: 0.85rem;">Download the managed copy</button>
                    </div>
                    <div id="wiz-vpx-outcome" style="font-size: 0.9rem; margin-top: 0.75rem;"></div>
                </div>

                <details id="wiz-vpx-diy" style="margin-bottom: 1.5rem;">
                    <summary style="cursor: pointer; font-weight: 600; color: var(--text-primary); padding: 0.5rem 0;">Install it yourself</summary>
                    <div style="background: rgba(255,255,255,0.03); padding: 1.5rem; border-radius: var(--radius-lg); border: 1px solid var(--glass-border); margin-top: 0.75rem;">
                        <h4 style="color: var(--text-primary); margin-top: 0; margin-bottom: 1rem;">Install VPX yourself</h4>
                        <ol style="color: var(--text-secondary); line-height: 1.8; margin: 0 0 1.5rem; padding-left: 1.2rem; font-size: 0.9rem;">
                            <li>On the cabinet computer, open the <a href="${'https://github.com/vpinball/vpinball' + '/releases'}" target="_blank" rel="noopener" style="color: var(--accent-blue); text-decoration: none;">VPX releases page</a> and download the latest VPX 10.9 for your system.</li>
                            ${isLinux ? `
                            <li>Unpack the download into a folder, for example <code style="background: rgba(0,0,0,0.2); padding: 2px 6px; border-radius: 4px; font-size: 0.85rem;">~/.local/share/VPXStandalone</code>.</li>
                            <li>Point the path below at the VPinballX_BGFX file inside the folder, then choose Check again.</li>
                            ` : `
                            <li>Open the download and move VPinballX_BGFX into Applications. If macOS refuses to open it the first time, right-click the app and choose Open.</li>
                            <li>Point the path below at the app, then choose Check again.</li>
                            `}
                        </ol>

                        ${isLinux ? `
                        <details style="margin-bottom: 1.5rem;">
                            <summary style="cursor: pointer; font-size: 0.88rem; color: var(--text-secondary);">Linux requirements</summary>
                            <p style="color: var(--text-secondary); font-size: 0.88rem; margin: 0.75rem 0 0.5rem;">On Ubuntu/Debian, VPX needs these packages installed:</p>
                            <code style="display: block; background: rgba(0,0,0,0.2); padding: 8px; border-radius: 4px; font-size: 0.8rem; border: 1px solid var(--border-subtle); color: var(--text-primary); font-family: monospace;">sudo apt install libsdl2-2.0-0 libsdl2-image-2.0-0 libsdl2-ttf-2.0-0 libsdl2-mixer-2.0-0 libopenal1 libgl1 wmctrl</code>
                        </details>
                        ` : ''}

                        <div class="input-group" style="margin-bottom: 1rem;">
                            <label class="input-label">VPX Standalone App Path</label>
                            <div style="display:flex; gap: 8px;">
                                <input type="text" id="wiz-vpx-path" class="input-field" value="${this._esc(this.state.config.vpx_standalone_app_path || '')}" placeholder="${isLinux ? '/home/user/vpinball/VPinballX_BGFX' : '/Applications/VPinballX_BGFX.app'}" style="flex:1;">
                                <button class="btn btn-secondary" id="wiz-vpx-browse" style="height: 42px; display: flex; align-items: center; gap: 6px;">
                                    <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M22 19a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h5l2 3h9a2 2 0 0 1 2 2z"></path></svg>
                                    Browse
                                </button>
                            </div>
                            <p style="font-size: 0.8rem; color: var(--text-tertiary); margin-top: 6px;">Select the VPinballX executable${isLinux ? '' : ' or the installed .app bundle'}</p>
                        </div>

                        <button class="btn btn-secondary" id="wiz-vpx-check" style="font-size: 0.85rem;">Check again</button>

                        <div style="border-top: 1px solid var(--glass-border); margin-top: 1.5rem; padding-top: 1.25rem;">
                            <p style="color: var(--text-secondary); font-size: 0.9rem; line-height: 1.5; margin: 0 0 0.75rem;">
                                Already have VPX as a .zip file? Choose the file here and VPX Manager will install it on the cabinet for you:
                            </p>
                            <button class="btn btn-secondary" id="wiz-vpx-dropin-btn" style="font-size: 0.85rem;">Choose .zip file</button>
                            <input type="file" id="wiz-vpx-dropin-file" accept=".zip,.dmg,.tar.gz,.tgz" style="display: none;">
                            <p style="font-size: 0.8rem; color: var(--text-tertiary); margin-top: 1rem;">
                                Advanced: if you want the newest test builds instead of the 10.9 releases, you can switch to the Nightly track later in Tools.
                            </p>
                        </div>
                    </div>
                </details>

                <div style="background: rgba(255,255,255,0.03); padding: 1.5rem; border-radius: var(--radius-lg); border: 1px solid var(--glass-border);">
                    <div style="display: flex; align-items: center; justify-content: space-between; gap: 1rem;">
                        <div>
                            <div style="font-weight: 700; color: var(--text-primary); margin-bottom: 2px;">Stern Spike tables (optional)</div>
                            <div style="font-size: 0.8rem; color: var(--text-tertiary); line-height: 1.5;">VPX currently supports Spike 1 and Spike 2 tables. Spike 3 is not supported.</div>
                        </div>
                        <label class="switch" style="flex-shrink: 0;">
                            <input type="checkbox" id="wiz-spike-enabled">
                            <span class="slider round"></span>
                        </label>
                    </div>
                    <div id="wiz-spike-body" style="display: none; margin-top: 1.25rem;">
                        <p style="color: var(--text-secondary); font-size: 0.9rem; line-height: 1.5; margin: 0 0 1rem;">
                            Spike tables run through VPMU, a plugin for VPX. Set that up first, then check your tables for game sets that still need building.
                        </p>
                        <div id="wiz-vpmu-status" style="color: var(--text-secondary); font-size: 0.95rem; line-height: 1.5; margin-bottom: 1rem;">Checking…</div>
                        ${this._progressHtml('vpmu')}
                        <div style="display: flex; gap: 0.75rem; flex-wrap: wrap; align-items: center;">
                            <button class="btn btn-primary" id="wiz-vpmu-install" style="display: none;">
                                <span id="wiz-vpmu-install-label">Install VPMU for me</span>
                            </button>
                            <button class="btn btn-secondary" id="wiz-vpmu-retry" style="display: none;">Retry</button>
                        </div>
                        <div id="wiz-vpmu-outcome" style="font-size: 0.9rem; margin-top: 0.75rem;"></div>

                        <div class="input-group" style="margin-top: 1.5rem; margin-bottom: 1rem;">
                            <label class="input-label">Game Code Folder</label>
                            <div style="display:flex; gap: 8px;">
                                <input type="text" id="wiz-spike-folder" class="input-field" value="" placeholder="${isLinux ? '/home/user/Downloads' : '/Users/you/Downloads'}" style="flex:1;">
                                <button class="btn btn-secondary" id="wiz-spike-browse" style="height: 42px; display: flex; align-items: center; gap: 6px;">
                                    <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M22 19a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h5l2 3h9a2 2 0 0 1 2 2z"></path></svg>
                                    Browse
                                </button>
                            </div>
                            <p style="font-size: 0.8rem; color: var(--text-tertiary); margin-top: 6px; line-height: 1.5;">
                                The folder where you keep your Stern game code downloads. When you add a Spike table, VPX Manager matches the game code for it and builds its set. Sets are also built from an SD-card image placed in a table's own folder.
                            </p>
                        </div>
                        <button class="btn btn-secondary" id="wiz-spike-check-btn" style="font-size: 0.85rem;">Check my tables</button>
                        <div id="wiz-spike-tables" style="margin-top: 1rem; font-size: 0.9rem; color: var(--text-secondary); line-height: 1.5;"></div>
                    </div>
                </div>
            </div>
        `;

        this._wireSaveNext(btnNext);

        const installBtn = document.getElementById('wiz-vpx-install');
        if (installBtn) installBtn.onclick = () => this._startToolInstall('vpx');
        const retryBtn = document.getElementById('wiz-vpx-retry');
        if (retryBtn) retryBtn.onclick = () => this._startToolInstall('vpx');
        const switchBtn = document.getElementById('wiz-vpx-switch');
        if (switchBtn) {
            switchBtn.onclick = () => {
                const info = this.state.vpxStatus || {};
                const warnText = document.getElementById('wiz-vpx-switch-warning-text');
                if (warnText) {
                    warnText.textContent = info.separate_install
                        ? `This downloads a second copy of VPX into the folder VPX Manager manages, and points Settings at it. The copy at ${info.separate_install} stays on disk.`
                        : 'This downloads a managed copy of VPX so VPX Manager can check it for updates. The copy found here is replaced, and a backup of it is kept.';
                }
                const warn = document.getElementById('wiz-vpx-switch-warning');
                if (warn) warn.style.display = '';
                switchBtn.style.display = 'none';
            };
        }
        const switchConfirm = document.getElementById('wiz-vpx-switch-confirm');
        if (switchConfirm) {
            switchConfirm.onclick = () => {
                const warn = document.getElementById('wiz-vpx-switch-warning');
                if (warn) warn.style.display = 'none';
                this._startToolInstall('vpx');
            };
        }
        const checkBtn = document.getElementById('wiz-vpx-check');
        if (checkBtn) checkBtn.onclick = () => this._checkVpxAgain();
        const pathInput = document.getElementById('wiz-vpx-path');
        if (pathInput) {
            pathInput.addEventListener('input', () => { this.state.vpxPathEdited = true; });
        }
        const browseBtn = document.getElementById('wiz-vpx-browse');
        if (browseBtn) {
            browseBtn.onclick = async () => {
                await this.pickPath('wiz-vpx-path', true);
                this.state.vpxPathEdited = true;
            };
        }
        const dropBtn = document.getElementById('wiz-vpx-dropin-btn');
        const dropInput = document.getElementById('wiz-vpx-dropin-file');
        if (dropBtn && dropInput) {
            dropBtn.onclick = () => dropInput.click();
            dropInput.onchange = async () => {
                const file = dropInput.files && dropInput.files[0];
                dropInput.value = '';
                if (!file) return;
                const outcome = document.getElementById('wiz-vpx-outcome');
                try {
                    if (outcome) {
                        outcome.style.color = 'var(--text-secondary)';
                        outcome.textContent = 'Installing the chosen package…';
                    }
                    const formData = new FormData();
                    formData.append('file', file);
                    const res = await fetch('/api/tools/vpx-standalone/install-file', { method: 'POST', body: formData });
                    const data = await res.json().catch(() => ({}));
                    if (!res.ok || data.success === false) throw new Error(data.error || data.detail || 'Install failed');
                    if (outcome) {
                        outcome.style.color = 'var(--accent-emerald)';
                        outcome.textContent = `Installed VPX Standalone ${data.version || ''}.`.trim();
                    }
                    Toast.success('VPX Standalone installed');
                    await this._enterTool('vpx');
                } catch (e) {
                    if (outcome) {
                        outcome.style.color = '#ef4444';
                        outcome.textContent = 'Install failed: ' + e.message;
                    }
                }
            };
        }

        // Spike opt-in (default No): reveals the VPMU setup card and
        // the per-table set check.
        const spikeToggle = document.getElementById('wiz-spike-enabled');
        const spikeBody = document.getElementById('wiz-spike-body');
        if (spikeToggle && spikeBody) {
            spikeToggle.addEventListener('change', () => {
                spikeBody.style.display = spikeToggle.checked ? '' : 'none';
                if (spikeToggle.checked) {
                    const vpmuInstall = document.getElementById('wiz-vpmu-install');
                    if (vpmuInstall) vpmuInstall.onclick = () => this._startToolInstall('vpmu');
                    const vpmuRetry = document.getElementById('wiz-vpmu-retry');
                    if (vpmuRetry) vpmuRetry.onclick = () => this._startToolInstall('vpmu');
                    const spikeCheck = document.getElementById('wiz-spike-check-btn');
                    if (spikeCheck) spikeCheck.onclick = () => this._checkSpikeTables();
                    const spikeBrowse = document.getElementById('wiz-spike-browse');
                    if (spikeBrowse) spikeBrowse.onclick = () => this.pickPath('wiz-spike-folder');
                    this._enterTool('vpmu');
                }
            });
        }

        this._enterTool('vpx');
        this._watchVisibility('vpx');
    }

    static async _checkSpikeTables() {
        const box = document.getElementById('wiz-spike-tables');
        if (!box) return;
        box.textContent = 'Checking…';
        try {
            const data = await apiFetch('/api/tables?limit=1000');
            const tables = Array.isArray(data) ? data : (data.tables || []);
            if (!tables.length) {
                box.textContent = 'No tables in your library yet. Sets are built per table once tables are added; the Spike tool on the Tools page does the same job later.';
                return;
            }
            const rows = [];
            for (const t of tables) {
                let st = null;
                try {
                    st = await apiFetch(`/api/tools/spike/status/${t.id}`);
                } catch (e) { /* not a Spike table or not readable */ }
                if (st && st.relevant) rows.push({ table: t, status: st });
            }
            if (!rows.length) {
                box.textContent = 'No Spike tables found in your library.';
                return;
            }
            box.innerHTML = rows.map((r) => {
                const name = this._esc(r.table.display_name || r.table.filename || 'Table');
                const msg = this._esc(r.status.message || '');
                const build = r.status.set_status === 'needs_build'
                    ? ` <button class="btn btn-primary" style="font-size: 0.8rem; padding: 4px 10px; margin-left: 0.5rem;" onclick="SetupWizard._buildSpikeSet(${r.table.id}, this)">Build set</button>`
                    : '';
                return `<div style="padding: 0.5rem 0; border-bottom: 1px solid var(--glass-border);"><strong style="color: var(--text-primary);">${name}</strong> ${msg}${build}</div>`;
            }).join('');
        } catch (e) {
            box.textContent = 'Could not check your tables.';
        }
    }

    static async _buildSpikeSet(tableId, btn) {
        if (btn) {
            btn.disabled = true;
            btn.textContent = 'Building…';
        }
        try {
            const res = await apiFetch('/api/tools/spike/build', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ table_id: tableId })
            });
            if (res && res.success) {
                Toast.success('Spike set built');
            } else {
                Toast.error((res && res.error) || 'Build failed');
            }
        } catch (e) {
            Toast.error('Build failed: ' + e.message);
        }
        this._checkSpikeTables();
    }

    static _stepEsdeApp(body, btnNext) {
        const isLinux = this.state.config.platform === 'linux';
        body.innerHTML = `
            <div class="wizard-content-step">
                <h4 style="color: var(--text-primary); margin-top: 1rem; margin-bottom: 1rem; border-bottom: 1px solid var(--border-color); padding-bottom: 8px;">
                    <i class="fas fa-desktop" style="margin-right: 8px;"></i>Install Emulation Station Desktop Edition
                </h4>

                <div style="background: rgba(255,255,255,0.03); padding: 1.5rem; border-radius: var(--radius-lg); border: 1px solid var(--glass-border); margin-bottom: 1.5rem;">
                    <div id="wiz-esde-status" style="color: var(--text-secondary); font-size: 0.95rem; line-height: 1.5; margin-bottom: 1rem;">Checking…</div>
                    ${this._progressHtml('esde')}
                    <div style="display: flex; gap: 0.75rem; flex-wrap: wrap; align-items: center;">
                        <button class="btn btn-primary" id="wiz-esde-install" style="display: none;">
                            <span id="wiz-esde-install-label">Install ES-DE for me</span>
                        </button>
                        <button class="btn btn-secondary" id="wiz-esde-switch" style="display: none;"></button>
                        <button class="btn btn-secondary" id="wiz-esde-retry" style="display: none;">Retry</button>
                    </div>
                    <div id="wiz-esde-switch-warning" style="display: none; margin-top: 1rem; background: rgba(234, 179, 8, 0.08); border: 1px solid rgba(234, 179, 8, 0.35); padding: 1rem; border-radius: 8px;">
                        <p style="font-size: 0.88rem; color: var(--text-secondary); line-height: 1.5; margin: 0 0 0.75rem;">This downloads the managed ES-DE and replaces the copy found here. A backup is kept, and your ES-DE data (settings, ROMs, and media) is not touched.</p>
                        <button class="btn btn-primary" id="wiz-esde-switch-confirm" style="font-size: 0.85rem;">Download the managed copy</button>
                    </div>
                    <div id="wiz-esde-outcome" style="font-size: 0.9rem; margin-top: 0.75rem;"></div>
                </div>

                <details id="wiz-esde-diy">
                    <summary style="cursor: pointer; font-weight: 600; color: var(--text-primary); padding: 0.5rem 0;">Install it yourself</summary>
                    <div style="background: rgba(255,255,255,0.03); padding: 1.5rem; border-radius: var(--radius-lg); border: 1px solid var(--glass-border); margin-top: 0.75rem;">
                        <h4 style="color: var(--text-primary); margin-top: 0; margin-bottom: 1rem;">Install ES-DE yourself</h4>
                        <ol style="color: var(--text-secondary); line-height: 1.8; margin: 0 0 1.5rem; padding-left: 1.2rem; font-size: 0.9rem;">
                            <li>On the cabinet computer, download ES-DE from <a href="${'https://es-de' + '.org/'}" target="_blank" rel="noopener" style="color: var(--accent-blue); text-decoration: none;">es-de.org</a>.</li>
                            ${isLinux ? `
                            <li>Put the ES-DE file in <code style="background: rgba(0,0,0,0.2); padding: 2px 6px; border-radius: 4px; font-size: 0.85rem;">~/Applications</code> and make it executable (<code style="background: rgba(0,0,0,0.2); padding: 2px 6px; border-radius: 4px; font-size: 0.85rem;">chmod +x</code>).</li>
                            ` : `
                            <li>Open the download and drag ES-DE into Applications. If macOS refuses to open it the first time, right-click the app and choose Open.</li>
                            `}
                            <li>Confirm the path below, then choose Check again.</li>
                        </ol>

                        <div class="input-group">
                            <label class="input-label">Emulation Station Desktop Edition App Path</label>
                            <div style="display:flex; gap: 8px;">
                                <input type="text" id="wiz-esde-app-path" class="input-field" value="${this._esc(this.state.config.esde_app_path || '')}" placeholder="${isLinux ? '/usr/bin/es-de' : '/Applications/ES-DE.app'}" style="flex:1;">
                                <button class="btn btn-secondary" id="wiz-esde-browse"><i class="fas fa-folder"></i> Browse</button>
                            </div>
                            <p style="font-size: 0.8rem; color: var(--text-tertiary); margin-top: 4px;">Path to the ES-DE executable or .app bundle</p>
                        </div>

                        <button class="btn btn-secondary" id="wiz-esde-check" style="font-size: 0.85rem; margin-top: 1rem;">Check again</button>
                    </div>
                </details>
            </div>
        `;

        this._wireSaveNext(btnNext);

        const installBtn = document.getElementById('wiz-esde-install');
        if (installBtn) installBtn.onclick = () => this._startToolInstall('esde');
        const retryBtn = document.getElementById('wiz-esde-retry');
        if (retryBtn) retryBtn.onclick = () => this._startToolInstall('esde');
        const switchBtn = document.getElementById('wiz-esde-switch');
        if (switchBtn) {
            switchBtn.onclick = () => {
                const warn = document.getElementById('wiz-esde-switch-warning');
                if (warn) warn.style.display = '';
                switchBtn.style.display = 'none';
            };
        }
        const switchConfirm = document.getElementById('wiz-esde-switch-confirm');
        if (switchConfirm) {
            switchConfirm.onclick = () => {
                const warn = document.getElementById('wiz-esde-switch-warning');
                if (warn) warn.style.display = 'none';
                this._startToolInstall('esde');
            };
        }
        const checkBtn = document.getElementById('wiz-esde-check');
        if (checkBtn) checkBtn.onclick = () => this._checkEsdeAgain();
        const pathInput = document.getElementById('wiz-esde-app-path');
        if (pathInput) {
            pathInput.addEventListener('input', () => { this.state.esdePathEdited = true; });
        }
        const browseBtn = document.getElementById('wiz-esde-browse');
        if (browseBtn) {
            browseBtn.onclick = async () => {
                await this.pickPath('wiz-esde-app-path', true);
                this.state.esdePathEdited = true;
            };
        }

        this._enterTool('esde');
        this._watchVisibility('esde');
    }

    static _stepTablesMedia(body, btnNext) {
        body.innerHTML = `
            <div class="wizard-content-step">
                <h4 style="color: var(--text-primary); margin-top: 1rem; margin-bottom: 1rem; border-bottom: 1px solid var(--border-color); padding-bottom: 8px;">
                    <i class="fas fa-folder-open" style="margin-right: 8px;"></i>Tables & Media
                </h4>

                <div class="input-group" style="margin-bottom: 1.5rem;">
                    <label class="input-label">Tables Directory</label>
                    <div style="display:flex; gap: 8px;">
                        <input type="text" id="wiz-tables-path" class="input-field" value="${this._esc(this.state.config.tables_dir || '')}" style="flex:1;">
                        <button class="btn btn-secondary" onclick="SetupWizard.pickPath('wiz-tables-path')"><i class="fas fa-folder"></i> Browse</button>
                    </div>
                    <p style="font-size: 0.8rem; color: var(--text-tertiary); margin-top: 4px;">
                        Folder containing your VPX tables
                    </p>
                </div>

                ${this.state.sysStatus && this.state.sysStatus.has_flat_layout ? `
                <div style="background: rgba(234, 179, 8, 0.1); border: 1px solid rgba(234, 179, 8, 0.4); border-left: 4px solid #eab308; padding: 1rem; border-radius: 6px; margin-bottom: 1.5rem; color: var(--text-primary);">
                    <h4 style="color: #eab308; margin-top: 0; margin-bottom: 0.5rem; font-size: 0.95rem;">⚠️ Legacy File Layout Detected</h4>
                    <p style="font-size: 0.85rem; line-height: 1.5; margin-bottom: 1rem;">
                        Your tables directory uses the older "flat" layout (all .vpx files mixed together). VPX Manager is designed for the modern per-table-folder layout.
                        <br><br>
                        We can automatically reorganize your files into subfolders. Your original files will be safely copied, not moved, so you can manually delete the old duplicates later.
                    </p>
                    <button id="wiz-btn-migrate-layout" class="btn btn-secondary" style="font-size: 0.85rem; padding: 6px 12px; border-color: rgba(234, 179, 8, 0.5);">
                        Migrate to Per-Table Folders
                    </button>
                </div>
                ` : ''}

                <div class="input-group" style="margin-bottom: 1.5rem;">
                    <label class="input-label">Media Storage Strategy</label>
                    <select id="wiz-esde-media-strategy" class="input-field" onchange="
                        const mediaDirGroup = document.getElementById('wiz-esde-media-dir-group');
                        if (this.value === 'standard') {
                            mediaDirGroup.style.display = 'block';
                        } else {
                            mediaDirGroup.style.display = 'none';
                        }
                    ">
                        <option value="standard" ${this.state.config.media_storage_mode === 'standard' || !this.state.config.media_storage_mode ? 'selected' : ''}>Standard (Store in ES-DE Downloaded Media Directory)</option>
                        <option value="portable" ${this.state.config.media_storage_mode === 'portable' ? 'selected' : ''}>Portable (Store alongside tables in a /media subfolder)</option>
                    </select>
                    <p style="font-size: 0.8rem; color: var(--text-tertiary); margin-top: 4px;">Determines how media paths are written to gamelist.xml and where media is stored.</p>
                </div>

                <div class="input-group" id="wiz-esde-media-dir-group" style="display: ${this.state.config.media_storage_mode === 'standard' || !this.state.config.media_storage_mode ? 'block' : 'none'};">
                    <label class="input-label">ES-DE Downloaded Media Directory</label>
                    <div style="display:flex; gap: 8px;">
                        <input type="text" id="wiz-esde-media-dir" class="input-field" value="${this._esc(this.state.config.esde_media_dir || '')}" style="flex:1;">
                        <button class="btn btn-secondary" onclick="SetupWizard.pickPath('wiz-esde-media-dir')"><i class="fas fa-folder"></i> Browse</button>
                    </div>
                    <p style="font-size: 0.8rem; color: var(--text-tertiary); margin-top: 4px;">Directory for ES-DE downloaded media</p>
                </div>

                <div style="background: rgba(255,255,255,0.03); padding: 1.5rem; border-radius: var(--radius-lg); border: 1px solid var(--glass-border); margin-top: 1.5rem;">
                    <h4 style="color: var(--text-primary); margin-top: 0; margin-bottom: 0.5rem; display: flex; align-items: center; gap: 10px;">
                        <i class="fas fa-layer-group"></i>Install Emulation Station Integrations
                    </h4>
                    <p style="color: var(--text-secondary); font-size: 0.9rem; margin-bottom: 1.2rem;">
                        Configure ES-DE to launch VPX tables and other integrations.
                    </p>
                    <button id="wiz-btn-esde-integrate" class="btn btn-primary" style="display: flex; align-items: center; gap: 8px;">
                        <i class="fas fa-check-circle"></i>Apply Integration
                    </button>
                </div>
            </div>
        `;

        setTimeout(() => {
            const integrateBtn = document.getElementById('wiz-btn-esde-integrate');
            if (integrateBtn) {
                integrateBtn.onclick = async () => {
                    if (integrateBtn.disabled) return;
                    integrateBtn.disabled = true;
                    integrateBtn.style.opacity = '0.7';
                    Toast.info('Applying ES-DE integration...');
                    try {
                        const res = await fetch('/api/tools/esde-integration', { method: 'POST' });
                        const data = await res.json();
                        if (data.success) {
                            Toast.success(data.message || 'ES-DE Integration applied!');
                        } else {
                            Toast.error(data.message || 'Failed to apply integration');
                        }
                    } catch (e) {
                        Toast.error('Failed to apply integration');
                    } finally {
                        integrateBtn.disabled = false;
                        integrateBtn.style.opacity = '1';
                    }
                };
            }

            const migrateBtn = document.getElementById('wiz-btn-migrate-layout');
            if (migrateBtn) {
                migrateBtn.onclick = async () => {
                    if (migrateBtn.disabled) return;
                    migrateBtn.disabled = true;
                    migrateBtn.style.opacity = '0.7';
                    Toast.info('Migrating tables to folders, please wait... (This may take a minute)', 5000);
                    try {
                        const res = await fetch('/api/tools/migrate-flat-layout', { method: 'POST' });
                        const data = await res.json();
                        if (data.success) {
                            Toast.success(data.message);
                            // Refresh status
                            this.state.sysStatus = await apiFetch('/api/system/status');
                            this.render(); // re-render to hide banner
                        } else {
                            Toast.error(data.error || 'Migration failed');
                            migrateBtn.disabled = false;
                            migrateBtn.style.opacity = '1';
                        }
                    } catch (e) {
                        Toast.error('Migration failed: ' + e.message);
                        migrateBtn.disabled = false;
                        migrateBtn.style.opacity = '1';
                    }
                };
            }
        }, 100);

        this._wireSaveNext(btnNext);
    }

    static _stepDisplays(body, btnNext) {
        const isDarwin = this.state.config.platform === 'darwin';
        // Default ON only for users who have never set the switch;
        // once configured, the saved value is the prefill.
        const cursorChecked = this.state.config.hide_cursor_configured
            ? (this.state.config.hide_cursor_enabled ? 'checked' : '')
            : 'checked';
        body.innerHTML = `
            <div class="wizard-content-step">
                <div style="display: flex; justify-content: space-between; align-items: center; width: 100%; border-bottom: 1px solid var(--border-color); padding-bottom: 8px; margin-bottom: 1rem; margin-top: 1rem;">
                    <h4 style="color: var(--text-primary); margin: 0;">
                        <i class="fas fa-desktop" style="margin-right: 8px;"></i>Cabinet Display Profile
                    </h4>
                    <button type="button" class="btn btn-secondary btn-sm" id="wiz-btn-identify" style="font-size: 0.75rem; padding: 4px 8px;">
                        <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><circle cx="12" cy="12" r="10"/><line x1="12" y1="16" x2="12" y2="12"/><line x1="12" y1="8" x2="12.01" y2="8"/></svg>
                        Identify Displays
                    </button>
                </div>
                <p style="color: var(--text-secondary); font-size: 0.9rem; margin-bottom: 1.5rem;">
                    Assign your monitors for Emulation Station and Pup Packs.
                </p>
                <div id="wiz-displays-container">
                    <div style="text-align:center; padding: 2rem;"><i class="fas fa-spinner fa-spin"></i> Loading displays...</div>
                </div>
                ${isDarwin ? `
                <div style="display: flex; align-items: center; justify-content: space-between; margin-top: 1.5rem; padding-top: 1.5rem; border-top: 1px solid var(--glass-border);">
                    <div>
                        <div style="font-weight: 700; color: var(--text-primary); margin-bottom: 2px;">Hide cursor while playing</div>
                        <div style="font-size: 0.8rem; color: var(--text-tertiary); max-width: 420px; line-height: 1.5;">While ES-DE or VPX is running, hide the mouse cursor after it has been still for 15 seconds. Moving the mouse brings it back.</div>
                    </div>
                    <label class="switch" style="flex-shrink: 0;">
                        <input type="checkbox" id="wiz-hide-cursor" ${cursorChecked}>
                        <span class="slider round"></span>
                    </label>
                </div>
                ` : ''}
            </div>
        `;

        setTimeout(() => {
            const btnIdentify = document.getElementById('wiz-btn-identify');
            if (btnIdentify) {
                btnIdentify.onclick = async (e) => {
                    e.preventDefault();
                    btnIdentify.disabled = true;
                    const oldHtml = btnIdentify.innerHTML;
                    btnIdentify.innerHTML = '<div class="spinner" style="width: 12px; height: 12px; border-width: 2px; display: inline-block;"></div>';
                    try {
                        await fetch('/api/displays/identify', { method: 'POST' });
                        Toast.success('Identification overlays sent to all displays');
                    } catch (err) {
                        Toast.error('Failed to trigger display identification');
                    }
                    btnIdentify.disabled = false;
                    btnIdentify.innerHTML = oldHtml;
                };
            }
        }, 100);

        // Fetch displays asynchronously
        setTimeout(async () => {
            try {
                const sysDisplays = await apiFetch('/api/displays');
                const displays = sysDisplays.displays || [];
                const container = document.getElementById('wiz-displays-container');
                if (!container) return;

                if (!displays || displays.length === 0) {
                    container.innerHTML = '<div class="empty-state">No displays detected.</div>';
                    return;
                }

                let selectHtml = '';
                // Find current mappings
                let currentPlayfield = '', currentBg = '', currentDmd = '';
                if (this.state.config.displays) {
                    const pf = this.state.config.displays.find(d => d.role === 'Playfield');
                    if (pf) currentPlayfield = pf.uuid;
                    const bg = this.state.config.displays.find(d => d.role === 'Backglass');
                    if (bg) currentBg = bg.uuid;
                    const dmd = this.state.config.displays.find(d => d.role === 'DMD' || d.role === 'FullDMD');
                    if (dmd) currentDmd = dmd.uuid;
                }

                const renderOptions = (selectedUuid) => {
                    let options = `<option value="">-- None Assigned --</option>`;
                    displays.forEach(d => {
                        const isSelected = d.uuid === selectedUuid ? 'selected' : '';
                        const scaleStr = d.scale_factor > 1.0 ? ` (Scale: ${d.scale_factor}x)` : '';
                        options += `<option value="${d.uuid}" ${isSelected}>[ID: ${d.index}] ${d.name} - ${d.width}x${d.height}${scaleStr}</option>`;
                    });
                    return options;
                };

                selectHtml += `
                    <div style="display: flex; flex-direction: column; gap: var(--space-md); margin-bottom: 1.5rem;">
                        <div class="input-group">
                            <label class="input-label">Playfield Display</label>
                            <select id="wiz-pf-display" class="input-field" data-role="Playfield">${renderOptions(currentPlayfield)}</select>
                        </div>
                        <div class="input-group">
                            <label class="input-label">Backglass Display</label>
                            <select id="wiz-bg-display" class="input-field" data-role="Backglass">${renderOptions(currentBg)}</select>
                        </div>
                        <div class="input-group">
                            <label class="input-label">DMD Display</label>
                            <select id="wiz-dmd-display" class="input-field" data-role="DMD_FullDMD">${renderOptions(currentDmd)}</select>
                        </div>
                    </div>
                    <div style="margin-top: 1.5rem; padding-top: 1.5rem; border-top: 1px solid var(--border-subtle);">
                        <div class="input-group" style="max-width: 400px;">
                            <label class="input-label">Playfield Orientation</label>
                            <select class="input-field" id="wiz-master-orientation">
                                <option value="" ${this.state.config.master_orientation === '' ? 'selected' : ''}>Auto-Detect</option>
                                <option value="0" ${this.state.config.master_orientation === '0' ? 'selected' : ''}>0 Degrees (Landscape)</option>
                                <option value="90" ${this.state.config.master_orientation === '90' ? 'selected' : ''}>90 Degrees</option>
                                <option value="180" ${this.state.config.master_orientation === '180' ? 'selected' : ''}>180 Degrees</option>
                                <option value="270" ${this.state.config.master_orientation === '270' ? 'selected' : ''}>270 Degrees (Portrait)</option>
                            </select>
                            <div style="font-size: 0.75rem; color: var(--text-tertiary); margin-top: 4px;">Sets default rotation in newly generated INI files. Auto-detects based on server primary monitor if left empty.</div>
                        </div>
                    </div>
                    <div style="display: flex; align-items: center; justify-content: space-between; margin-top: 1.5rem; padding-top: 1.5rem; border-top: 1px solid var(--glass-border);">
                        <div>
                            <div style="font-weight: 700; color: var(--text-primary); margin-bottom: 2px;">Enable Backglass Companion</div>
                            <div style="font-size: 0.8rem; color: var(--text-tertiary);">Automatically start with Emulation Station</div>
                        </div>
                        <label class="switch">
                            <input type="checkbox" id="wiz-bg-companion-enabled" ${this.state.config.backglass_enabled ? 'checked' : ''}>
                            <span class="slider round"></span>
                        </label>
                    </div>
                `;

                container.innerHTML = selectHtml;

                // Attach raw displays payload onto container for lookup on save
                container.sysDisplays = displays;

                // Reactive logic for Backglass Companion toggle
                const bgSelect = document.getElementById('wiz-bg-display');
                const companionToggle = document.getElementById('wiz-bg-companion-enabled');

                if (bgSelect && companionToggle) {
                    const updateToggle = () => {
                        const hasSelection = bgSelect.value !== "";
                        companionToggle.disabled = !hasSelection;
                        if (!hasSelection) {
                            companionToggle.checked = false;
                        } else if (bgSelect.dataset.lastValue === "") {
                            // Only auto-enable if we just switched from "None" to a selection
                            companionToggle.checked = true;
                        }
                        bgSelect.dataset.lastValue = bgSelect.value;
                    };

                    bgSelect.addEventListener('change', updateToggle);
                    // Initial state check
                    bgSelect.dataset.lastValue = bgSelect.value;
                    if (bgSelect.value === "") {
                        companionToggle.disabled = true;
                        companionToggle.checked = false;
                    }
                }

            } catch (e) {
                const container = document.getElementById('wiz-displays-container');
                if (container) container.innerHTML = `<div class="empty-state" style="color: var(--accent-red)">Error loading displays</div>`;
            }
        }, 100);

        this._wireSaveNext(btnNext);
    }

    static _stepNvram(body, btnNext) {
        body.innerHTML = `
            <div class="wizard-content-step">
                <div style="display: flex; justify-content: space-between; align-items: center; width: 100%; border-bottom: 1px solid var(--border-color); padding-bottom: 8px; margin-bottom: 1rem; margin-top: 1rem;">
                    <h4 style="color: var(--text-primary); margin: 0; display: flex; align-items: center; gap: 8px;">
                        <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M14.7 6.3a1 1 0 0 0 0 1.4l1.6 1.6a1 1 0 0 0 1.4 0l3.77-3.77a6 6 0 0 1-7.94 7.94l-6.91 6.91a2.12 2.12 0 0 1-3-3l6.91-6.91a6 6 0 0 1 7.94-7.94l-3.76 3.76z"/></svg>
                        NVRAM Manager
                    </h4>
                </div>
                <p style="color: var(--text-secondary); font-size: 0.9rem; margin-bottom: 1.5rem;">
                    Upload pre-initialized NVRAM files to your master repository to prevent "Factory Settings Restored" errors during table boots.
                </p>

                <div style="display: grid; grid-template-columns: 1fr 1fr; gap: 0.75rem; margin-bottom: 1.5rem;">
                    <div style="background: rgba(255,255,255,0.03); padding: 1rem; border-radius: 12px; border: 1px solid var(--glass-border); display: flex; flex-direction: column; align-items: center; justify-content: center; text-align: center;">
                        <a href="${'https://www.vpforums.org/index.php' + '?app=downloads&showfile=1362'}" target="_blank" style="color: var(--accent-blue); text-decoration: none; display: flex; flex-direction: column; align-items: center; gap: 0.5rem; font-weight: 600; font-size: 0.85rem;">
                            <svg width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
                                <path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"></path>
                                <polyline points="15 3 21 3 21 9"></polyline>
                                <line x1="10" y1="14" x2="21" y2="3"></line>
                            </svg>
                            Get NVRAM Pack
                        </a>
                    </div>
                    <button class="btn btn-primary" id="wiz-btn-install-nvrams" style="flex-direction: column; height: auto; padding: 1rem; gap: 0.5rem; font-size: 0.85rem; border-radius: 12px;">
                        <svg width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
                            <polyline points="22 12 18 12 15 21 9 3 6 12 2 12"></polyline>
                        </svg>
                        Install All NVRAMs
                    </button>
                </div>

                <div id="wiz-nvram-dropzone" style="padding: 1.5rem 1rem; border: 2px dashed var(--accent-emerald); border-radius: 16px; text-align: center; cursor: pointer; transition: all 0.2s; background: rgba(16, 185, 129, 0.02); margin-bottom: 1.5rem;">
                    <div style="width: 40px; height: 40px; background: rgba(16, 185, 129, 0.1); border-radius: 10px; display: flex; align-items: center; justify-content: center; margin: 0 auto 0.75rem; color: var(--accent-emerald);">
                        <svg width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
                            <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/>
                            <polyline points="17 8 12 3 7 8"/>
                            <line x1="12" y1="3" x2="12" y2="15"/>
                        </svg>
                    </div>
                    <div style="font-weight: 700; font-size: 0.9rem; color: var(--text-primary);">Drop .nv or .zip files here</div>
                    <input type="file" id="wiz-nvram-file-input" accept=".nv,.zip" multiple style="display: none;">
                </div>

                <div id="wiz-nvram-upload-progress" style="display: none; margin-bottom: 1.5rem; text-align: center; padding: 1.5rem; background: rgba(255,255,255,0.03); border-radius: 12px; border: 1px solid var(--glass-border);">
                    <div class="spinner" style="width: 24px; height: 24px; margin: 0 auto 0.75rem;"></div>
                    <div id="wiz-nvram-progress-text" style="color: var(--text-primary); font-size: 0.85rem; font-weight: 500;">Processing files...</div>
                </div>

                <div id="wiz-nvram-status" style="display: none; padding: 1rem; border-radius: 8px; margin-bottom: 1.5rem; font-size: 0.9rem; text-align: center;"></div>
            </div>
        `;

        setTimeout(() => {
            const showStatus = (msg, type = 'success') => {
                const statusDiv = document.getElementById('wiz-nvram-status');
                if (!statusDiv) return;
                statusDiv.style.display = 'block';
                statusDiv.textContent = msg;
                statusDiv.style.backgroundColor = type === 'error' ? 'rgba(239, 68, 68, 0.1)' : 'rgba(16, 185, 129, 0.1)';
                statusDiv.style.color = type === 'error' ? 'var(--accent-red)' : 'var(--accent-emerald)';
                statusDiv.style.border = `1px solid ${type === 'error' ? 'rgba(239, 68, 68, 0.3)' : 'rgba(16, 185, 129, 0.3)'}`;
            };

            // Load existing count
            fetch('/api/tools/nvram/list')
                .then(res => res.json())
                .then(data => {
                    if (data.files && data.files.length > 0) {
                        showStatus(`You currently have ${data.files.length} NVRAM files in your repository.`);
                    }
                })
                .catch(e => console.error('Failed to load NVRAM count:', e));

            const btnInstall = document.getElementById('wiz-btn-install-nvrams');
            if (btnInstall) {
                btnInstall.onclick = async () => {
                    const originalContent = btnInstall.innerHTML;
                    btnInstall.disabled = true;
                    btnInstall.innerHTML = '<div class="spinner" style="width: 16px; height: 16px; margin-bottom: 0.25rem;"></div> Installing...';
                    const statusDiv = document.getElementById('wiz-nvram-status');
                    if (statusDiv) statusDiv.style.display = 'none';

                    try {
                        const res = await fetch('/api/tools/nvram/install', { method: 'POST' });
                        const data = await res.json();
                        if (data.success) {
                            showStatus(`Successfully installed ${data.installed} NVRAM files.`);
                        } else {
                            showStatus('Installation failed: ' + data.error, 'error');
                        }
                    } catch (e) {
                        showStatus('Error during installation: ' + e.message, 'error');
                    } finally {
                        btnInstall.disabled = false;
                        btnInstall.innerHTML = originalContent;
                    }
                };
            }

            const dropzone = document.getElementById('wiz-nvram-dropzone');
            const input = document.getElementById('wiz-nvram-file-input');
            const progress = document.getElementById('wiz-nvram-upload-progress');
            const progressText = document.getElementById('wiz-nvram-progress-text');

            if (dropzone && input) {
                dropzone.addEventListener('click', () => input.click());
                dropzone.addEventListener('dragover', (e) => {
                    e.preventDefault();
                    dropzone.style.background = 'rgba(16, 185, 129, 0.1)';
                });
                dropzone.addEventListener('dragleave', (e) => {
                    e.preventDefault();
                    dropzone.style.background = 'transparent';
                });

                const handleFiles = async (files) => {
                    if (!files || files.length === 0) return;
                    progress.style.display = 'block';
                    dropzone.style.display = 'none';
                    const statusDiv = document.getElementById('wiz-nvram-status');
                    if (statusDiv) statusDiv.style.display = 'none';

                    try {
                        let totalAdded = 0;
                        let errors = [];
                        for (let i = 0; i < files.length; i++) {
                            const file = files[i];
                            progressText.textContent = `Uploading ${i + 1}/${files.length}: ${file.name}...`;

                            const formData = new FormData();
                            formData.append('file', file);
                            const res = await fetch('/api/tools/nvram/upload', {
                                method: 'POST',
                                body: formData
                            });

                            const data = await res.json();
                            if (data.success) {
                                totalAdded += data.added || 1;
                            } else {
                                errors.push(`${file.name}: ${data.error}`);
                            }
                        }

                        if (errors.length > 0) {
                            showStatus('Some files failed: ' + errors.join(', '), 'error');
                        } else if (totalAdded > 0) {
                            showStatus(`Successfully added ${totalAdded} NVRAM files to repository`);
                        }
                    } catch (e) {
                        showStatus('Upload failed: ' + e.message, 'error');
                    } finally {
                        progress.style.display = 'none';
                        dropzone.style.display = 'block';
                        input.value = '';
                    }
                };

                dropzone.addEventListener('drop', (e) => {
                    e.preventDefault();
                    dropzone.style.background = 'transparent';
                    handleFiles(e.dataTransfer.files);
                });

                input.addEventListener('change', (e) => {
                    handleFiles(e.target.files);
                });
            }
        }, 100);

        btnNext.onclick = () => this.next();
    }

    static _stepScraper(body, btnNext) {
        body.innerHTML = `
            <div class="wizard-content-step">
                <div style="display: flex; justify-content: space-between; align-items: center; width: 100%; border-bottom: 1px solid var(--border-color); padding-bottom: 8px; margin-bottom: 1rem; margin-top: 1rem;">
                    <h4 style="color: var(--text-primary); margin: 0; display: flex; align-items: center; gap: 8px;">
                        <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M20 21v-2a4 4 0 00-4-4H8a4 4 0 00-4 4v2"/><circle cx="12" cy="7" r="4"/></svg>
                        ScreenScraper Account
                    </h4>
                    <a href="${'https://www.screenscraper.fr' + '/membreinscription.php'}" target="_blank" style="font-size: 0.75rem; color: var(--accent-blue); text-decoration: none; display: flex; align-items: center; gap: 4px;">
                        Register for a New Account <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"/><polyline points="15 3 21 3 21 9"/><line x1="10" y1="14" x2="21" y2="3"/></svg>
                    </a>
                </div>
                <p style="color: var(--text-secondary); font-size: 0.9rem; margin-bottom: 1.5rem;">
                    Log in to your ScreenScraper account to enable downloading metadata, wheel art, videos, and more. A free account is required.
                </p>
                <div style="display: grid; grid-template-columns: 1fr 1fr; gap: var(--space-md);">
                    <div class="input-group">
                        <label class="input-label">Username</label>
                        <input class="input-field" id="wiz-ss-user" value="${this._esc(this.state.config.screenscraper_username || '')}" placeholder="ScreenScraper ID">
                    </div>
                    <div class="input-group">
                        <label class="input-label">Password</label>
                        <input class="input-field" type="password" id="wiz-ss-pass" value="${this._esc(this.state.config.screenscraper_password || '')}" placeholder="••••••••">
                    </div>
                </div>
                <div style="margin-top: var(--space-md); display: flex; gap: var(--space-sm); align-items: center;">
                    <button class="btn btn-secondary" id="wiz-btn-test-ss">
                        <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M22 11.08V12a10 10 0 1 1-5.93-9.14"/><polyline points="22 4 12 14.01 9 11.01"/></svg>
                        Test Connection
                    </button>
                    <div id="wiz-ss-test-status" style="font-size: 0.85rem;"></div>
                </div>
            </div>
        `;

        setTimeout(() => {
            const btnTest = document.getElementById('wiz-btn-test-ss');
            if (btnTest) {
                btnTest.onclick = async () => {
                    const statusDiv = document.getElementById('wiz-ss-test-status');
                    statusDiv.innerHTML = '<div class="spinner" style="width: 14px; height: 14px; display: inline-block; vertical-align: middle;"></div> Testing...';

                    try {
                        const user = document.getElementById('wiz-ss-user').value;
                        const pass = document.getElementById('wiz-ss-pass').value;
                        await apiFetch('/api/settings', {
                            method: 'PUT',
                            headers: { 'Content-Type': 'application/json' },
                            body: JSON.stringify({ screenscraper_username: user, screenscraper_password: pass })
                        });
                        const res = await fetch('/api/scraper/test', { method: 'POST' });
                        const result = await res.json();
                        if (result.success) {
                            statusDiv.innerHTML = `<span style="color: var(--accent-green);">✓ ${result.message}</span>`;
                        } else {
                            statusDiv.innerHTML = `<span style="color: var(--accent-red);">✗ ${result.message}</span>`;
                        }
                    } catch (e) {
                        statusDiv.innerHTML = `<span style="color: var(--accent-red);">✗ Error: ${e.message}</span>`;
                    }
                };
            }
        }, 100);

        this._wireSaveNext(btnNext);
    }

    static _stepDatabase(body, btnNext) {
        body.innerHTML = `
            <div class="wizard-content-step" style="text-align: left;">
                <div style="text-align: center; margin-bottom: 2rem;">
                    <h3 style="margin-top: 1rem; margin-bottom: 0.5rem;"><i class="fas fa-database" style="color: var(--accent-purple); margin-right: 10px;"></i>Library Sync</h3>
                    <p style="color: var(--text-secondary); font-size: 0.95rem; margin: 0;">
                        Download the latest databases and scan your local tables to build your library.
                    </p>
                </div>

                <div style="display: flex; flex-direction: column; gap: 1.5rem; max-width: 400px; margin: 0 auto;">
                    <div>
                        <button id="wiz-btn-update-db" class="btn btn-primary" style="padding: 14px 24px; font-size: 1.05rem; width: 100%; justify-content: center; margin-bottom: 0.5rem;">
                            <i class="fas fa-database" style="margin-right: 8px;"></i>
                            Step 1: Update Databases
                        </button>
                        <p style="margin: 0; color: var(--text-secondary); font-size: 0.85rem; text-align: center;">Downloads latest VPS and standalone script hashes</p>
                    </div>

                    <div style="border-top: 1px solid var(--glass-border); padding-top: 1.5rem;">
                        <button id="wiz-scan-btn" class="btn btn-primary" style="padding: 14px 24px; font-size: 1.05rem; width: 100%; justify-content: center; margin-bottom: 0.5rem;">
                            <i class="fas fa-binoculars" id="wiz-scan-icon" style="margin-right: 8px;"></i> Step 2: Scan Tables
                        </button>
                        <p style="margin: 0; color: var(--text-secondary); font-size: 0.85rem; text-align: center;">Scans your directories and builds your local library</p>
                    </div>
                </div>

                <div id="wiz-scan-status" style="margin-top: 2rem; display:none;">
                    <div style="background: var(--glass-bg); padding: 1.5rem; border-radius: 12px; border: 1px solid var(--glass-border);">
                        <div style="display: flex; justify-content: space-between; margin-bottom: 0.75rem; align-items: center;">
                            <div style="display: flex; align-items: center; gap: 0.75rem;">
                                <div class="spinner-sm" id="wiz-scan-spinner"></div>
                                <h4 id="wiz-scan-status-label" style="margin: 0; font-size: 1rem; color: var(--text-primary);">Scanning Tables...</h4>
                            </div>
                            <span id="wiz-scan-progress-text" style="font-size: 0.85rem; font-weight: 600; color: var(--accent-blue);">0 / 0</span>
                        </div>
                        <div style="width: 100%; background-color: rgba(255, 255, 255, 0.05); border-radius: var(--radius-full); overflow: hidden; height: 10px; border: 1px solid rgba(255, 255, 255, 0.05);">
                            <div id="wiz-scan-progress-bar" style="width: 0%; height: 100%; background: linear-gradient(90deg, var(--accent-blue), #60a5fa); transition: width 0.4s cubic-bezier(0.4, 0, 0.2, 1); position: relative;"></div>
                        </div>
                    </div>
                </div>
            </div>
        `;

        // Allow skipping this step
        btnNext.onclick = () => this.next();

        setTimeout(() => {
            const updateBtn = document.getElementById('wiz-btn-update-db');
            if (updateBtn) {
                updateBtn.onclick = async () => {
                    if (updateBtn.disabled) return;
                    updateBtn.disabled = true;
                    updateBtn.style.opacity = '0.7';
                    Toast.show('Updating community databases...', 'info');
                    try {
                        // Sync VPS Database
                        const resVps = await fetch('/api/vps/sync', { method: 'POST' });

                        // Sync Standalone Script Hashes
                        const resHashes = await fetch('/api/vbs-manager/refresh-patches', { method: 'POST' });

                        const dataVps = await resVps.json();
                        Toast.success('Databases updated successfully!');
                    } catch (e) {
                        Toast.error('Failed to update databases');
                    } finally {
                        updateBtn.disabled = false;
                        updateBtn.style.opacity = '1';
                    }
                };
            }

            const scanBtn = document.getElementById('wiz-scan-btn');
            if (scanBtn) {
                scanBtn.onclick = async () => {
                    try {
                        scanBtn.disabled = true;
                        const scanIcon = document.getElementById('wiz-scan-icon');
                        if (scanIcon) {
                            scanIcon.className = 'fas fa-sync-alt fa-spin';
                        }
                        document.getElementById('wiz-scan-status').style.display = 'block';
                        document.getElementById('wiz-scan-spinner').style.display = 'block';
                        document.getElementById('wiz-scan-status-label').textContent = 'Starting scan...';
                        document.getElementById('wiz-scan-progress-bar').style.width = '0%';
                        document.getElementById('wiz-scan-progress-text').textContent = '';

                        await fetch('/api/tables/scan', { method: 'POST' });

                        // Start polling
                        const poll = async () => {
                            try {
                                const res = await fetch('/api/tables/scan/status');
                                const status = await res.json();

                                document.getElementById('wiz-scan-status-label').textContent = status.message || 'Scanning tables...';

                                if (status.total > 0) {
                                    const pct = Math.round((status.current / status.total) * 100);
                                    document.getElementById('wiz-scan-progress-bar').style.width = `${pct}%`;
                                    document.getElementById('wiz-scan-progress-text').textContent = `${status.current} / ${status.total}`;
                                }

                                if (status.status === 'completed' || status.status === 'failed') {
                                    clearInterval(SetupWizard._scanPolling);
                                    document.getElementById('wiz-scan-spinner').style.display = 'none';
                                    const scanIcon = document.getElementById('wiz-scan-icon');
                                    if (scanIcon) {
                                        scanIcon.className = 'fas fa-binoculars';
                                    }

                                    if (status.status === 'failed') {
                                        document.getElementById('wiz-scan-status-label').textContent = 'Scan Failed: ' + (status.error || 'Unknown error');
                                        document.getElementById('wiz-scan-status-label').style.color = 'var(--accent-red)';
                                        scanBtn.disabled = false;
                                    } else {
                                        document.getElementById('wiz-scan-status-label').textContent = 'Scan Complete!';
                                        document.getElementById('wiz-scan-status-label').style.color = 'var(--accent-emerald)';
                                        scanBtn.innerHTML = '<i class="fas fa-check"></i> Scan Complete';
                                    }
                                }
                            } catch (e) {
                                console.error('Scan polling error', e);
                            }
                        };

                        if (SetupWizard._scanPolling) clearInterval(SetupWizard._scanPolling);
                        SetupWizard._scanPolling = setInterval(poll, 1000);
                        poll();
                    } catch (e) {
                        scanBtn.disabled = false;
                        const scanIcon = document.getElementById('wiz-scan-icon');
                        if (scanIcon) {
                            scanIcon.className = 'fas fa-binoculars';
                        }
                        document.getElementById('wiz-scan-status-label').textContent = 'Scan failed: ' + e.message;
                        document.getElementById('wiz-scan-status-label').style.color = 'var(--accent-red)';
                    }
                };
            }
        }, 100);
    }

    static _stepFinish(body, btnNext) {
        btnNext.style.display = 'none';

        body.innerHTML = `
            <div class="wizard-content-step" id="wiz-finish-step" style="text-align: center; padding-top: 2rem;">
                <div class="spinner" style="width: 40px; height: 40px; margin: 0 auto 1.5rem;"></div>
                <p style="color: var(--text-secondary);">Finalizing setup...</p>
            </div>
        `;

        // Fetch stats and update UI
        setTimeout(async () => {
            let summaryHtml = '';
            let finishLabel = 'Finish';
            try {
                const stats = await apiFetch('/api/tables/stats');
                let vpxOk = false;
                let esdeOk = false;
                try {
                    const v = await apiFetch('/api/tools/vpx-standalone/status');
                    vpxOk = !!v.install_exists;
                } catch (e) { /* treated as a gap below */ }
                try {
                    const s = await apiFetch('/api/tools/esde-app/update/status');
                    esdeOk = !!s.installed_version
                        || s.state === 'up_to_date'
                        || s.state === 'update_available'
                        || s.state === 'unknown_version';
                } catch (e) { /* treated as a gap below */ }

                const gaps = [];
                if (!vpxOk) gaps.push('VPX is not installed yet.');
                if (!esdeOk) gaps.push('ES-DE is not installed yet.');
                if (!stats.total_tables) gaps.push('No tables in your library yet.');

                if (gaps.length) {
                    finishLabel = 'Skip Wizard';
                    summaryHtml = `
                        <div style="background: rgba(234, 179, 8, 0.08); border: 1px solid rgba(234, 179, 8, 0.35); padding: 1rem 1.25rem; border-radius: 12px; margin-bottom: 2rem; text-align: left;">
                            <h4 style="color: var(--text-primary); margin: 0 0 0.5rem;">Still to set up</h4>
                            <ul style="color: var(--text-secondary); line-height: 1.7; margin: 0; padding-left: 1.2rem; font-size: 0.9rem;">
                                ${gaps.map(g => `<li>${g}</li>`).join('')}
                            </ul>
                            <p style="color: var(--text-secondary); font-size: 0.85rem; margin: 0.5rem 0 0;">You can finish now and set these up later from the Tools page.</p>
                        </div>
                    `;
                } else {
                    summaryHtml = `
                        <div style="background: rgba(16, 185, 129, 0.08); border: 1px solid rgba(16, 185, 129, 0.35); padding: 1rem 1.25rem; border-radius: 12px; margin-bottom: 2rem; text-align: left;">
                            <p style="color: var(--text-secondary); font-size: 0.9rem; margin: 0;">Everything is in place: VPX and ES-DE are installed, and your library has ${stats.total_tables} tables.</p>
                        </div>
                    `;
                }

                const finishContainer = document.getElementById('wiz-finish-step');
                if (!finishContainer) return;
                const finishBtnHtml = `
                    <div style="margin-top: 1.5rem;">
                        <button class="btn btn-secondary" onclick="SetupWizard.finish();" style="padding: 10px 20px;">${finishLabel}</button>
                    </div>
                `;

                if (stats.total_tables > 0) {
                    // Tables found - Show Matching & Scraping instructions
                    finishContainer.innerHTML = summaryHtml + `
                        <div style="width: 80px; height: 80px; border-radius: 50%; background: var(--accent-emerald); display: flex; align-items: center; justify-content: center; margin: 0 auto 1.5rem auto; box-shadow: 0 4px 15px rgba(16, 185, 129, 0.3);">
                            <svg width="40" height="40" viewBox="0 0 24 24" fill="none" stroke="white" stroke-width="3" stroke-linecap="round" stroke-linejoin="round"><path d="M20 6L9 17l-5-5"></path></svg>
                        </div>
                        <h2 style="margin-bottom: 1rem;">Core Setup Complete!</h2>
                        <p style="color: var(--text-secondary); line-height: 1.6; margin-bottom: 1.5rem;">
                            Your environment is configured, directories are set, and your library has been scanned (${stats.total_tables} tables found). However, your tables still need artwork, videos, and metadata.
                        </p>

                        <div style="background: rgba(255,255,255,0.03); padding: 1.5rem; border-radius: 12px; border: 1px solid var(--glass-border); margin-bottom: 2rem; text-align: left;">
                            <h4 style="color: var(--text-primary); margin-top: 0; margin-bottom: 1rem; display: flex; align-items: center; gap: 8px;">
                                <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"></path><polyline points="14 2 14 8 20 8"></polyline><line x1="16" y1="13" x2="8" y2="13"></line><line x1="16" y1="17" x2="8" y2="17"></line><polyline points="10 9 9 9 8 9"></polyline></svg>
                                Final Steps: Matching & Scraping
                            </h4>
                            <p style="color: var(--text-secondary); font-size: 0.9rem; margin-bottom: 1.5rem; line-height: 1.5;">
                                To get the most out of your library, follow these two final steps using their dedicated tools:
                            </p>

                            <div style="display: flex; flex-direction: column; gap: 1.5rem;">
                                <div style="display: flex; gap: 1rem; align-items: flex-start;">
                                    <div style="display: flex; align-items: center; justify-content: center; width: 44px; height: 44px; border: 2px solid var(--accent-orange, #f59e0b); border-radius: 12px; background: rgba(245, 158, 11, 0.05); color: var(--accent-orange, #f59e0b); flex-shrink: 0; box-shadow: 0 0 10px rgba(245, 158, 11, 0.2);">
                                        <svg width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M10 13a5 5 0 0 0 7.54.54l3-3a5 5 0 0 0-7.07-7.07l-1.72 1.71"></path><path d="M14 11a5 5 0 0 0-7.54-.54l-3 3a5 5 0 0 0 7.07 7.07l1.71-1.71"></path></svg>
                                    </div>
                                    <div>
                                        <h5 style="margin: 0 0 4px 0; color: var(--text-primary); font-size: 0.95rem;">1. Match Table VPS IDs</h5>
                                        <p style="margin: 0; color: var(--text-secondary); font-size: 0.85rem; line-height: 1.4;">
                                            First, match your existing tables to the Virtual Pinball Spreadsheet. In the Tables list, look for the orange link button to match any tables that haven't been automatically identified already.
                                        </p>
                                    </div>
                                </div>

                                <div style="display: flex; gap: 1rem; align-items: flex-start;">
                                    <div style="display: flex; flex-direction: column; gap: 6px; flex-shrink: 0;">
                                        <div style="display: flex; align-items: center; gap: 8px;">
                                            <div style="display: flex; align-items: center; justify-content: center; width: 44px; height: 44px; border: 2px solid var(--accent-red, #ef4444); border-radius: 12px; background: rgba(239, 68, 68, 0.05); color: var(--text-secondary); box-shadow: 0 0 10px rgba(239, 68, 68, 0.2);">
                                                <svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="3" width="18" height="18" rx="2" ry="2"></rect><circle cx="8.5" cy="8.5" r="1.5"></circle><polyline points="21 15 16 10 5 21"></polyline></svg>
                                            </div>
                                        </div>
                                    </div>
                                    <div>
                                        <h5 style="margin: 0 0 4px 0; color: var(--text-primary); font-size: 0.95rem;">2. Scrape Media Files</h5>
                                        <p style="margin: 0; color: var(--text-secondary); font-size: 0.85rem; line-height: 1.4;">
                                            Once matched, go to the Tables Media page. Use the <span style="background: var(--accent-blue, #3b82f6); color: white; padding: 3px 8px; border-radius: 6px; font-weight: 500; font-size: 0.8rem; white-space: nowrap; margin: 0 4px; display: inline-flex; align-items: center; gap: 6px;"><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="3" width="18" height="18" rx="2" ry="2"></rect><circle cx="8.5" cy="8.5" r="1.5"></circle><polyline points="21 15 16 10 5 21"></polyline></svg>Scrape All Missing</span> button to download artwork, videos, and metadata.
                                        </p>
                                    </div>
                                </div>
                            </div>
                        </div>

                        <div style="display: flex; gap: 1rem; justify-content: center;">
                            <button class="btn btn-primary" onclick="window.location.hash = 'tables/list'; SetupWizard.finish();" style="padding: 12px 24px; font-size: 1rem;">
                                Match Table VPS IDs
                            </button>
                            <button class="btn btn-secondary" onclick="window.location.hash = 'tables/media'; SetupWizard.finish();" style="padding: 12px 24px; font-size: 1rem;">
                                Go to Media Scraper
                            </button>
                        </div>
                    ` + finishBtnHtml;
                } else {
                    // No tables found - Show Add First Table instructions
                    finishContainer.innerHTML = summaryHtml + `
                        <div style="width: 80px; height: 80px; border-radius: 50%; background: var(--accent-blue); display: flex; align-items: center; justify-content: center; margin: 0 auto 1.5rem auto; box-shadow: 0 4px 15px rgba(59, 130, 246, 0.3);">
                            <svg width="40" height="40" viewBox="0 0 24 24" fill="none" stroke="white" stroke-width="3" stroke-linecap="round" stroke-linejoin="round"><path d="M12 5v14M5 12h14"></path></svg>
                        </div>
                        <h2 style="margin-bottom: 1rem;">Ready to Add Your First Table?</h2>
                        <p style="color: var(--text-secondary); line-height: 1.6; margin-bottom: 1.5rem;">
                            Your environment is configured, but your library is currently empty. Let's get your first table installed!
                        </p>

                        <div style="background: rgba(255,255,255,0.03); padding: 1.5rem; border-radius: 12px; border: 1px solid var(--glass-border); margin-bottom: 2rem; text-align: left;">
                            <h4 style="color: var(--text-primary); margin-top: 0; margin-bottom: 1rem; display: flex; align-items: center; gap: 8px;">
                                <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"></path><polyline points="14 2 14 8 20 8"></polyline><line x1="12" y1="18" x2="12" y2="12"></line><line x1="9" y1="15" x2="15" y2="15"></line></svg>
                                Next Step: Automated Table Import
                            </h4>
                            <p style="color: var(--text-secondary); font-size: 0.9rem; margin-bottom: 1.5rem; line-height: 1.5;">
                                Adding a table in VPX Manager is a guided process that handles the heavy lifting for you:
                            </p>

                            <div style="display: flex; flex-direction: column; gap: 1.5rem;">
                                <div style="display: flex; gap: 1rem; align-items: flex-start;">
                                    <div style="display: flex; align-items: center; justify-content: center; width: 44px; height: 44px; border: 2px solid var(--accent-blue); border-radius: 12px; background: rgba(59, 130, 246, 0.05); color: var(--accent-blue); flex-shrink: 0; box-shadow: 0 0 10px rgba(59, 130, 246, 0.2);">
                                        <svg width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="17 8 12 3 7 8"/><line x1="12" y1="3" x2="12" y2="15"/></svg>
                                    </div>
                                    <div>
                                        <h5 style="margin: 0 0 4px 0; color: var(--text-primary); font-size: 0.95rem;">1. Add New Table</h5>
                                        <p style="margin: 0; color: var(--text-secondary); font-size: 0.85rem; line-height: 1.4;">
                                            Go to the <strong>Add New Table</strong> page. You can drag and drop a .vpx file or browse for one on your computer to start the import.
                                        </p>
                                    </div>
                                </div>

                                <div style="display: flex; gap: 1rem; align-items: flex-start;">
                                    <div style="display: flex; align-items: center; justify-content: center; width: 44px; height: 44px; border: 2px solid var(--accent-emerald); border-radius: 12px; background: rgba(16, 185, 129, 0.05); color: var(--accent-emerald); flex-shrink: 0; box-shadow: 0 0 10px rgba(16, 185, 129, 0.2);">
                                        <svg width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"></path></svg>
                                    </div>
                                    <div>
                                        <h5 style="margin: 0 0 4px 0; color: var(--text-primary); font-size: 0.95rem;">2. Automated Setup</h5>
                                        <p style="margin: 0; color: var(--text-secondary); font-size: 0.85rem; line-height: 1.4;">
                                            The wizard will help you match the table to the VPS, download the correct ROM, and patch the table script automatically for standalone compatibility.
                                        </p>
                                    </div>
                                </div>
                            </div>
                        </div>

                        <div style="display: flex; gap: 1rem; justify-content: center;">
                            <button class="btn btn-primary" onclick="window.location.hash = 'upload'; SetupWizard.finish();" style="padding: 12px 24px; font-size: 1rem;">
                                Add Your First Table
                            </button>
                        </div>
                    ` + finishBtnHtml;
                }
            } catch (e) {
                console.error('Failed to fetch stats for finish step:', e);
                // Fallback to original content if API fails
                const finishContainer = document.getElementById('wiz-finish-step');
                if (finishContainer) finishContainer.innerHTML = `
                    <div style="width: 80px; height: 80px; border-radius: 50%; background: var(--accent-emerald); display: flex; align-items: center; justify-content: center; margin: 0 auto 1.5rem auto; box-shadow: 0 4px 15px rgba(16, 185, 129, 0.3);">
                        <svg width="40" height="40" viewBox="0 0 24 24" fill="none" stroke="white" stroke-width="3" stroke-linecap="round" stroke-linejoin="round"><path d="M20 6L9 17l-5-5"></path></svg>
                    </div>
                    <h2 style="margin-bottom: 1rem;">Core Setup Complete!</h2>
                    <p style="color: var(--text-secondary); line-height: 1.6; margin-bottom: 1.5rem;">
                        Your environment is configured. However, your tables still need artwork, videos, and metadata.
                    </p>
                    <div style="display: flex; gap: 1rem; justify-content: center;">
                        <button class="btn btn-primary" onclick="window.location.hash = 'tables/list'; SetupWizard.finish();" style="padding: 12px 24px; font-size: 1rem;">
                            Go to Library
                        </button>
                    </div>
                    <div style="margin-top: 1.5rem;">
                        <button class="btn btn-secondary" onclick="SetupWizard.finish();" style="padding: 10px 20px;">Finish</button>
                    </div>
                `;
            }
        }, 100);
    }
}
