/* ═══════════════════════════════════════════════════════════
   Tools Page
   ═══════════════════════════════════════════════════════════ */

const ToolsPage = {
    render() {
        if (this._vpmuPoll) {
            clearTimeout(this._vpmuPoll);
            this._vpmuPoll = null;
        }
        if (this._htPoll) {
            clearTimeout(this._htPoll);
            this._htPoll = null;
        }
        const container = document.getElementById('page-container');
        container.innerHTML = `
            <div class="page-header">
                <h1 class="page-title">Tools</h1>
                <p class="page-subtitle">Maintenance and tools for your Visual Pinball installation</p>
            </div>

            <div class="tools-groups" id="tools-grid" style="visibility: hidden;">
                <!-- Group 1: Core Apps & ES-DE -->
                <div class="tools-group" data-tool-group="core">
                    <div class="tools-group-header">Core Apps &amp; ES-DE</div>
                    <div class="settings-grid tools-group-grid">
                        <!-- VPX Standalone Card -->
                        <div class="settings-section" data-plugin-card="vpx-standalone">
                            <div class="settings-section-title" style="display: flex; align-items: center;">
                                <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
                                    <circle cx="12" cy="12" r="10"></circle>
                                    <circle cx="12" cy="12" r="3"></circle>
                                </svg>
                                VPX Standalone
                                <span style="margin-left: auto; display: flex; gap: 0.4rem;">
                                    <span id="badge-card-vpxsa-release" class="badge" style="display: none; font-size: 0.72rem; font-weight: 600;"></span>
                                    <span id="badge-card-vpxsa-nightly" class="badge" style="display: none; font-size: 0.72rem; font-weight: 600;"></span>
                                </span>
                            </div>
                            <div class="card">
                                <div class="card-body">
                                    <p style="color: var(--text-secondary); margin-bottom: 1rem; line-height: 1.5; font-size: 0.9rem;">
                                        Install and update Visual Pinball X using official releases or nightly builds.
                                    </p>
                                    <button class="btn btn-primary" onclick="ToolsPage.openVpxStandalonePanel()">
                                        <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
                                            <path d="M12 20h9M16.5 3.5a2.121 2.121 0 0 1 3 3L7 19l-4 1 1-4L16.5 3.5z"></path>
                                        </svg>
                                        Configure VPX Standalone
                                    </button>
                                </div>
                            </div>
                        </div>

                        <!-- ES-DE App Card -->
                        <div class="settings-section" data-plugin-card="esde-app">
                            <div class="settings-section-title" style="display: flex; align-items: center;">
                                <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
                                    <line x1="6" y1="12" x2="10" y2="12"></line>
                                    <line x1="8" y1="10" x2="8" y2="14"></line>
                                    <line x1="15" y1="13" x2="15.01" y2="13"></line>
                                    <line x1="18" y1="11" x2="18.01" y2="11"></line>
                                    <path d="M17.32 5H6.68a4 4 0 0 0-3.978 3.59c-.006.052-.01.101-.017.152C2.604 9.416 2 14.456 2 16a3 3 0 0 0 3 3c1 0 1.5-.5 2-1l1.414-1.414A2 2 0 0 1 9.828 16h4.344a2 2 0 0 1 1.414.586L17 18c.5.5 1 1 2 1a3 3 0 0 0 3-3c0-1.545-.604-6.584-.685-7.258-.007-.05-.011-.1-.017-.151A4 4 0 0 0 17.32 5z"></path>
                                </svg>
                                ES-DE App
                                <span id="badge-card-esde-app" class="badge" style="display: none; margin-left: auto; font-size: 0.72rem; font-weight: 600;"></span>
                            </div>
                            <div class="card">
                                <div class="card-body">
                                    <p style="color: var(--text-secondary); margin-bottom: 1rem; line-height: 1.5; font-size: 0.9rem;">
                                        Install and update the ES-DE app with automatic update checks.
                                    </p>
                                    <button class="btn btn-primary" onclick="ToolsPage.openEsdeAppPanel()">
                                        <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
                                            <path d="M12 20h9M16.5 3.5a2.121 2.121 0 0 1 3 3L7 19l-4 1 1-4L16.5 3.5z"></path>
                                        </svg>
                                        Manage ES-DE App
                                    </button>
                                </div>
                            </div>
                        </div>

                        <!-- ES-DE Integration Card -->
                        <div class="settings-section" data-plugin-card="esde-integration">
                            <div class="settings-section-title">
                                <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
                                    <path d="M12 2L2 7l10 5 10-5-10-5zM2 17l10 5 10-5M2 12l10 5 10-5"/>
                                </svg>
                                Install Emulation Station Integrations
                            </div>
                            <div class="card">
                                <div class="card-body">
                                    <p style="color: var(--text-secondary); margin-bottom: 1rem; line-height: 1.5; font-size: 0.9rem;">
                                        Configure ES-DE to launch VPX tables and other integrations.
                                    </p>
                                    <button class="btn btn-primary" id="btn-apply-esde">
                                        <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
                                            <path d="M22 11.08V12a10 10 0 1 1-5.93-9.14"></path>
                                            <polyline points="22 4 12 14.01 9 11.01"></polyline>
                                        </svg>
                                        Apply Integration
                                    </button>
                                </div>
                            </div>
                        </div>

                        <!-- Backglass Companion Card -->
                        <div class="settings-section" data-plugin-card="backglass-companion">
                            <div class="settings-section-title">
                                <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
                                    <rect x="2" y="3" width="20" height="14" rx="2" ry="2"/><line x1="8" y1="21" x2="16" y2="21"/><line x1="12" y1="17" x2="12" y2="21"/>
                                </svg>
                                ES-DE Backglass Companion (Beta)
                            </div>
                            <div class="card">
                                <div class="card-body">
                                    <p style="color: var(--text-secondary); margin-bottom: 1rem; line-height: 1.5; font-size: 0.9rem;">
                                        A custom SDL2 companion script to show the backglass on a secondary monitor while browsing Emulation Station.
                                    </p>
                                    <button class="btn btn-primary" onclick="ToolsPage.openBackglassPanel()">
                                        <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
                                            <path d="M12 20h9M16.5 3.5a2.121 2.121 0 0 1 3 3L7 19l-4 1 1-4L16.5 3.5z"></path>
                                        </svg>
                                        Configure Backglass
                                    </button>
                                </div>
                            </div>
                        </div>
                    </div>
                </div>

                <!-- Group 2: Table & File Tools -->
                <div class="tools-group" data-tool-group="tables">
                    <div class="tools-group-header">Table &amp; File Tools</div>
                    <div class="settings-grid tools-group-grid">
                        <!-- INI Manager Card -->
                        <div class="settings-section" data-plugin-card="ini-manager">
                            <div class="settings-section-title">
                                <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
                                    <path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"></path>
                                    <polyline points="14 2 14 8 20 8"></polyline>
                                    <line x1="12" y1="18" x2="12" y2="12"></line>
                                    <line x1="9" y1="15" x2="15" y2="15"></line>
                                </svg>
                                INI Manager
                            </div>
                            <div class="card">
                                <div class="card-body">
                                    <p style="color: var(--text-secondary); margin-bottom: 1rem; line-height: 1.5; font-size: 0.9rem;">
                                        Manage and generate table-specific INI files. Includes a code editor and configuration quick-fixes.
                                    </p>
                                    <button class="btn btn-primary" onclick="window.location.hash = 'ini-manager'">
                                        <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
                                            <path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"></path>
                                            <polyline points="15 3 21 3 21 9"></polyline>
                                            <line x1="10" y1="14" x2="21" y2="3"></line>
                                        </svg>
                                        Open INI Manager
                                    </button>
                                </div>
                            </div>
                        </div>

                        <!-- VBS Manager Card -->
                        <div class="settings-section" data-plugin-card="vbs-manager">
                            <div class="settings-section-title">
                                <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
                                    <path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"></path>
                                    <polyline points="14 2 14 8 20 8"></polyline>
                                    <line x1="16" y1="13" x2="8" y2="13"></line>
                                    <line x1="16" y1="17" x2="8" y2="17"></line>
                                    <polyline points="10 9 9 9 8 9"></polyline>
                                </svg>
                                VBS Manager
                            </div>
                            <div class="card">
                                <div class="card-body">
                                    <p style="color: var(--text-secondary); margin-bottom: 1rem; line-height: 1.5; font-size: 0.9rem;">
                                        Extract and patch VBScript files for your tables. Includes a code editor and automatic patched file detection.
                                    </p>
                                    <button class="btn btn-primary" onclick="window.location.hash = 'vbs-manager'">
                                        <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
                                            <path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"></path>
                                            <polyline points="15 3 21 3 21 9"></polyline>
                                            <line x1="10" y1="14" x2="21" y2="3"></line>
                                        </svg>
                                        Open VBS Manager
                                    </button>
                                </div>
                            </div>
                        </div>

                        <!-- NVRAM Management Card -->
                        <div class="settings-section" data-plugin-card="nvram">
                            <div class="settings-section-title">
                                <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
                                    <path d="M14.7 6.3a1 1 0 0 0 0 1.4l1.6 1.6a1 1 0 0 0 1.4 0l3.77-3.77a6 6 0 0 1-7.94 7.94l-6.91 6.91a2.12 2.12 0 0 1-3-3l6.91-6.91a6 6 0 0 1 7.94-7.94l-3.76 3.76z"/>
                                </svg>
                                NVRAM Assistance
                            </div>
                            <div class="card">
                                <div class="card-body">
                                    <p style="color: var(--text-secondary); margin-bottom: 1rem; line-height: 1.5; font-size: 0.9rem;">
                                        Import and store pre-initialized NVRAM files in a master repository. This helps prevent "Factory Settings Restored" errors on certain tables.
                                    </p>
                                    <button class="btn btn-primary" onclick="ToolsPage.openNvramManager()">
                                        <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
                                            <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/>
                                            <polyline points="17 8 12 3 7 8"/>
                                            <line x1="12" y1="3" x2="12" y2="15"/>
                                        </svg>
                                        Open NVRAM Manager
                                    </button>
                                </div>
                            </div>
                        </div>

                        <!-- PUP Pack Manager Card -->
                        <div class="settings-section" data-plugin-card="puppack-manager">
                            <div class="settings-section-title">
                                <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
                                    <rect x="2" y="3" width="20" height="14" rx="2" ry="2"/><line x1="8" y1="21" x2="16" y2="21"/><line x1="12" y1="17" x2="12" y2="21"/>
                                </svg>
                                PUP Pack Manager
                            </div>
                            <div class="card">
                                <div class="card-body">
                                    <p style="color: var(--text-secondary); margin-bottom: 1rem; line-height: 1.5; font-size: 0.9rem;">
                                        Configure screen layouts and options for installed PUP Packs.
                                    </p>
                                    <button class="btn btn-primary" onclick="window.location.hash = 'puppack-manager'">
                                        <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
                                            <path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"></path>
                                            <polyline points="15 3 21 3 21 9"></polyline>
                                            <line x1="10" y1="14" x2="21" y2="3"></line>
                                        </svg>
                                        Open PUP Pack Manager
                                    </button>
                                </div>
                            </div>
                        </div>
                    </div>
                </div>

                <!-- Group 3: Add-ons & Hardware -->
                <div class="tools-group" data-tool-group="addons">
                    <div class="tools-group-header">Add-ons &amp; Hardware</div>
                    <div class="settings-grid tools-group-grid" id="tools-group-addons-grid">
                        <!-- VPMU Card (VPMU plugin + game database) -->
                        <div class="settings-section" data-plugin-card="stern-spike-2">
                            <div class="settings-section-title" style="display: flex; align-items: center;">
                                <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
                                    <polygon points="13 2 3 14 12 14 11 22 21 10 12 10 13 2"></polygon>
                                </svg>
                                VPMU
                                <span style="margin-left: auto; display: flex; gap: 0.4rem;">
                                    <span id="badge-card-spike" class="badge" style="display: none; font-size: 0.72rem; font-weight: 600;"></span>
                                    <span id="badge-card-sets-db" class="badge" style="display: none; font-size: 0.72rem; font-weight: 600;"></span>
                                </span>
                            </div>
                            <div class="card">
                                <div class="card-body">
                                    <p style="color: var(--text-secondary); margin-bottom: 1rem; line-height: 1.5; font-size: 0.9rem;">
                                        Manage the VPMU plugin and game database for Stern Spike 1 &amp; Spike 2, Chicago Gaming, Pedretti Gaming, Spooky Pinball, American Pinball, and Dutch Pinball tables. (Spike 3 is not supported yet.)
                                    </p>
                                    <button class="btn btn-primary" onclick="ToolsPage.openSpikePanel()">
                                        <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
                                            <path d="M12 20h9M16.5 3.5a2.121 2.121 0 0 1 3 3L7 19l-4 1 1-4L16.5 3.5z"></path>
                                        </svg>
                                        Configure VPMU
                                    </button>
                                </div>
                            </div>
                        </div>

                        <!-- DMD Colorization Converter Card -->
                        <div class="settings-section" data-plugin-card="pac2vni">
                            <div class="settings-section-title">
                                <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
                                    <path d="M12 2.69l5.66 5.66a8 8 0 1 1-11.31 0z"/>
                                </svg>
                                DMD Colorization Converter
                            </div>
                            <div class="card">
                                <div class="card-body">
                                    <p style="color: var(--text-secondary); margin-bottom: 1rem; line-height: 1.5; font-size: 0.9rem;">
                                        Convert DMD color files in your table folders — Pin2DMD .pac and Serum .cRZ — into the formats VPX 10.9 loads, or drop in a new file and pick its table.
                                    </p>
                                    <button class="btn btn-primary" onclick="ToolsPage.openPacConverter()">
                                        <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
                                            <polyline points="23 4 23 10 17 10"></polyline>
                                            <path d="M20.49 15a9 9 0 1 1-2.12-9.36L23 10"></path>
                                        </svg>
                                        Open DMD Colorization Converter
                                    </button>
                                </div>
                            </div>
                        </div>

                        <!-- Head Tracking Card -->
                        <div class="settings-section" data-plugin-card="headtracking">
                            <div class="settings-section-title" style="display: flex; align-items: center;">
                                <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
                                    <circle cx="12" cy="12" r="3"></circle>
                                    <path d="M2 12s3.5-7 10-7 10 7 10 7-3.5 7-10 7-10-7-10-7z"></path>
                                </svg>
                                Head Tracking
                                <span id="badge-card-ht" class="badge" style="display: none; margin-left: auto; font-size: 0.72rem; font-weight: 600;"></span>
                            </div>
                            <div class="card">
                                <div class="card-body">
                                    <p style="color: var(--text-secondary); margin-bottom: 1rem; line-height: 1.5; font-size: 0.9rem;">
                                        Add head-tracked 3D view to VPX using a webcam or Kinect.
                                    </p>
                                    <button class="btn btn-primary" onclick="ToolsPage.openHeadTrackingPanel()">
                                        <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
                                            <path d="M12 20h9M16.5 3.5a2.121 2.121 0 0 1 3 3L7 19l-4 1 1-4L16.5 3.5z"></path>
                                        </svg>
                                        Configure Head Tracking
                                    </button>
                                </div>
                            </div>
                        </div>
                    </div>
                </div>
            </div>

            <!-- NVRAM Manager Detail Panel -->
            <div class="detail-panel" id="nvram-manager-panel" data-plugin-panel="nvram">
                <div class="detail-panel-header">
                    <div style="display: flex; align-items: center; gap: 0.75rem;">
                         <div style="width: 32px; height: 32px; background: rgba(16, 185, 129, 0.12); border-radius: 8px; display: flex; align-items: center; justify-content: center; color: var(--accent-emerald);">
                            <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
                                <path d="M14.7 6.3a1 1 0 0 0 0 1.4l1.6 1.6a1 1 0 0 0 1.4 0l3.77-3.77a6 6 0 0 1-7.94 7.94l-6.91 6.91a2.12 2.12 0 0 1-3-3l6.91-6.91a6 6 0 0 1 7.94-7.94l-3.76 3.76z"/>
                            </svg>
                         </div>
                         <h3 class="card-title" style="margin: 0; font-size: 1.1rem;">NVRAM Manager</h3>
                    </div>
                    <button class="btn-icon" onclick="ToolsPage.closeNvramManager()">
                        <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg>
                    </button>
                </div>
                <div class="detail-panel-body" id="nvram-manager-body"></div>
                <div class="detail-panel-footer" id="nvram-manager-footer" style="padding: 1rem; border-top: 1px solid var(--glass-border); display: none; justify-content: flex-end;">
                    <button class="btn btn-secondary" style="background: rgba(239, 68, 68, 0.1); color: #ef4444; border-color: rgba(239, 68, 68, 0.2);" onclick="ToolsPage.deleteAllNvramFiles()">
                        <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
                            <polyline points="3 6 5 6 21 6"></polyline>
                            <path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6m3 0V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"></path>
                            <line x1="10" y1="11" x2="10" y2="17"></line>
                            <line x1="14" y1="11" x2="14" y2="17"></line>
                        </svg>
                        Delete All Files
                    </button>
                </div>
            </div>

            <!-- DMD Colorization Converter Detail Panel -->
            <div class="detail-panel" id="pac-converter-panel" data-plugin-panel="pac2vni">
                <div class="detail-panel-header">
                    <div style="display: flex; align-items: center; gap: 0.75rem;">
                         <div style="width: 32px; height: 32px; background: rgba(249, 115, 22, 0.12); border-radius: 8px; display: flex; align-items: center; justify-content: center; color: #f97316;">
                            <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
                                <path d="M12 2.69l5.66 5.66a8 8 0 1 1-11.31 0z"/>
                            </svg>
                         </div>
                         <h3 class="card-title" style="margin: 0; font-size: 1.1rem;">DMD Colorization Converter</h3>
                    </div>
                    <button class="btn-icon" onclick="ToolsPage.closePacConverter()">
                        <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg>
                    </button>
                </div>
                <div class="detail-panel-body" id="pac-converter-body"></div>
            </div>

            <!-- Backglass Configuration Panel -->
            <div class="detail-panel" id="backglass-panel" data-plugin-panel="backglass-companion">
                <div class="detail-panel-header">
                    <div style="display: flex; align-items: center; gap: 0.75rem;">
                         <div style="width: 32px; height: 32px; background: rgba(251, 191, 36, 0.12); border-radius: 8px; display: flex; align-items: center; justify-content: center; color: var(--accent-amber);">
                            <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
                                <rect x="2" y="3" width="20" height="14" rx="2" ry="2"/><line x1="8" y1="21" x2="16" y2="21"/><line x1="12" y1="17" x2="12" y2="21"/>
                            </svg>
                         </div>
                         <h3 class="card-title" style="margin: 0; font-size: 1.1rem;">ES-DE Backglass Companion (Beta)</h3>
                    </div>
                    <button class="btn-icon" onclick="ToolsPage.closeBackglassPanel()">
                        <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg>
                    </button>
                </div>
                <div class="detail-panel-body" id="backglass-panel-body">
                    <div class="spinner-container"><div class="spinner"></div></div>
                </div>
                <div class="detail-panel-footer" style="padding: 1rem; border-top: 1px solid var(--glass-border); display: flex; justify-content: flex-end; gap: 0.75rem;">
                    <button class="btn btn-secondary" onclick="ToolsPage.closeBackglassPanel()">Cancel</button>
                    <button class="btn btn-primary" id="btn-save-backglass">Save Changes</button>
                </div>
            </div>

            <!-- VPMU Detail Panel -->
            <div class="detail-panel" id="spike-panel" data-plugin-panel="stern-spike-2">
                <div class="detail-panel-header">
                    <div style="display: flex; align-items: center; gap: 0.75rem;">
                         <div style="width: 32px; height: 32px; background: rgba(59, 130, 246, 0.12); border-radius: 8px; display: flex; align-items: center; justify-content: center; color: var(--accent-blue);">
                            <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
                                <polygon points="13 2 3 14 12 14 11 22 21 10 12 10 13 2"></polygon>
                            </svg>
                         </div>
                         <h3 class="card-title" style="margin: 0; font-size: 1.1rem;">VPMU</h3>
                    </div>
                    <button class="btn-icon" onclick="ToolsPage.closeSpikePanel()">
                        <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg>
                    </button>
                </div>
                <div class="detail-panel-body" id="vpmu-card-body">
                    <div style="padding: 0.5rem;">
                        <p style="color: var(--text-secondary); margin-bottom: 1.25rem; line-height: 1.5; font-size: 0.9rem;">
                            Everything VPX needs for VPMU tables (Stern Spike 2, Chicago Gaming, Pedretti Gaming, Spooky Pinball, American Pinball, and Dutch Pinball) plus PinMAME Spike 1 support. Spike 1 and Spike 2 are supported; Spike 3 is not supported yet.
                        </p>
                        <div style="background: rgba(255,255,255,0.03); padding: 1rem; border-radius: 12px; border: 1px solid var(--glass-border); margin-bottom: 1rem;">
                            <div style="display: flex; align-items: center; justify-content: space-between; margin-bottom: 0.5rem;">
                                <div style="font-size: 0.82rem; font-weight: 600; text-transform: uppercase; letter-spacing: 0.05em; color: var(--text-tertiary);">VPMU Plugin</div>
                                <span id="pill-vpmu" class="badge" style="display: none; font-size: 0.72rem; font-weight: 600;"></span>
                            </div>
                            <p style="color: var(--text-secondary); margin-bottom: 0.85rem; line-height: 1.5; font-size: 0.88rem;">
                                Runs Stern Spike 2, Chicago Gaming (CGC), Pedretti Gaming, Spooky Pinball, American Pinball, and Dutch Pinball tables in VPX, and provides the ROM builder CLI.
                            </p>
                            <div id="vpmu-update-status" style="color: var(--text-secondary); font-size: 0.88rem; line-height: 1.5; margin-bottom: 1rem;">
                                Checking…
                            </div>
                            <div id="vpmu-update-progress" style="display: none; margin-bottom: 1rem;">
                                <div style="height: 6px; background: var(--glass-border); border-radius: 3px; overflow: hidden;">
                                    <div id="vpmu-update-progress-bar" style="height: 100%; width: 0%; background: var(--accent-blue); transition: width 0.3s;"></div>
                                </div>
                                <div id="vpmu-update-progress-text" style="font-size: 0.82rem; color: var(--text-tertiary); margin-top: 0.35rem;"></div>
                            </div>
                            <div style="display: flex; gap: 0.75rem; flex-wrap: wrap;">
                                <button class="btn btn-primary" id="btn-vpmu-update" style="display: none;">
                                    <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
                                        <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"></path>
                                        <polyline points="7 10 12 15 17 10"></polyline>
                                        <line x1="12" y1="15" x2="12" y2="3"></line>
                                    </svg>
                                    <span id="btn-vpmu-update-label">Download and install</span>
                                </button>
                                <button class="btn btn-secondary" id="btn-vpmu-recheck">
                                    <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
                                        <polyline points="23 4 23 10 17 10"></polyline>
                                        <path d="M20.49 15a9 9 0 1 1-2.12-9.36L23 10"></path>
                                    </svg>
                                    Check again
                                </button>
                                <button class="btn btn-secondary" id="btn-vpmu-rollback" style="display: none;">
                                    Roll back
                                </button>
                            </div>
                            <div id="vpmu-update-outcome" style="font-size: 0.88rem; margin-top: 0.75rem;"></div>
                            <div id="vpmu-drop-zone" style="margin-top: 1rem; padding: 1.15rem 1rem; border: 2px dashed rgba(59, 130, 246, 0.45); border-radius: 12px; background: rgba(59, 130, 246, 0.03); text-align: center; cursor: pointer; transition: border-color 0.2s, background 0.2s;">
                                <div style="width: 36px; height: 36px; background: rgba(59, 130, 246, 0.12); border-radius: 10px; display: flex; align-items: center; justify-content: center; margin: 0 auto 0.55rem; color: var(--accent-blue);">
                                    <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
                                        <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"></path>
                                        <polyline points="17 8 12 3 7 8"></polyline>
                                        <line x1="12" y1="3" x2="12" y2="15"></line>
                                    </svg>
                                </div>
                                <div style="font-size: 0.9rem; font-weight: 600; color: var(--text-primary);">Drop a VPMU package here, or click to browse</div>
                                <div style="font-size: 0.78rem; color: var(--text-tertiary); margin-top: 0.25rem;">Accepts .tar.gz packages</div>
                                <input type="file" id="vpmu-file-tools" accept=".tar.gz,.tgz" style="display: none;">
                            </div>
                            <div style="font-size: 0.8rem; color: var(--text-tertiary); margin-top: 0.65rem; text-align: center;">
                                Need a specific version? Download from
                                <a href="https://github.com/VPMUnleashed/vpmu/releases" target="_blank" rel="noopener" style="color: var(--accent-blue); text-decoration: none;">official releases</a>.
                            </div>
                        </div>

                        <div style="background: rgba(255,255,255,0.03); padding: 1rem; border-radius: 12px; border: 1px solid var(--glass-border); margin-bottom: 1rem;">
                            <div style="display: flex; align-items: center; justify-content: space-between; margin-bottom: 0.5rem;">
                                <div style="font-size: 0.82rem; font-weight: 600; text-transform: uppercase; letter-spacing: 0.05em; color: var(--text-tertiary);">Game Database</div>
                                <span id="pill-sets-db" class="badge" style="display: none; font-size: 0.72rem; font-weight: 600;"></span>
                            </div>
                            <p style="color: var(--text-secondary); margin-bottom: 0.85rem; line-height: 1.5; font-size: 0.88rem;">
                                Helps VPX Manager recognize VPMU and Spike game code. Syncs daily in the background and whenever VPMU updates.
                            </p>
                            <div id="sets-db-status" style="color: var(--text-secondary); font-size: 0.88rem; line-height: 1.5; margin-bottom: 1rem;">
                                Checking…
                            </div>
                            <button class="btn btn-secondary" id="btn-check-sets-db">
                                <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
                                    <polyline points="23 4 23 10 17 10"></polyline>
                                    <path d="M20.49 15a9 9 0 1 1-2.12-9.36L23 10"></path>
                                </svg>
                                Check again
                            </button>
                            <div id="sets-db-outcome" style="font-size: 0.88rem; margin-top: 0.75rem;"></div>
                        </div>

                        <div style="background: rgba(255,255,255,0.03); padding: 1rem; border-radius: 12px; border: 1px solid var(--glass-border);">
                            <div style="font-size: 0.82rem; font-weight: 600; text-transform: uppercase; letter-spacing: 0.05em; color: var(--text-tertiary); margin-bottom: 0.5rem;">Spike 1 (PinMAME)</div>
                            <p style="color: var(--text-secondary); margin-bottom: 0.85rem; line-height: 1.5; font-size: 0.88rem;">
                                Spike 1 tables use PinMAME built into VPX (no extra plugin needed) and require VPX 10.9 or newer. VPX currently supports Spike 1 and Spike 2 tables. Spike 3 is not supported yet.
                            </p>
                            <div id="spike1-status" style="color: var(--text-secondary); font-size: 0.88rem; line-height: 1.5;">
                                Checking…
                            </div>
                        </div>

                        <div style="font-size: 0.78rem; color: var(--text-tertiary); margin-top: 1.25rem; text-align: center;">
                            Emulation by <a href="https://github.com/VPMUnleashed/vpmu" target="_blank" rel="noopener" style="color: var(--accent-blue); text-decoration: none;">VPMU © VPMUnleashed</a> (GPLv3+)
                        </div>
                    </div>
                </div>
                <div class="detail-panel-footer" id="spike-panel-footer" style="padding: 1rem; border-top: 1px solid var(--glass-border); display: none; justify-content: flex-end;">
                    <button class="btn btn-secondary" id="btn-vpmu-remove" style="background: rgba(239, 68, 68, 0.1); color: #ef4444; border-color: rgba(239, 68, 68, 0.2);">
                        Remove VPMU
                    </button>
                </div>
            </div>

            <!-- Head Tracking Detail Panel -->
            <div class="detail-panel" id="headtracking-panel" data-plugin-panel="headtracking">
                <div class="detail-panel-header">
                    <div style="display: flex; align-items: center; gap: 0.75rem;">
                         <div style="width: 32px; height: 32px; background: rgba(168, 85, 247, 0.12); border-radius: 8px; display: flex; align-items: center; justify-content: center; color: #a855f7;">
                            <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
                                <circle cx="12" cy="12" r="3"></circle>
                                <path d="M2 12s3.5-7 10-7 10 7 10 7-3.5 7-10 7-10-7-10-7z"></path>
                            </svg>
                         </div>
                         <h3 class="card-title" style="margin: 0; font-size: 1.1rem;">Head Tracking</h3>
                    </div>
                    <button class="btn-icon" onclick="ToolsPage.closeHeadTrackingPanel()">
                        <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg>
                    </button>
                </div>
                <div class="detail-panel-body" id="ht-card-body">
                    <div style="padding: 0.5rem;">
                        <p style="color: var(--text-secondary); margin-bottom: 1.25rem; line-height: 1.5; font-size: 0.9rem;">
                            Adds head-tracked 3D camera movement to VPX using a webcam or Kinect. Your existing settings are kept when you update.
                        </p>
                        <div style="background: rgba(255,255,255,0.03); padding: 1rem; border-radius: 12px; border: 1px solid var(--glass-border);">
                            <div style="display: flex; align-items: center; justify-content: space-between; margin-bottom: 0.75rem;">
                                <div style="font-size: 0.82rem; font-weight: 600; text-transform: uppercase; letter-spacing: 0.05em; color: var(--text-tertiary);">Head Tracking Plugin</div>
                                <span id="pill-ht" class="badge" style="display: none; font-size: 0.72rem; font-weight: 600;"></span>
                            </div>
                            <div id="ht-update-status" style="color: var(--text-secondary); font-size: 0.88rem; line-height: 1.5; margin-bottom: 1rem;">
                                Checking…
                            </div>
                            <div id="ht-update-progress" style="display: none; margin-bottom: 1rem;">
                                <div style="height: 6px; background: var(--glass-border); border-radius: 3px; overflow: hidden;">
                                    <div id="ht-update-progress-bar" style="height: 100%; width: 0%; background: var(--accent-blue); transition: width 0.3s;"></div>
                                </div>
                                <div id="ht-update-progress-text" style="font-size: 0.82rem; color: var(--text-tertiary); margin-top: 0.35rem;"></div>
                            </div>
                            <div style="display: flex; gap: 0.75rem; flex-wrap: wrap;">
                                <button class="btn btn-primary" id="btn-ht-update" style="display: none;">
                                    <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
                                        <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"></path>
                                        <polyline points="7 10 12 15 17 10"></polyline>
                                        <line x1="12" y1="15" x2="12" y2="3"></line>
                                    </svg>
                                    <span id="btn-ht-update-label">Download and install</span>
                                </button>
                                <button class="btn btn-secondary" id="btn-ht-recheck">
                                    <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
                                        <polyline points="23 4 23 10 17 10"></polyline>
                                        <path d="M20.49 15a9 9 0 1 1-2.12-9.36L23 10"></path>
                                    </svg>
                                    Check again
                                </button>
                                <button class="btn btn-secondary" id="btn-ht-rollback" style="display: none;">
                                    Roll back
                                </button>
                            </div>
                            <div id="ht-update-outcome" style="font-size: 0.88rem; margin-top: 0.75rem;"></div>
                            <div style="font-size: 0.8rem; color: var(--text-tertiary); margin-top: 1rem; line-height: 1.5;">
                                Need a different version? Download it directly from
                                <a href="https://github.com/Le-Syl21/headtracking/releases" target="_blank" rel="noopener" style="color: var(--accent-blue); text-decoration: none;">official releases</a>.
                            </div>
                        </div>
                        <div style="font-size: 0.78rem; color: var(--text-tertiary); margin-top: 1.25rem; text-align: center;">
                            Head tracking by <a href="https://github.com/Le-Syl21/headtracking" target="_blank" rel="noopener" style="color: var(--accent-blue); text-decoration: none;">headtracking © Le-Syl21</a> (GPLv3+)
                        </div>
                    </div>
                </div>
                <div class="detail-panel-footer" id="ht-panel-footer" style="padding: 1rem; border-top: 1px solid var(--glass-border); display: none; justify-content: flex-end;">
                    <button class="btn btn-secondary" id="btn-ht-remove" style="background: rgba(239, 68, 68, 0.1); color: #ef4444; border-color: rgba(239, 68, 68, 0.2);">
                        Remove Head Tracking
                    </button>
                </div>
            </div>

            <!-- VPX Standalone Detail Panel -->
            <div class="detail-panel" id="vpx-standalone-panel" data-plugin-panel="vpx-standalone">
                <div class="detail-panel-header">
                    <div style="display: flex; align-items: center; gap: 0.75rem;">
                         <div style="width: 32px; height: 32px; background: rgba(59, 130, 246, 0.12); border-radius: 8px; display: flex; align-items: center; justify-content: center; color: var(--accent-blue);">
                            <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
                                <circle cx="12" cy="12" r="10"></circle>
                                <circle cx="12" cy="12" r="3"></circle>
                            </svg>
                         </div>
                         <h3 class="card-title" style="margin: 0; font-size: 1.1rem;">VPX Standalone</h3>
                    </div>
                    <button class="btn-icon" onclick="ToolsPage.closeVpxStandalonePanel()">
                        <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg>
                    </button>
                </div>
                <div class="detail-panel-body" id="vpxsa-card-body">
                    <div style="padding: 0.5rem;">
                        <p style="color: var(--text-secondary); margin-bottom: 1.25rem; line-height: 1.5; font-size: 0.9rem;">
                            Install or update Visual Pinball X for macOS and Linux. Your tables, ROMs, and settings are never touched.
                        </p>
                        <div style="background: rgba(255,255,255,0.03); padding: 1rem; border-radius: 12px; border: 1px solid var(--glass-border); margin-bottom: 1rem;">
                            <div style="display: flex; align-items: center; justify-content: space-between; margin-bottom: 0.5rem;">
                                <div style="font-size: 0.82rem; font-weight: 600; text-transform: uppercase; letter-spacing: 0.05em; color: var(--text-tertiary);">Installed</div>
                                <span id="pill-vpxsa-installed" class="badge" style="display: none; font-size: 0.72rem; font-weight: 600;"></span>
                            </div>
                            <div id="vpxsa-installed-status" style="color: var(--text-secondary); font-size: 0.88rem; line-height: 1.5;">
                                Checking…
                            </div>
                            <div style="display: flex; gap: 0.75rem; flex-wrap: wrap; margin-top: 0.85rem;">
                                <button class="btn btn-secondary" id="btn-vpxsa-recheck">
                                    <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
                                        <polyline points="23 4 23 10 17 10"></polyline>
                                        <path d="M20.49 15a9 9 0 1 1-2.12-9.36L23 10"></path>
                                    </svg>
                                    Check again
                                </button>
                                <button class="btn btn-secondary" id="btn-vpxsa-rollback" style="display: none;">
                                    Roll back
                                </button>
                            </div>
                        </div>

                        <div style="background: rgba(255,255,255,0.03); padding: 1rem; border-radius: 12px; border: 1px solid var(--glass-border); margin-bottom: 1rem;">
                            <div style="display: flex; align-items: center; justify-content: space-between; margin-bottom: 0.75rem;">
                                <div style="font-size: 0.82rem; font-weight: 600; text-transform: uppercase; letter-spacing: 0.05em; color: var(--text-tertiary);">Release</div>
                                <span id="pill-vpxsa-release" class="badge" style="display: none; font-size: 0.72rem; font-weight: 600;"></span>
                            </div>
                            <div id="vpxsa-release-status" style="color: var(--text-secondary); font-size: 0.88rem; line-height: 1.5; margin-bottom: 1rem;">
                                Checking…
                            </div>
                            <div style="display: flex; gap: 0.75rem; flex-wrap: wrap;">
                                <button class="btn btn-primary" id="btn-vpxsa-install-release" style="display: none;">
                                    <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
                                        <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"></path>
                                        <polyline points="7 10 12 15 17 10"></polyline>
                                        <line x1="12" y1="15" x2="12" y2="3"></line>
                                    </svg>
                                    <span id="btn-vpxsa-install-release-label">Download and install</span>
                                </button>
                                <button class="btn btn-secondary" id="btn-vpxsa-install-release-alt" style="display: none;">
                                    <span id="btn-vpxsa-install-release-alt-label"></span>
                                </button>
                            </div>
                        </div>

                        <div style="background: rgba(255,255,255,0.03); padding: 1rem; border-radius: 12px; border: 1px solid var(--glass-border);">
                            <div style="display: flex; align-items: center; justify-content: space-between; margin-bottom: 0.75rem;">
                                <div style="font-size: 0.82rem; font-weight: 600; text-transform: uppercase; letter-spacing: 0.05em; color: var(--text-tertiary);">Nightly Build</div>
                                <span id="pill-vpxsa-nightly" class="badge" style="display: none; font-size: 0.72rem; font-weight: 600;"></span>
                            </div>
                            <div id="vpxsa-nightly-status" style="color: var(--text-secondary); font-size: 0.88rem; line-height: 1.5; margin-bottom: 1rem;">
                                Checking…
                            </div>
                            <div style="display: flex; gap: 0.75rem; flex-wrap: wrap;">
                                <button class="btn btn-primary" id="btn-vpxsa-install-nightly" style="display: none;">
                                    <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
                                        <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"></path>
                                        <polyline points="7 10 12 15 17 10"></polyline>
                                        <line x1="12" y1="15" x2="12" y2="3"></line>
                                    </svg>
                                    <span id="btn-vpxsa-install-nightly-label">Download and install</span>
                                </button>
                            </div>
                            <div id="vpxsa-nightly-notice" style="display: none; margin-top: 0.75rem; font-size: 0.85rem;"></div>
                            <div id="vpxsa-drop-zone" style="margin-top: 1rem; padding: 1.15rem 1rem; border: 2px dashed rgba(59, 130, 246, 0.45); border-radius: 12px; background: rgba(59, 130, 246, 0.03); text-align: center; cursor: pointer; transition: border-color 0.2s, background 0.2s;">
                                <div style="width: 36px; height: 36px; background: rgba(59, 130, 246, 0.12); border-radius: 10px; display: flex; align-items: center; justify-content: center; margin: 0 auto 0.55rem; color: var(--accent-blue);">
                                    <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
                                        <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"></path>
                                        <polyline points="17 8 12 3 7 8"></polyline>
                                        <line x1="12" y1="3" x2="12" y2="15"></line>
                                    </svg>
                                </div>
                                <div style="font-size: 0.9rem; font-weight: 600; color: var(--text-primary);">Drop a VPX build here, or click to browse</div>
                                <div style="font-size: 0.78rem; color: var(--text-tertiary); margin-top: 0.25rem;">Accepts .dmg, .zip, or .tar.gz</div>
                                <input type="file" id="vpxsa-file-tools" accept=".zip,.dmg,.tar.gz,.tgz" style="display: none;">
                            </div>
                            <div style="font-size: 0.8rem; color: var(--text-tertiary); margin-top: 0.65rem; text-align: center;">
                                Download a build from <a id="vpxsa-run-link" href="https://github.com/vpinball/vpinball/actions" target="_blank" rel="noopener" style="color: var(--accent-blue); text-decoration: none;">GitHub Actions</a> and drop it above.
                            </div>
                        </div>

                        <div id="vpxsa-update-progress" style="display: none; margin-top: 1rem;">
                            <div style="height: 6px; background: var(--glass-border); border-radius: 3px; overflow: hidden;">
                                <div id="vpxsa-update-progress-bar" style="height: 100%; width: 0%; background: var(--accent-blue); transition: width 0.3s;"></div>
                            </div>
                            <div id="vpxsa-update-progress-text" style="font-size: 0.82rem; color: var(--text-tertiary); margin-top: 0.35rem;"></div>
                        </div>
                        <div id="vpxsa-update-outcome" style="font-size: 0.88rem; margin-top: 0.75rem;"></div>
                        <div id="vpxsa-last-checked" style="color: var(--text-tertiary); font-size: 0.82rem; margin-top: 0.5rem;"></div>

                        <div style="font-size: 0.78rem; color: var(--text-tertiary); margin-top: 1.25rem; text-align: center;">
                            Visual Pinball X by <a href="https://github.com/vpinball/vpinball" target="_blank" rel="noopener" style="color: var(--accent-blue); text-decoration: none;">the VPX project contributors</a> (GPLv3+)
                        </div>
                    </div>
                </div>
                <div class="detail-panel-footer" id="vpxsa-panel-footer" style="padding: 1rem; border-top: 1px solid var(--glass-border); display: none; justify-content: flex-end;">
                    <button class="btn btn-secondary" id="btn-vpxsa-remove" style="background: rgba(239, 68, 68, 0.1); color: #ef4444; border-color: rgba(239, 68, 68, 0.2);">
                        Remove VPX Standalone
                    </button>
                </div>
            </div>

            <!-- ES-DE App Detail Panel -->
            <div class="detail-panel" id="esde-app-panel" data-plugin-panel="esde-app">
                <div class="detail-panel-header">
                    <div style="display: flex; align-items: center; gap: 0.75rem;">
                         <div style="width: 32px; height: 32px; background: rgba(234, 179, 8, 0.12); border-radius: 8px; display: flex; align-items: center; justify-content: center; color: #eab308;">
                            <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
                                <line x1="6" y1="12" x2="10" y2="12"></line>
                                <line x1="8" y1="10" x2="8" y2="14"></line>
                                <line x1="15" y1="13" x2="15.01" y2="13"></line>
                                <line x1="18" y1="11" x2="18.01" y2="11"></line>
                                <path d="M17.32 5H6.68a4 4 0 0 0-3.978 3.59c-.006.052-.01.101-.017.152C2.604 9.416 2 14.456 2 16a3 3 0 0 0 3 3c1 0 1.5-.5 2-1l1.414-1.414A2 2 0 0 1 9.828 16h4.344a2 2 0 0 1 1.414.586L17 18c.5.5 1 1 2 1a3 3 0 0 0 3-3c0-1.545-.604-6.584-.685-7.258-.007-.05-.011-.1-.017-.151A4 4 0 0 0 17.32 5z"></path>
                            </svg>
                         </div>
                         <h3 class="card-title" style="margin: 0; font-size: 1.1rem;">ES-DE App</h3>
                    </div>
                    <button class="btn-icon" onclick="ToolsPage.closeEsdeAppPanel()">
                        <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg>
                    </button>
                </div>
                <div class="detail-panel-body" id="esde-app-card-body">
                    <div style="padding: 0.5rem;">
                        <p style="color: var(--text-secondary); margin-bottom: 1.25rem; line-height: 1.5; font-size: 0.9rem;">
                            Install or update the ES-DE app from the official releases. Your settings, ROMs, and scraped media are never touched.
                        </p>
                        <div style="background: rgba(255,255,255,0.03); padding: 1rem; border-radius: 12px; border: 1px solid var(--glass-border);">
                            <div style="display: flex; align-items: center; justify-content: space-between; margin-bottom: 0.75rem;">
                                <div style="font-size: 0.82rem; font-weight: 600; text-transform: uppercase; letter-spacing: 0.05em; color: var(--text-tertiary);">ES-DE App</div>
                                <span id="pill-esde-app" class="badge" style="display: none; font-size: 0.72rem; font-weight: 600;"></span>
                            </div>
                            <div id="esde-app-update-status" style="color: var(--text-secondary); font-size: 0.88rem; line-height: 1.5; margin-bottom: 1rem;">
                                Checking…
                            </div>
                            <div id="esde-app-update-progress" style="display: none; margin-bottom: 1rem;">
                                <div style="height: 6px; background: var(--glass-border); border-radius: 3px; overflow: hidden;">
                                    <div id="esde-app-update-progress-bar" style="height: 100%; width: 0%; background: var(--accent-blue); transition: width 0.3s;"></div>
                                </div>
                                <div id="esde-app-update-progress-text" style="font-size: 0.82rem; color: var(--text-tertiary); margin-top: 0.35rem;"></div>
                            </div>
                            <div style="display: flex; gap: 0.75rem; flex-wrap: wrap;">
                                <button class="btn btn-primary" id="btn-esde-app-update" style="display: none;">
                                    <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
                                        <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"></path>
                                        <polyline points="7 10 12 15 17 10"></polyline>
                                        <line x1="12" y1="15" x2="12" y2="3"></line>
                                    </svg>
                                    <span id="btn-esde-app-update-label">Download and install</span>
                                </button>
                                <button class="btn btn-secondary" id="btn-esde-app-recheck">
                                    <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
                                        <polyline points="23 4 23 10 17 10"></polyline>
                                        <path d="M20.49 15a9 9 0 1 1-2.12-9.36L23 10"></path>
                                    </svg>
                                    Check again
                                </button>
                                <button class="btn btn-secondary" id="btn-esde-app-rollback" style="display: none;">
                                    Roll back
                                </button>
                            </div>
                            <div id="esde-app-update-outcome" style="font-size: 0.88rem; margin-top: 0.75rem;"></div>
                            <div style="font-size: 0.8rem; color: var(--text-tertiary); margin-top: 1rem; line-height: 1.5;">
                                Need a different version? Download it directly from
                                <a href="https://es-de.org/" target="_blank" rel="noopener" style="color: var(--accent-blue); text-decoration: none;">es-de.org</a>.
                            </div>
                        </div>
                        <div style="font-size: 0.78rem; color: var(--text-tertiary); margin-top: 1.25rem; text-align: center;">
                            Frontend by <a href="https://es-de.org/" target="_blank" rel="noopener" style="color: var(--accent-blue); text-decoration: none;">ES-DE © the ES-DE project</a> (GPLv3+)
                        </div>
                    </div>
                </div>
                <div class="detail-panel-footer" id="esde-app-panel-footer" style="padding: 1rem; border-top: 1px solid var(--glass-border); display: none; justify-content: flex-end;">
                    <button class="btn btn-secondary" id="btn-esde-app-remove" style="background: rgba(239, 68, 68, 0.1); color: #ef4444; border-color: rgba(239, 68, 68, 0.2);">
                        Remove ES-DE App
                    </button>
                </div>
            </div>

            <!-- PinOne SDL Patch Detail Panel -->
            <div class="detail-panel" id="pinone-panel" data-plugin-panel="pinone-sdl">
                <div class="detail-panel-header">
                    <div style="display: flex; align-items: center; gap: 0.75rem;">
                         <div style="width: 32px; height: 32px; background: rgba(16, 185, 129, 0.12); border-radius: 8px; display: flex; align-items: center; justify-content: center; color: var(--accent-emerald);">
                            <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
                                <rect x="4" y="4" width="16" height="16" rx="2"></rect>
                                <rect x="9" y="9" width="6" height="6"></rect>
                                <line x1="9" y1="1" x2="9" y2="4"></line>
                                <line x1="15" y1="1" x2="15" y2="4"></line>
                                <line x1="9" y1="20" x2="9" y2="23"></line>
                                <line x1="15" y1="20" x2="15" y2="23"></line>
                                <line x1="20" y1="9" x2="23" y2="9"></line>
                                <line x1="20" y1="14" x2="23" y2="14"></line>
                                <line x1="1" y1="9" x2="4" y2="9"></line>
                                <line x1="1" y1="14" x2="4" y2="14"></line>
                            </svg>
                         </div>
                         <h3 class="card-title" style="margin: 0; font-size: 1.1rem;">PinOne SDL Patch</h3>
                    </div>
                    <button class="btn-icon" onclick="ToolsPage.closePinonePanel()">
                        <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg>
                    </button>
                </div>
                <div class="detail-panel-body">
                    <div style="padding: 0.5rem;">
                        <p style="color: var(--text-secondary); margin-bottom: 1.25rem; line-height: 1.5; font-size: 0.9rem;">
                            Patches VPX's bundled macOS SDL library so PinOne Ultra, PinOne, and DragonRise USB controllers work. You can restore the stock library at any time.
                        </p>
                        <div style="background: rgba(255,255,255,0.03); padding: 1rem; border-radius: 12px; border: 1px solid var(--glass-border);">
                            <div style="font-size: 0.82rem; font-weight: 600; text-transform: uppercase; letter-spacing: 0.05em; color: var(--text-tertiary); margin-bottom: 0.75rem;">SDL library status</div>
                            <div id="pinone-sdl-status" style="color: var(--text-secondary); font-size: 0.88rem; line-height: 1.5; margin-bottom: 1rem;">
                                Checking…
                            </div>
                            <div style="display: flex; gap: 0.75rem; flex-wrap: wrap;">
                                <button class="btn btn-primary" id="btn-pinone-apply" style="display: none;">
                                    <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
                                        <path d="M12 20h9"></path>
                                        <path d="M16.5 3.5a2.121 2.121 0 0 1 3 3L7 19l-4 1 1-4L16.5 3.5z"></path>
                                    </svg>
                                    Apply patch
                                </button>
                                <button class="btn btn-secondary" id="btn-pinone-restore" style="display: none;">
                                    Restore stock library
                                </button>
                            </div>
                            <div id="pinone-sdl-outcome" style="font-size: 0.88rem; margin-top: 0.75rem;"></div>
                        </div>
                        <div style="font-size: 0.78rem; color: var(--text-tertiary); margin-top: 1.25rem; text-align: center;">
                            PinOne Ultra and PinOne by <a href="https://www.clevelandsoftwaredesign.com/pinball-parts/p/pinone-ultra" target="_blank" rel="noopener" style="color: var(--accent-blue); text-decoration: none;">Cleveland Software Design</a> · Stopgap for <a href="https://github.com/vpinball/vpinball/issues/4658" target="_blank" rel="noopener" style="color: var(--accent-blue); text-decoration: none;">VPX issue #4658</a>
                        </div>
                    </div>
                </div>
            </div>

            <!-- Available Plugins (populated by loadPlugins) -->
            <div id="plugins-available-section" style="display: none; margin-top: 2.5rem;">
                <div class="page-header">
                    <h2 class="page-title" style="font-size: 1.4rem;">Available Plugins</h2>
                    <p class="page-subtitle">Tools from the VPX Manager plugin list that aren't installed on this machine</p>
                </div>
                <div class="settings-grid" id="plugins-available-grid"></div>
            </div>
        `;
        this.bindEvents();
        // Every card above belongs to a plugin.  loadPlugins() fetches
        // the effective plugin list, prunes the cards of plugins that
        // are removed or not visible on this platform, swaps broken
        // plugins for error cards, fills the Available Plugins
        // section, and only then starts the per-plugin status loaders.
        this.loadPlugins();
    },

    async loadPlugins() {
        const grid = document.getElementById('tools-grid');
        let data = null;
        try {
            const res = await fetch('/api/plugins');
            if (res.ok) data = await res.json();
        } catch (e) {
            // The plugin list couldn't be loaded: fail open and show
            // every bundled card, exactly as the page worked before
            // plugins existed.
            data = null;
        }
        if (grid && !grid.isConnected) return;
        const byId = Object.create(null);
        if (data && Array.isArray(data.plugins)) {
            this._plugins = data.plugins;
            const cardById = new Map();
            const panelById = new Map();
            document.querySelectorAll('[data-plugin-card]').forEach(el => {
                cardById.set(el.getAttribute('data-plugin-card'), el);
            });
            document.querySelectorAll('[data-plugin-panel]').forEach(el => {
                panelById.set(el.getAttribute('data-plugin-panel'), el);
            });
            for (const p of data.plugins) {
                byId[p.id] = p;
                const card = cardById.get(p.id) || null;
                if (p.state === 'error') {
                    const errorCard = this._pluginErrorCard(p);
                    if (card) card.replaceWith(errorCard);
                    else {
                        const targetGrid = document.getElementById('tools-group-addons-grid') || grid;
                        if (targetGrid) targetGrid.appendChild(errorCard);
                    }
                    continue;
                }
                if (!p.platform_visible || !p.installed) {
                    if (card) card.remove();
                    const panel = panelById.get(p.id) || null;
                    if (panel) panel.remove();
                }
            }
            // The PinOne card is built lazily by its status loader;
            // if the plugin is removed (or not for this platform),
            // make sure no built card lingers.
            const pinone = byId['pinone-sdl'];
            if (pinone && pinone.state !== 'error' && (!pinone.installed || !pinone.platform_visible)) {
                const built = document.getElementById('pinone-sdl-card');
                if (built) built.remove();
            }
            this._renderAvailablePlugins(data.plugins);
        }
        this._syncToolGroupVisibility();
        if (grid) grid.style.visibility = '';
        // Status loaders run only for installed, visible plugins
        // (or for all of them when the plugin list failed to load).
        const active = (id) => !data || (!!byId[id] && byId[id].installed && byId[id].platform_visible !== false);
        if (active('stern-spike-2')) {
            this.loadSetsDbStatus();
            this.loadVpmuStatus();
            this.loadSpike1Status();
        }
        if (active('pinone-sdl')) {
            this.loadPinoneSdlStatus();
        }
        if (active('headtracking')) {
            this.loadHeadTrackingStatus();
        }
        if (active('vpx-standalone')) {
            this.loadVpxStandaloneStatus();
        }
        if (active('esde-app')) {
            this.loadEsdeAppStatus();
        }
        // NOTE: ToolsPage.loadPatchStats was called here historically
        // but no such method exists (the VBS page has its own); the
        // guarded call keeps that from throwing and skipping the
        // deep-link handling below.
        if (this.loadPatchStats) this.loadPatchStats();
        // Arriving from a .pac upload prompt? Open the converter straight away.
        if (active('pac2vni') && sessionStorage.getItem('vpx_open_tool') === 'pac2vni') {
            sessionStorage.removeItem('vpx_open_tool');
            this.openPacConverter();
        }
    },

    _appendPluginRemoveButton(card, plugin) {
        const body = card.querySelector('.card-body');
        if (!body || body.querySelector('[data-remove-plugin]')) return;
        const footer = document.createElement('div');
        footer.style.cssText = 'margin-top: 1rem; padding-top: 0.75rem; border-top: 1px solid var(--glass-border); display: flex; justify-content: flex-end;';
        const btn = document.createElement('button');
        btn.className = 'btn btn-secondary';
        btn.style.cssText = 'font-size: 0.82rem; padding: 0.35rem 0.75rem;';
        btn.textContent = 'Remove plugin';
        btn.setAttribute('data-remove-plugin', plugin.id);
        btn.onclick = () => this.removePlugin(plugin.id);
        footer.appendChild(btn);
        body.appendChild(footer);
    },

    _pluginErrorCard(p) {
        const esc = (s) => this._pacEsc(s == null ? '' : String(s));
        const wrap = document.createElement('div');
        wrap.innerHTML = `
                <div class="settings-section">
                    <div class="settings-section-title">${esc(p.name || p.id)}</div>
                    <div class="card">
                        <div class="card-body">
                            <p style="color: var(--text-secondary); margin-bottom: 0; line-height: 1.5; font-size: 0.9rem;">
                                This plugin couldn't be loaded${p.error ? `: ${esc(p.error)}` : '.'} The rest of the Tools page is unaffected.
                            </p>
                        </div>
                    </div>
                </div>
        `;
        return wrap.firstElementChild;
    },

    _renderAvailablePlugins(plugins) {
        const section = document.getElementById('plugins-available-section');
        const grid = document.getElementById('plugins-available-grid');
        if (!section || !grid) return;
        const esc = (s) => this._pacEsc(s == null ? '' : String(s));
        const available = plugins.filter(p => p.state === 'available' && p.platform_visible);
        if (!available.length) {
            section.style.display = 'none';
            grid.innerHTML = '';
            return;
        }
        grid.innerHTML = '';
        for (const p of available) {
            const wrap = document.createElement('div');
            const incompatible = p.compatible === false;
            const notBundled = p.bundled === false;
            wrap.innerHTML = `
                <div class="settings-section">
                    <div class="settings-section-title">${esc(p.name)}</div>
                    <div class="card">
                        <div class="card-body">
                            <p style="color: var(--text-secondary); margin-bottom: 1rem; line-height: 1.5; font-size: 0.9rem;">
                                ${esc(p.description)}
                            </p>
                            <div style="color: var(--text-tertiary); font-size: 0.82rem; margin-bottom: 1rem;">
                                Version ${esc(p.version || '—')}
                            </div>
                            <button class="btn btn-primary" ${incompatible || notBundled ? 'disabled' : ''}>
                                Add
                            </button>
                            ${incompatible ? `<div style="font-size: 0.82rem; color: var(--text-tertiary); margin-top: 0.5rem;">Needs VPX Manager ${esc(p.min_manager_version)} or newer.</div>` : ''}
                            ${notBundled ? `<div style="font-size: 0.82rem; color: var(--text-tertiary); margin-top: 0.5rem;">Not bundled with this version of VPX Manager yet.</div>` : ''}
                        </div>
                    </div>
                </div>
            `;
            const card = wrap.firstElementChild;
            const btn = card.querySelector('button');
            if (btn && !incompatible && !notBundled) {
                btn.onclick = () => this.addPlugin(p.id);
            }
            grid.appendChild(card);
        }
        section.style.display = '';
    },

    async addPlugin(pluginId) {
        try {
            const res = await fetch(`/api/plugins/${encodeURIComponent(pluginId)}/add`, { method: 'POST' });
            const data = await res.json().catch(() => ({}));
            if (!res.ok) throw new Error(data.detail || 'Add failed');
            Toast.success(`${(data.plugin && data.plugin.name) || pluginId} added`);
        } catch (e) {
            Toast.error('Could not add plugin: ' + e.message);
        }
        this.render();
    },

    async removePlugin(pluginId) {
        try {
            const res = await fetch(`/api/plugins/${encodeURIComponent(pluginId)}/remove`, { method: 'POST' });
            const data = await res.json().catch(() => ({}));
            if (!res.ok) throw new Error(data.detail || 'Remove failed');
            Toast.success(`${(data.plugin && data.plugin.name) || pluginId} removed — its data and backups were kept`);
        } catch (e) {
            Toast.error('Could not remove plugin: ' + e.message);
        }
        this.render();
    },

    bindEvents() {
        const btnEsde = document.getElementById('btn-apply-esde');
        if (btnEsde) {
            btnEsde.onclick = async () => {
                btnEsde.disabled = true;
                btnEsde.innerHTML = '<div class="spinner" style="width: 14px; height: 14px;"></div> Applying...';
                try {
                    const res = await fetch('/api/tools/esde-integration', { method: 'POST' });
                    const data = await res.json();
                    if (data.success) {
                        Toast.success(data.message);
                    } else {
                        Toast.error(data.message || 'Failed to apply integration.');
                    }
                } catch (e) {
                    Toast.error('Error applying integration: ' + e.message);
                }
                btnEsde.disabled = false;
                btnEsde.innerHTML = '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M22 11.08V12a10 10 0 1 1-5.93-9.14"></path><polyline points="22 4 12 14.01 9 11.01"></polyline></svg> Apply Integration';
            };
        }

        const btnSaveBackglass = document.getElementById('btn-save-backglass');
        if (btnSaveBackglass) {
            btnSaveBackglass.onclick = () => this.saveBackglassSettings();
        }

        const btnCheckSetsDb = document.getElementById('btn-check-sets-db');
        if (btnCheckSetsDb) {
            btnCheckSetsDb.onclick = () => this.checkSetsDbNow();
        }

        const btnVpmuUpdate = document.getElementById('btn-vpmu-update');
        if (btnVpmuUpdate) {
            btnVpmuUpdate.onclick = () => this.installVpmuUpdate();
        }
        const btnVpmuRollback = document.getElementById('btn-vpmu-rollback');
        if (btnVpmuRollback) {
            btnVpmuRollback.onclick = () => this.rollbackVpmuUpdate();
        }
        const btnVpmuRemove = document.getElementById('btn-vpmu-remove');
        if (btnVpmuRemove) {
            btnVpmuRemove.onclick = () => this.removeVpmu();
        }
        const btnVpmuRecheck = document.getElementById('btn-vpmu-recheck');
        if (btnVpmuRecheck) {
            btnVpmuRecheck.onclick = () => this.loadVpmuStatus();
        }
        this._bindVpmuToolsDrop();
        const btnHtUpdate = document.getElementById('btn-ht-update');
        if (btnHtUpdate) {
            btnHtUpdate.onclick = () => this.installHeadTrackingUpdate();
        }
        const btnHtRollback = document.getElementById('btn-ht-rollback');
        if (btnHtRollback) {
            btnHtRollback.onclick = () => this.rollbackHeadTrackingUpdate();
        }
        const btnHtRemove = document.getElementById('btn-ht-remove');
        if (btnHtRemove) {
            btnHtRemove.onclick = () => this.removeHeadTracking();
        }
        const btnHtRecheck = document.getElementById('btn-ht-recheck');
        if (btnHtRecheck) {
            btnHtRecheck.onclick = () => this.loadHeadTrackingStatus();
        }
        const btnVpxsaRelease = document.getElementById('btn-vpxsa-install-release');
        if (btnVpxsaRelease) {
            btnVpxsaRelease.onclick = () => this.installVpxStandalone('release', this._vpxsaReleaseChannel || null);
        }
        const btnVpxsaReleaseAlt = document.getElementById('btn-vpxsa-install-release-alt');
        if (btnVpxsaReleaseAlt) {
            btnVpxsaReleaseAlt.onclick = () => this.installVpxStandalone('release', this._vpxsaReleaseAltChannel || null);
        }
        const btnVpxsaNightly = document.getElementById('btn-vpxsa-install-nightly');
        if (btnVpxsaNightly) {
            btnVpxsaNightly.onclick = () => this.installVpxStandalone('nightly', null);
        }
        const btnVpxsaRollback = document.getElementById('btn-vpxsa-rollback');
        if (btnVpxsaRollback) {
            btnVpxsaRollback.onclick = () => this.rollbackVpxStandalone();
        }
        const btnVpxsaRemove = document.getElementById('btn-vpxsa-remove');
        if (btnVpxsaRemove) {
            btnVpxsaRemove.onclick = () => this.removeVpxStandalone();
        }
        const btnVpxsaRecheck = document.getElementById('btn-vpxsa-recheck');
        if (btnVpxsaRecheck) {
            btnVpxsaRecheck.onclick = () => this.loadVpxStandaloneStatus();
        }
        this._bindVpxsaDrop();
        const btnEsdeAppUpdate = document.getElementById('btn-esde-app-update');
        if (btnEsdeAppUpdate) {
            btnEsdeAppUpdate.onclick = () => this.installEsdeAppUpdate();
        }
        const btnEsdeAppRollback = document.getElementById('btn-esde-app-rollback');
        if (btnEsdeAppRollback) {
            btnEsdeAppRollback.onclick = () => this.rollbackEsdeAppUpdate();
        }
        const btnEsdeAppRemove = document.getElementById('btn-esde-app-remove');
        if (btnEsdeAppRemove) {
            btnEsdeAppRemove.onclick = () => this.removeEsdeApp();
        }
        const btnEsdeAppRecheck = document.getElementById('btn-esde-app-recheck');
        if (btnEsdeAppRecheck) {
            btnEsdeAppRecheck.onclick = () => this.loadEsdeAppStatus();
        }
        const btnPinoneApply = document.getElementById('btn-pinone-apply');
        if (btnPinoneApply) {
            btnPinoneApply.onclick = () => this.applyPinoneSdlPatch();
        }
        const btnPinoneRestore = document.getElementById('btn-pinone-restore');
        if (btnPinoneRestore) {
            btnPinoneRestore.onclick = () => this.restorePinoneSdlBackup();
        }
        if (!this._escBound) {
            this._escBound = true;
            document.addEventListener('keydown', (e) => {
                if (e.key === 'Escape') this._closeAllPanels();
            });
        }
    },

    _setToolCardBadge(id, text, tone) {
        const el = document.getElementById(id);
        if (!el) return;
        if (!text) {
            el.style.display = 'none';
            el.textContent = '';
            return;
        }
        const styles = {
            emerald: 'background: rgba(16, 185, 129, 0.15); color: var(--accent-emerald);',
            blue: 'background: rgba(59, 130, 246, 0.15); color: var(--accent-blue);',
            amber: 'background: rgba(245, 158, 11, 0.15); color: #f59e0b;',
            muted: 'background: var(--glass-border); color: var(--text-tertiary);',
        };
        el.style.cssText = `margin-left: auto; font-size: 0.72rem; font-weight: 600; padding: 0.2rem 0.55rem; border-radius: 999px; ${styles[tone] || styles.muted}`;
        el.textContent = text;
    },

    _closeAllPanels() {
        document.querySelectorAll('.detail-panel.open').forEach(p => p.classList.remove('open'));
    },

    openSpikePanel() {
        this._closeAllPanels();
        const panel = document.getElementById('spike-panel');
        if (panel) panel.classList.add('open');
        this.loadVpmuStatus();
        this.loadSpike1Status();
        this.loadSetsDbStatus();
    },

    closeSpikePanel() {
        const panel = document.getElementById('spike-panel');
        if (panel) panel.classList.remove('open');
    },

    openHeadTrackingPanel() {
        this._closeAllPanels();
        const panel = document.getElementById('headtracking-panel');
        if (panel) panel.classList.add('open');
        this.loadHeadTrackingStatus();
    },

    closeHeadTrackingPanel() {
        const panel = document.getElementById('headtracking-panel');
        if (panel) panel.classList.remove('open');
    },

    openVpxStandalonePanel() {
        this._closeAllPanels();
        const panel = document.getElementById('vpx-standalone-panel');
        if (panel) panel.classList.add('open');
        this.loadVpxStandaloneStatus();
    },

    closeVpxStandalonePanel() {
        const panel = document.getElementById('vpx-standalone-panel');
        if (panel) panel.classList.remove('open');
    },

    openEsdeAppPanel() {
        this._closeAllPanels();
        const panel = document.getElementById('esde-app-panel');
        if (panel) panel.classList.add('open');
        this.loadEsdeAppStatus();
    },

    closeEsdeAppPanel() {
        const panel = document.getElementById('esde-app-panel');
        if (panel) panel.classList.remove('open');
    },

    openPinonePanel() {
        this._closeAllPanels();
        const panel = document.getElementById('pinone-panel');
        if (panel) panel.classList.add('open');
        const outcome = document.getElementById('pinone-sdl-outcome');
        if (outcome) outcome.textContent = '';
        this.loadPinoneSdlStatus();
    },

    closePinonePanel() {
        const panel = document.getElementById('pinone-panel');
        if (panel) panel.classList.remove('open');
    },

    _bindVpmuToolsDrop() {
        const zone = document.getElementById('vpmu-drop-zone');
        const input = document.getElementById('vpmu-file-tools');
        if (!zone || !input) return;
        const install = async (file) => {
            if (!file) return;
            try {
                const formData = new FormData();
                formData.append('file', file);
                const res = await fetch('/api/tools/vpmu/install', { method: 'POST', body: formData });
                const data = await res.json().catch(() => ({}));
                if (!res.ok || data.success === false) throw new Error(data.error || data.detail || 'Install failed');
                Toast.success('VPMU package installed');
                this.loadVpmuStatus();
                this.checkSetsDbNow();
            } catch (e) {
                Toast.error('VPMU install failed: ' + e.message);
            }
        };
        zone.addEventListener('click', () => input.click());
        input.addEventListener('change', async (e) => {
            await install(e.target.files && e.target.files[0]);
            input.value = '';
        });
        zone.addEventListener('dragover', (e) => {
            e.preventDefault();
            e.stopPropagation();
            zone.style.borderColor = 'var(--accent-blue)';
            zone.style.background = 'rgba(59, 130, 246, 0.1)';
        });
        zone.addEventListener('dragleave', (e) => {
            e.preventDefault();
            e.stopPropagation();
            zone.style.borderColor = 'rgba(59, 130, 246, 0.45)';
            zone.style.background = 'rgba(59, 130, 246, 0.03)';
        });
        zone.addEventListener('drop', async (e) => {
            e.preventDefault();
            e.stopPropagation();
            zone.style.borderColor = 'rgba(59, 130, 246, 0.45)';
            zone.style.background = 'rgba(59, 130, 246, 0.03)';
            await install(e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files[0]);
        });
    },

    _renderVpmuStatus(info) {
        const el = document.getElementById('vpmu-update-status');
        const btn = document.getElementById('btn-vpmu-update');
        const btnLabel = document.getElementById('btn-vpmu-update-label');
        const rollbackBtn = document.getElementById('btn-vpmu-rollback');
        if (!el) return;
        const esc = (s) => this._pacEsc(s == null ? '' : String(s));
        const lastChecked = info.last_check_iso
            ? `Last checked ${new Date(info.last_check_iso).toLocaleString()}`
            : '';
        let main = '';
        let showBtn = false;
        let label = 'Download and install';
        if (info.state === 'update_available') {
            main = `Version <strong style="color: var(--text-primary);">${esc(info.latest_version)}</strong> is available. You currently have <strong style="color: var(--text-primary);">${esc(info.installed_version)}</strong>.`;
            showBtn = true;
        } else if (info.state === 'not_installed') {
            main = info.latest_version
                ? `VPMU is not installed yet. Latest version: <strong style="color: var(--text-primary);">${esc(info.latest_version)}</strong>.`
                : 'VPMU is not installed yet.';
            label = `Download and install VPMU ${info.latest_version || ''}`.trim();
            showBtn = !!info.latest_version;
        } else if (info.state === 'unknown_version') {
            main = `VPMU is installed, but its version couldn't be read. Latest version: <strong style="color: var(--text-primary);">${esc(info.latest_version)}</strong>.`;
            showBtn = true;
        } else if (info.state === 'up_to_date') {
            main = `VPMU <strong style="color: var(--text-primary);">${esc(info.installed_version)}</strong> is up to date.`;
        } else if (info.state === 'disabled') {
            main = info.installed_version
                ? `VPMU <strong style="color: var(--text-primary);">${esc(info.installed_version)}</strong> is installed. Automatic update checks are turned off.`
                : 'Automatic update checks are turned off.';
        } else {
            main = info.installed_version
                ? `VPMU <strong style="color: var(--text-primary);">${esc(info.installed_version)}</strong> is installed. Couldn't check for updates right now.`
                : "Couldn't check for VPMU updates right now.";
            showBtn = !!info.latest_version && info.state !== 'error';
        }
        if (showBtn && info.asset_supported === false) {
            main += " Automatic install isn't available for this system. Download a package from the official releases link below and drop it here.";
            showBtn = false;
        }
        el.innerHTML = `
            <div>${main}</div>
            ${lastChecked ? `<div style="color: var(--text-tertiary); font-size: 0.82rem; margin-top: 0.25rem;">${lastChecked}</div>` : ''}
        `;
        if (btn) btn.style.display = showBtn ? '' : 'none';
        if (btnLabel) btnLabel.textContent = label;
        if (rollbackBtn) {
            if (info.backup) {
                rollbackBtn.style.display = '';
                rollbackBtn.textContent = `Roll back to ${info.backup.version || 'previous version'}`;
            } else {
                rollbackBtn.style.display = 'none';
            }
        }
        const removeBtn = document.getElementById('btn-vpmu-remove');
        const removeFooter = document.getElementById('spike-panel-footer');
        if (removeBtn) {
            removeBtn.style.display = info.remnants ? '' : 'none';
            removeBtn.disabled = !!this._vpmuPoll;
        }
        if (removeFooter) {
            removeFooter.style.display = info.remnants ? 'flex' : 'none';
        }
        let pillText = '';
        let pillTone = '';
        if (info.state === 'update_available') {
            pillText = `Update ${info.latest_version || ''}`.trim();
            pillTone = 'blue';
        } else if (info.state === 'up_to_date' && info.installed_version) {
            pillText = `v${info.installed_version}`;
            pillTone = 'emerald';
        } else if (info.installed_version) {
            pillText = `v${info.installed_version}`;
            pillTone = 'muted';
        } else if (info.state === 'not_installed') {
            pillText = 'Not installed';
            pillTone = 'muted';
        }
        this._setToolCardBadge('badge-card-spike', pillText, pillTone);
        this._setToolCardBadge('pill-vpmu', pillText, pillTone);
        // An update may already be running (e.g. the page was reloaded).
        if (info.task && info.task.status === 'running') {
            this._pollVpmuProgress();
        }
    },

    async loadVpmuStatus() {
        const el = document.getElementById('vpmu-update-status');
        try {
            const res = await fetch('/api/tools/vpmu/update/status');
            const data = await res.json();
            this._renderVpmuStatus(data);
        } catch (e) {
            if (el) el.textContent = 'Could not load VPMU status.';
        }
    },

    _renderSpike1Status(readiness) {
        const el = document.getElementById('spike1-status');
        if (!el) return;
        if (!readiness) {
            el.textContent = 'Visual Pinball X was not found, so Spike 1 readiness could not be checked.';
            return;
        }
        if (readiness.ready) {
            el.textContent = `Ready. VPX ${readiness.vpx_version || ''} with spike1.vbs found.`.replace('  ', ' ');
            return;
        }
        el.textContent = readiness.message || 'Spike 1 is not ready yet.';
    },

    async loadSpike1Status() {
        const el = document.getElementById('spike1-status');
        try {
            const res = await fetch('/api/tools/spike/spike1-readiness');
            const data = await res.json();
            this._renderSpike1Status(data.readiness);
        } catch (e) {
            if (el) el.textContent = 'Could not load Spike 1 status.';
        }
    },

    _pollVpmuProgress() {
        if (this._vpmuPoll) return;
        const wrap = document.getElementById('vpmu-update-progress');
        const bar = document.getElementById('vpmu-update-progress-bar');
        const text = document.getElementById('vpmu-update-progress-text');
        const outcome = document.getElementById('vpmu-update-outcome');
        const btn = document.getElementById('btn-vpmu-update');
        const removeBtn = document.getElementById('btn-vpmu-remove');
        if (wrap) wrap.style.display = '';
        if (btn) btn.disabled = true;
        if (removeBtn) removeBtn.disabled = true;
        let timerId = null;
        const clearIfCurrent = () => {
            if (this._vpmuPoll === timerId) this._vpmuPoll = null;
        };
        const tick = async () => {
            if (wrap && !wrap.isConnected) {
                clearIfCurrent();
                return;
            }
            try {
                const res = await fetch('/api/tools/vpmu/update/progress');
                if (wrap && !wrap.isConnected) {
                    clearIfCurrent();
                    return;
                }
                if (!res.ok) {
                    clearIfCurrent();
                    if (wrap) wrap.style.display = 'none';
                    if (btn) btn.disabled = false;
                    if (removeBtn) removeBtn.disabled = false;
                    return;
                }
                const data = await res.json();
                if (wrap && !wrap.isConnected) {
                    clearIfCurrent();
                    return;
                }
                const task = data.task || {};
                if (bar) bar.style.width = `${task.percentage || 0}%`;
                if (text) text.textContent = task.message || '';
                if (task.status === 'running' || task.status === 'idle') {
                    timerId = setTimeout(tick, 800);
                    this._vpmuPoll = timerId;
                    return;
                }
                clearIfCurrent();
                if (wrap) wrap.style.display = 'none';
                if (btn) btn.disabled = false;
                if (removeBtn) removeBtn.disabled = false;
                if (outcome) {
                    if (task.status === 'completed') {
                        outcome.style.color = 'var(--accent-emerald)';
                        outcome.textContent = task.message || 'VPMU updated.';
                        Toast.success(task.message || 'VPMU updated');
                        this.checkSetsDbNow();
                    } else if (task.status === 'deferred') {
                        outcome.style.color = 'var(--text-secondary)';
                        outcome.textContent = task.message || 'Close Visual Pinball X, then try again.';
                    } else {
                        outcome.style.color = '#ef4444';
                        outcome.textContent = task.error || task.message || 'VPMU update failed.';
                    }
                }
                this.loadVpmuStatus();
            } catch (e) {
                clearIfCurrent();
                if (wrap) wrap.style.display = 'none';
                if (btn) btn.disabled = false;
                if (removeBtn) removeBtn.disabled = false;
            }
        };
        tick();
    },

    async installVpmuUpdate() {
        const outcome = document.getElementById('vpmu-update-outcome');
        if (outcome) outcome.textContent = '';
        try {
            const res = await fetch('/api/tools/vpmu/update/install', { method: 'POST' });
            const data = await res.json();
            if (!res.ok) throw new Error(data.detail || 'Could not start the update');
            this._pollVpmuProgress();
        } catch (e) {
            if (outcome) {
                outcome.style.color = '#ef4444';
                outcome.textContent = 'Could not start the update: ' + e.message;
            }
        }
    },

    async rollbackVpmuUpdate() {
        const outcome = document.getElementById('vpmu-update-outcome');
        const btn = document.getElementById('btn-vpmu-rollback');
        if (btn) btn.disabled = true;
        try {
            const res = await fetch('/api/tools/vpmu/update/rollback', { method: 'POST' });
            const data = await res.json();
            if (!res.ok || data.success === false) throw new Error(data.error || data.detail || 'Rollback failed');
            if (outcome) {
                outcome.style.color = 'var(--accent-emerald)';
                outcome.textContent = `Rolled back to VPMU ${data.version || ''}.`.trim();
            }
            Toast.success('VPMU rolled back');
        } catch (e) {
            if (outcome) {
                outcome.style.color = '#ef4444';
                outcome.textContent = e.message;
            }
        } finally {
            if (btn) btn.disabled = false;
            this.loadVpmuStatus();
        }
    },

    removeVpmu() {
        Modal.confirm(
            'Remove VPMU',
            'This deletes the VPMU plugin, the spike2.vbs and cgc.vbs scripts, the copy VPX Manager keeps for repairs, and any roll-back backups, and turns VPMU off in VPinballX.ini. Your other VPMU settings stay in the ini, and your tables and built game sets are not touched. To use VPMU again you would install it again.',
            async () => {
                const outcome = document.getElementById('vpmu-update-outcome');
                const btn = document.getElementById('btn-vpmu-remove');
                const updateBtn = document.getElementById('btn-vpmu-update');
                const rollbackBtn = document.getElementById('btn-vpmu-rollback');
                if (btn) btn.disabled = true;
                if (updateBtn) updateBtn.disabled = true;
                if (rollbackBtn) rollbackBtn.disabled = true;
                try {
                    const res = await fetch('/api/tools/vpmu/remove', { method: 'POST' });
                    const data = await res.json().catch(() => ({}));
                    if (!res.ok || !data.success) throw new Error(data.error || data.detail || 'Remove failed');
                    if (outcome) {
                        outcome.style.color = 'var(--accent-emerald)';
                        if (data.removed && data.removed.length) {
                            outcome.textContent = 'VPMU removed. Your VPMU settings were kept in VPinballX.ini.';
                            Toast.success('VPMU removed');
                        } else if (data.ini_disabled) {
                            outcome.textContent = 'The VPMU files were already gone; VPMU is now turned off in VPinballX.ini too.';
                            Toast.info('VPMU turned off in VPinballX.ini');
                        } else {
                            outcome.textContent = 'VPMU was not installed.';
                            Toast.info('VPMU was not installed');
                        }
                    }
                } catch (e) {
                    if (outcome) {
                        outcome.style.color = '#ef4444';
                        outcome.textContent = e.message;
                    }
                } finally {
                    if (btn) btn.disabled = false;
                    if (updateBtn) updateBtn.disabled = false;
                    if (rollbackBtn) rollbackBtn.disabled = false;
                    this.loadVpmuStatus();
                }
            }
        );
    },

    _renderPinoneSdlStatus(info) {
        const el = document.getElementById('pinone-sdl-status');
        const applyBtn = document.getElementById('btn-pinone-apply');
        const restoreBtn = document.getElementById('btn-pinone-restore');
        if (!el) return;
        const esc = (s) => this._pacEsc(s == null ? '' : String(s));
        const found = (info.devices && info.devices.found) || [];
        let main = esc(info.message || '');
        if (found.length) {
            main += ` Detected: <strong style="color: var(--text-primary);">${found.map(esc).join(', ')}</strong>.`;
        }
        el.innerHTML = `<div>${main}</div>`;
        // The Apply button only ever appears when every gate passes
        // (supported stock library, supported controller connected,
        // VPX closed) — the backend re-checks all of them on POST.
        if (applyBtn) applyBtn.style.display = info.can_apply ? '' : 'none';
        if (restoreBtn) {
            const showRestore = info.backup_available && info.library_state !== 'stock_supported' && !info.vpx_running;
            restoreBtn.style.display = showRestore ? '' : 'none';
        }
        if (info.library_state === 'patched') {
            this._setToolCardBadge('badge-card-pinone', 'Patched', 'emerald');
        } else if (info.can_apply) {
            this._setToolCardBadge('badge-card-pinone', 'Patch available', 'amber');
        } else {
            this._setToolCardBadge('badge-card-pinone', '', '');
        }
    },

    async loadPinoneSdlStatus() {
        try {
            const res = await fetch('/api/tools/pinone-sdl/status', { cache: 'no-store' });
            if (!res.ok) return;
            const data = await res.json();
            // macOS only: on any other platform the card is never built.
            if (data.state === 'not_applicable' || data.platform_supported === false) {
                const card = document.getElementById('pinone-sdl-card');
                if (card) card.remove();
                this._syncToolGroupVisibility();
                return;
            }
            this._ensurePinoneCard();
            this._renderPinoneSdlStatus(data);
        } catch (e) {
            const el = document.getElementById('pinone-sdl-status');
            if (el) el.textContent = 'Could not load the SDL patch status.';
        }
    },

    _pinoneCardHtml() {
        return `
                <!-- PinOne SDL Patch Card -->
                <div class="settings-section">
                    <div class="settings-section-title" style="display: flex; align-items: center;">
                        <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
                            <rect x="4" y="4" width="16" height="16" rx="2"></rect>
                            <rect x="9" y="9" width="6" height="6"></rect>
                            <line x1="9" y1="1" x2="9" y2="4"></line>
                            <line x1="15" y1="1" x2="15" y2="4"></line>
                            <line x1="9" y1="20" x2="9" y2="23"></line>
                            <line x1="15" y1="20" x2="15" y2="23"></line>
                            <line x1="20" y1="9" x2="23" y2="9"></line>
                            <line x1="20" y1="14" x2="23" y2="14"></line>
                            <line x1="1" y1="9" x2="4" y2="9"></line>
                            <line x1="1" y1="14" x2="4" y2="14"></line>
                        </svg>
                        PinOne SDL Patch
                        <span id="badge-card-pinone" class="badge" style="display: none; margin-left: auto; font-size: 0.72rem; font-weight: 600;"></span>
                    </div>
                    <div class="card">
                        <div class="card-body">
                            <p style="color: var(--text-secondary); margin-bottom: 1rem; line-height: 1.5; font-size: 0.9rem;">
                                Patches VPX's bundled macOS SDL library so PinOne Ultra, PinOne, and DragonRise USB controllers work.
                            </p>
                            <button class="btn btn-primary" onclick="ToolsPage.openPinonePanel()">
                                <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
                                    <path d="M12 20h9M16.5 3.5a2.121 2.121 0 0 1 3 3L7 19l-4 1 1-4L16.5 3.5z"></path>
                                </svg>
                                Configure PinOne Patch
                            </button>
                        </div>
                    </div>
                </div>
        `;
    },

    _syncToolGroupVisibility() {
        document.querySelectorAll('[data-tool-group]').forEach(group => {
            const inner = group.querySelector('.tools-group-grid');
            const hasCards = inner && inner.querySelectorAll('.settings-section, [data-plugin-card]').length > 0;
            group.style.display = hasCards ? '' : 'none';
        });
    },

    _ensurePinoneCard() {
        if (document.getElementById('pinone-sdl-card')) return;
        const grid = document.getElementById('tools-group-addons-grid') || document.getElementById('tools-grid');
        if (!grid) return;
        const wrap = document.createElement('div');
        wrap.innerHTML = this._pinoneCardHtml();
        const card = wrap.firstElementChild;
        card.id = 'pinone-sdl-card';
        card.setAttribute('data-plugin-card', 'pinone-sdl');
        grid.appendChild(card);
        this._syncToolGroupVisibility();
    },

    async applyPinoneSdlPatch() {
        const outcome = document.getElementById('pinone-sdl-outcome');
        const btn = document.getElementById('btn-pinone-apply');
        if (btn) btn.disabled = true;
        if (outcome) outcome.textContent = '';
        try {
            const res = await fetch('/api/tools/pinone-sdl/apply', { method: 'POST' });
            const data = await res.json();
            if (!res.ok || data.success === false) throw new Error(data.error || data.detail || 'Patch failed');
            if (outcome) {
                outcome.style.color = 'var(--accent-emerald)';
                outcome.textContent = data.message || 'SDL library patched.';
            }
            Toast.success('SDL patch applied');
        } catch (e) {
            if (outcome) {
                outcome.style.color = '#ef4444';
                outcome.textContent = e.message;
            }
        } finally {
            if (btn) btn.disabled = false;
            this.loadPinoneSdlStatus();
        }
    },

    async restorePinoneSdlBackup() {
        const outcome = document.getElementById('pinone-sdl-outcome');
        const btn = document.getElementById('btn-pinone-restore');
        if (btn) btn.disabled = true;
        if (outcome) outcome.textContent = '';
        try {
            const res = await fetch('/api/tools/pinone-sdl/restore', { method: 'POST' });
            const data = await res.json();
            if (!res.ok || data.success === false) throw new Error(data.error || data.detail || 'Restore failed');
            if (outcome) {
                outcome.style.color = 'var(--accent-emerald)';
                outcome.textContent = data.message || 'Stock SDL library restored.';
            }
            Toast.success('Stock SDL library restored');
        } catch (e) {
            if (outcome) {
                outcome.style.color = '#ef4444';
                outcome.textContent = e.message;
            }
        } finally {
            if (btn) btn.disabled = false;
            this.loadPinoneSdlStatus();
        }
    },

    _renderHeadTrackingStatus(info) {
        const el = document.getElementById('ht-update-status');
        const btn = document.getElementById('btn-ht-update');
        const btnLabel = document.getElementById('btn-ht-update-label');
        const rollbackBtn = document.getElementById('btn-ht-rollback');
        if (!el) return;
        const esc = (s) => this._pacEsc(s == null ? '' : String(s));
        const lastChecked = info.last_check_iso
            ? `Last checked ${new Date(info.last_check_iso).toLocaleString()}`
            : '';
        let main = '';
        let showBtn = false;
        let label = 'Download and install';
        if (info.state === 'update_available') {
            main = `Version <strong style="color: var(--text-primary);">${esc(info.latest_version)}</strong> is available. You currently have <strong style="color: var(--text-primary);">${esc(info.installed_version)}</strong>.`;
            showBtn = true;
        } else if (info.state === 'not_installed') {
            main = info.latest_version
                ? `Head Tracking is not installed yet. Latest version: <strong style="color: var(--text-primary);">${esc(info.latest_version)}</strong>.`
                : 'Head Tracking is not installed yet.';
            label = `Download and install Head Tracking ${info.latest_version || ''}`.trim();
            showBtn = !!info.latest_version && info.asset_supported !== false;
        } else if (info.state === 'unknown_version') {
            main = `Head Tracking is installed, but its version couldn't be read. Latest version: <strong style="color: var(--text-primary);">${esc(info.latest_version)}</strong>.`;
            showBtn = true;
        } else if (info.state === 'up_to_date') {
            main = `Head Tracking <strong style="color: var(--text-primary);">${esc(info.installed_version)}</strong> is up to date.`;
        } else if (info.state === 'disabled') {
            main = info.installed_version
                ? `Head Tracking <strong style="color: var(--text-primary);">${esc(info.installed_version)}</strong> is installed. Automatic update checks are turned off.`
                : 'Automatic update checks are turned off.';
        } else {
            main = info.installed_version
                ? `Head Tracking <strong style="color: var(--text-primary);">${esc(info.installed_version)}</strong> is installed. Couldn't check for updates right now.`
                : "Couldn't check for Head Tracking updates right now.";
            showBtn = !!info.latest_version && info.state !== 'error';
        }
        if (showBtn && info.asset_supported === false) {
            showBtn = false;
        }
        if (info.asset_supported === false && info.unsupported_reason) {
            main += ` ${esc(info.unsupported_reason)}`;
        }
        const shadowNote = info.app_copy_present
            ? `<div style="color: var(--text-secondary); margin-top: 0.35rem;">Another copy of this plugin is inside VPX's own plugins folder and loads first. Remove that copy if updates here don't take effect.</div>`
            : '';
        el.innerHTML = `
            <div>${main}</div>
            ${shadowNote}
            ${lastChecked ? `<div style="color: var(--text-tertiary); font-size: 0.82rem; margin-top: 0.25rem;">${lastChecked}</div>` : ''}
        `;
        if (btn) btn.style.display = showBtn ? '' : 'none';
        if (btnLabel) btnLabel.textContent = label;
        if (rollbackBtn) {
            if (info.backup) {
                rollbackBtn.style.display = '';
                rollbackBtn.textContent = `Roll back to ${info.backup.version || 'previous version'}`;
            } else {
                rollbackBtn.style.display = 'none';
            }
        }
        const removeBtn = document.getElementById('btn-ht-remove');
        const removeFooter = document.getElementById('ht-panel-footer');
        if (removeBtn) {
            removeBtn.style.display = info.remnants ? '' : 'none';
            removeBtn.disabled = !!this._htPoll;
        }
        if (removeFooter) {
            removeFooter.style.display = info.remnants ? 'flex' : 'none';
        }
        let pillText = '';
        let pillTone = '';
        if (info.state === 'update_available') {
            pillText = `Update ${info.latest_version || ''}`.trim();
            pillTone = 'blue';
        } else if (info.state === 'up_to_date' && info.installed_version) {
            pillText = `v${info.installed_version}`;
            pillTone = 'emerald';
        } else if (info.installed_version) {
            pillText = `v${info.installed_version}`;
            pillTone = 'muted';
        } else if (info.state === 'not_installed') {
            pillText = 'Not installed';
            pillTone = 'muted';
        }
        this._setToolCardBadge('badge-card-ht', pillText, pillTone);
        this._setToolCardBadge('pill-ht', pillText, pillTone);
        // An update may already be running (e.g. the page was reloaded).
        if (info.task && info.task.status === 'running') {
            this._pollHeadTrackingProgress();
        }
    },

    async loadHeadTrackingStatus() {
        const el = document.getElementById('ht-update-status');
        try {
            const res = await fetch('/api/tools/headtracking/update/status');
            const data = await res.json();
            this._renderHeadTrackingStatus(data);
        } catch (e) {
            if (el) el.textContent = 'Could not load Head Tracking status.';
        }
    },

    _pollHeadTrackingProgress() {
        if (this._htPoll) return;
        const wrap = document.getElementById('ht-update-progress');
        const bar = document.getElementById('ht-update-progress-bar');
        const text = document.getElementById('ht-update-progress-text');
        const outcome = document.getElementById('ht-update-outcome');
        const btn = document.getElementById('btn-ht-update');
        const removeBtn = document.getElementById('btn-ht-remove');
        if (wrap) wrap.style.display = '';
        if (btn) btn.disabled = true;
        if (removeBtn) removeBtn.disabled = true;
        let timerId = null;
        const clearIfCurrent = () => {
            if (this._htPoll === timerId) this._htPoll = null;
        };
        const tick = async () => {
            if (wrap && !wrap.isConnected) {
                clearIfCurrent();
                return;
            }
            try {
                const res = await fetch('/api/tools/headtracking/update/progress');
                if (wrap && !wrap.isConnected) {
                    clearIfCurrent();
                    return;
                }
                if (!res.ok) {
                    clearIfCurrent();
                    if (wrap) wrap.style.display = 'none';
                    if (btn) btn.disabled = false;
                    if (removeBtn) removeBtn.disabled = false;
                    return;
                }
                const data = await res.json();
                if (wrap && !wrap.isConnected) {
                    clearIfCurrent();
                    return;
                }
                const task = data.task || {};
                if (bar) bar.style.width = `${task.percentage || 0}%`;
                if (text) text.textContent = task.message || '';
                if (task.status === 'running' || task.status === 'idle') {
                    timerId = setTimeout(tick, 800);
                    this._htPoll = timerId;
                    return;
                }
                clearIfCurrent();
                if (wrap) wrap.style.display = 'none';
                if (btn) btn.disabled = false;
                if (removeBtn) removeBtn.disabled = false;
                if (outcome) {
                    if (task.status === 'completed') {
                        outcome.style.color = 'var(--accent-emerald)';
                        outcome.textContent = task.message || 'Head Tracking updated.';
                        Toast.success(task.message || 'Head Tracking updated');
                    } else if (task.status === 'deferred') {
                        outcome.style.color = 'var(--text-secondary)';
                        outcome.textContent = task.message || 'Close Visual Pinball X, then try again.';
                    } else {
                        outcome.style.color = '#ef4444';
                        outcome.textContent = task.error || task.message || 'Head Tracking update failed.';
                    }
                }
                this.loadHeadTrackingStatus();
            } catch (e) {
                clearIfCurrent();
                if (wrap) wrap.style.display = 'none';
                if (btn) btn.disabled = false;
                if (removeBtn) removeBtn.disabled = false;
            }
        };
        tick();
    },

    async installHeadTrackingUpdate() {
        const outcome = document.getElementById('ht-update-outcome');
        if (outcome) outcome.textContent = '';
        try {
            const res = await fetch('/api/tools/headtracking/update/install', { method: 'POST' });
            const data = await res.json();
            if (!res.ok) throw new Error(data.detail || 'Could not start the update');
            this._pollHeadTrackingProgress();
        } catch (e) {
            if (outcome) {
                outcome.style.color = '#ef4444';
                outcome.textContent = 'Could not start the update: ' + e.message;
            }
        }
    },

    async rollbackHeadTrackingUpdate() {
        const outcome = document.getElementById('ht-update-outcome');
        const btn = document.getElementById('btn-ht-rollback');
        if (btn) btn.disabled = true;
        try {
            const res = await fetch('/api/tools/headtracking/update/rollback', { method: 'POST' });
            const data = await res.json();
            if (!res.ok || data.success === false) throw new Error(data.error || data.detail || 'Rollback failed');
            if (outcome) {
                outcome.style.color = 'var(--accent-emerald)';
                outcome.textContent = `Rolled back to Head Tracking ${data.version || ''}.`.trim();
            }
            Toast.success('Head Tracking rolled back');
        } catch (e) {
            if (outcome) {
                outcome.style.color = '#ef4444';
                outcome.textContent = e.message;
            }
        } finally {
            if (btn) btn.disabled = false;
            this.loadHeadTrackingStatus();
        }
    },

    removeHeadTracking() {
        Modal.confirm(
            'Remove Head Tracking',
            'This deletes the Head Tracking plugin, the copy VPX Manager keeps for repairs, and any roll-back backups, and turns Head Tracking off in VPinballX.ini. Your other Head Tracking settings, including your tuning, stay in the ini. A copy of the plugin inside VPX itself, if you have one, is not touched. To use Head Tracking again you would install it again.',
            async () => {
                const outcome = document.getElementById('ht-update-outcome');
                const btn = document.getElementById('btn-ht-remove');
                const updateBtn = document.getElementById('btn-ht-update');
                const rollbackBtn = document.getElementById('btn-ht-rollback');
                if (btn) btn.disabled = true;
                if (updateBtn) updateBtn.disabled = true;
                if (rollbackBtn) rollbackBtn.disabled = true;
                try {
                    const res = await fetch('/api/tools/headtracking/remove', { method: 'POST' });
                    const data = await res.json().catch(() => ({}));
                    if (!res.ok || !data.success) throw new Error(data.error || data.detail || 'Remove failed');
                    if (outcome) {
                        outcome.style.color = 'var(--accent-emerald)';
                        if (data.removed && data.removed.length) {
                            outcome.textContent = 'Head Tracking removed. Your Head Tracking settings were kept in VPinballX.ini.';
                            Toast.success('Head Tracking removed');
                        } else if (data.ini_disabled) {
                            outcome.textContent = 'The Head Tracking files were already gone; Head Tracking is now turned off in VPinballX.ini too.';
                            Toast.info('Head Tracking turned off in VPinballX.ini');
                        } else {
                            outcome.textContent = 'Head Tracking was not installed.';
                            Toast.info('Head Tracking was not installed');
                        }
                    }
                } catch (e) {
                    if (outcome) {
                        outcome.style.color = '#ef4444';
                        outcome.textContent = e.message;
                    }
                } finally {
                    if (btn) btn.disabled = false;
                    if (updateBtn) updateBtn.disabled = false;
                    if (rollbackBtn) rollbackBtn.disabled = false;
                    this.loadHeadTrackingStatus();
                }
            }
        );
    },

    _bindVpxsaDrop() {
        const zone = document.getElementById('vpxsa-drop-zone');
        const input = document.getElementById('vpxsa-file-tools');
        if (!zone || !input) return;
        const install = async (file) => {
            if (!file) return;
            const outcome = document.getElementById('vpxsa-update-outcome');
            try {
                const formData = new FormData();
                formData.append('file', file);
                const nightly = this._vpxsaNightly;
                if (nightly && nightly.run_id) {
                    formData.append('run_id', String(nightly.run_id));
                    formData.append('head_sha', nightly.head_sha || '');
                    formData.append('run_date', nightly.created_at || '');
                }
                if (outcome) {
                    outcome.style.color = 'var(--text-secondary)';
                    outcome.textContent = 'Installing the dropped package…';
                }
                const res = await fetch('/api/tools/vpx-standalone/install-file', { method: 'POST', body: formData });
                const data = await res.json().catch(() => ({}));
                if (!res.ok || data.success === false) throw new Error(data.error || data.detail || 'Install failed');
                if (outcome) {
                    outcome.style.color = 'var(--accent-emerald)';
                    outcome.textContent = `Installed VPX Standalone ${data.version || ''}.`.trim();
                }
                Toast.success('VPX Standalone installed');
                this.loadVpxStandaloneStatus();
                this.loadPinoneSdlStatus();
            } catch (e) {
                if (outcome) {
                    outcome.style.color = '#ef4444';
                    outcome.textContent = 'Install failed: ' + e.message;
                }
                Toast.error('VPX Standalone install failed: ' + e.message);
            }
        };
        zone.addEventListener('click', () => input.click());
        input.addEventListener('change', async (e) => {
            await install(e.target.files && e.target.files[0]);
            input.value = '';
        });
        zone.addEventListener('dragover', (e) => {
            e.preventDefault();
            e.stopPropagation();
            zone.style.borderColor = 'var(--accent-blue)';
            zone.style.background = 'rgba(59, 130, 246, 0.1)';
        });
        zone.addEventListener('dragleave', (e) => {
            e.preventDefault();
            e.stopPropagation();
            zone.style.borderColor = 'rgba(59, 130, 246, 0.45)';
            zone.style.background = 'rgba(59, 130, 246, 0.03)';
        });
        zone.addEventListener('drop', async (e) => {
            e.preventDefault();
            e.stopPropagation();
            zone.style.borderColor = 'rgba(59, 130, 246, 0.45)';
            zone.style.background = 'rgba(59, 130, 246, 0.03)';
            await install(e.dataTransfer.files && e.dataTransfer.files[0]);
        });
    },

    async loadVpxStandaloneStatus() {
        const el = document.getElementById('vpxsa-installed-status');
        try {
            const res = await fetch('/api/tools/vpx-standalone/status');
            const data = await res.json();
            this._renderVpxStandaloneStatus(data);
        } catch (e) {
            if (el) el.textContent = 'Could not load VPX Standalone status.';
        }
    },

    _renderVpxStandaloneStatus(info) {
        const esc = (s) => this._pacEsc(s == null ? '' : String(s));
        this._vpxsaNightly = info.nightly || null;

        // ── Installed box ──
        const installedEl = document.getElementById('vpxsa-installed-status');
        if (installedEl) {
            if (!info.install_exists) {
                installedEl.innerHTML = `<div>VPX Standalone is not installed yet${info.install_path ? ` at <strong style="color: var(--text-primary);">${esc(info.install_path)}</strong>` : ''}.</div>`;
            } else {
                const trackLabel = info.track === 'release' ? 'Release track'
                    : info.track === 'nightly' ? 'Nightly track' : 'Unknown track';
                let line = `VPX Standalone <strong style="color: var(--text-primary);">${esc(info.installed_display || info.installed_version || 'unknown version')}</strong> (${trackLabel}).`;
                if (info.installed_source === 'actions' && info.installed_head_sha) {
                    line += ` Commit ${esc(String(info.installed_head_sha).slice(0, 7))}${info.installed_run_date ? `, ${esc(new Date(info.installed_run_date).toLocaleDateString())}` : ''}.`;
                }
                if (!info.managed) {
                    line += ` <span style="color: var(--text-tertiary);">Installed outside VPX Manager. You can still update or remove it here.</span>`;
                }
                installedEl.innerHTML = `
                    <div>${line}</div>
                    ${info.install_path ? `<div style="color: var(--text-tertiary); font-size: 0.82rem; margin-top: 0.25rem;">${esc(info.install_path)}</div>` : ''}
                    ${info.separate_install ? `<div style="color: var(--text-secondary); margin-top: 0.35rem;">Your Settings point ES-DE to a different copy (${esc(info.separate_install)}).</div>` : ''}
                `;
            }
        }
        const rel = info.release || null;
        const nightly = info.nightly || null;
        if (!info.install_exists) {
            this._setToolCardBadge('pill-vpxsa-installed', 'Not installed', 'muted');
        } else {
            const isCurrent = (rel && rel.relation === 'up_to_date') || (nightly && nightly.relation === 'up_to_date');
            const hasUpdate = (rel && rel.relation === 'update_available') || (nightly && nightly.relation === 'update_available');
            const verText = info.installed_display || (info.installed_version ? `v${info.installed_version}` : 'Installed');
            this._setToolCardBadge('pill-vpxsa-installed', verText, isCurrent ? 'emerald' : (hasUpdate ? 'blue' : 'muted'));
        }
        const rollbackBtn = document.getElementById('btn-vpxsa-rollback');
        if (rollbackBtn) {
            if (info.backup) {
                rollbackBtn.style.display = '';
                rollbackBtn.textContent = `Roll back to ${info.backup.version || 'previous version'}`;
            } else {
                rollbackBtn.style.display = 'none';
            }
        }

        // ── Release row ──
        const relEl = document.getElementById('vpxsa-release-status');
        const relBtn = document.getElementById('btn-vpxsa-install-release');
        const relBtnLabel = document.getElementById('btn-vpxsa-install-release-label');
        const relAltBtn = document.getElementById('btn-vpxsa-install-release-alt');
        const relAltLabel = document.getElementById('btn-vpxsa-install-release-alt-label');
        let relPill = ['', ''];
        if (relEl) {
            let main = '';
            let showBtn = false;
            let label = 'Download and install';
            if (info.state === 'disabled') {
                main = 'Automatic update checks are turned off.';
            } else if (!rel) {
                main = info.check_error
                    ? "Couldn't check for releases right now."
                    : 'No VPX 10.9 or newer release was found.';
            } else if (rel.relation === 'update_available') {
                main = `Version <strong style="color: var(--text-primary);">${esc(rel.display)}</strong> (${esc(rel.channel === 'beta' ? 'Beta' : 'Stable')}) is available. You currently have <strong style="color: var(--text-primary);">${esc(info.installed_display)}</strong>.`;
                label = `Update to ${rel.display}`;
                showBtn = true;
                relPill = [`Update ${rel.display || ''}`.trim(), 'blue'];
            } else if (rel.relation === 'up_to_date') {
                main = `You're on the latest release: <strong style="color: var(--text-primary);">${esc(rel.display)}</strong> (${esc(rel.channel === 'beta' ? 'Beta' : 'Stable')}).`;
                relPill = [rel.display || '', 'emerald'];
            } else if (rel.relation === 'not_installed') {
                main = `Latest release: <strong style="color: var(--text-primary);">${esc(rel.display)}</strong> (${esc(rel.channel === 'beta' ? 'Beta' : 'Stable')}).`;
                label = `Download and install ${rel.display}`;
                showBtn = true;
                relPill = [rel.display || '', 'muted'];
            } else {
                main = `Latest release: <strong style="color: var(--text-primary);">${esc(rel.display)}</strong> (${esc(rel.channel === 'beta' ? 'Beta' : 'Stable')}). Installing this switches from nightly builds to releases.`;
                label = `Switch to ${rel.display}`;
                showBtn = true;
                relPill = [rel.display || '', 'muted'];
            }
            if (showBtn && rel && rel.asset_supported === false) showBtn = false;
            if (rel && rel.asset_supported === false && info.unsupported_reason) {
                main += ` ${esc(info.unsupported_reason)}`;
            }
            relEl.innerHTML = `<div>${main}</div>`;
            if (relBtn) relBtn.style.display = showBtn ? '' : 'none';
            if (relBtnLabel) relBtnLabel.textContent = label;
            this._vpxsaReleaseChannel = (rel && rel.channel) || null;
            // The other channel (stable vs beta) as a secondary choice.
            const other = rel ? (rel.channel === 'beta' ? info.stable : info.beta) : null;
            if (relAltBtn && relAltLabel) {
                if (other && other.asset_supported !== false) {
                    relAltBtn.style.display = '';
                    relAltLabel.textContent = `Install ${other.display} (${other.channel === 'beta' ? 'Beta' : 'Stable'})`;
                    this._vpxsaReleaseAltChannel = other.channel;
                } else {
                    relAltBtn.style.display = 'none';
                    this._vpxsaReleaseAltChannel = null;
                }
            }
        }
        this._setToolCardBadge('badge-card-vpxsa-release', relPill[0], relPill[1]);
        this._setToolCardBadge('pill-vpxsa-release', relPill[0], relPill[1]);

        // ── Nightly row ──
        const nightEl = document.getElementById('vpxsa-nightly-status');
        const nightBtn = document.getElementById('btn-vpxsa-install-nightly');
        const nightBtnLabel = document.getElementById('btn-vpxsa-install-nightly-label');
        let nightPill = ['', ''];
        if (nightEl) {
            let main = '';
            let showBtn = false;
            let label = 'Download and install nightly';
            if (info.state === 'disabled') {
                main = 'Automatic update checks are turned off.';
            } else if (!nightly) {
                main = info.check_error
                    ? "Couldn't check for nightly builds right now."
                    : 'No recent nightly build was found.';
            } else {
                const when = nightly.created_at ? new Date(nightly.created_at).toLocaleDateString() : '';
                const runLine = `Nightly build ${esc(nightly.display || '')} · ${esc(when)} · commit ${esc(nightly.short_sha || '')}`;
                if (nightly.relation === 'update_available') {
                    main = `${runLine} is available. You currently have the build from ${esc(info.installed_run_date ? new Date(info.installed_run_date).toLocaleDateString() : 'earlier')}.`;
                    label = 'Update nightly';
                    showBtn = true;
                    nightPill = [`Update · ${nightly.short_sha || ''}`.trim(), 'blue'];
                } else if (nightly.relation === 'up_to_date') {
                    main = `You're on the latest nightly build: ${runLine}.`;
                    nightPill = [nightly.short_sha || '', 'emerald'];
                } else if (nightly.relation === 'not_installed') {
                    main = `${runLine}.`;
                    label = 'Download and install nightly';
                    showBtn = true;
                    nightPill = [nightly.short_sha || '', 'muted'];
                } else {
                    main = `${runLine}. Installing this switches from releases to nightly builds.`;
                    label = 'Switch to nightly';
                    showBtn = true;
                    nightPill = [nightly.short_sha || '', 'muted'];
                }
            }
            nightEl.innerHTML = `<div>${main}</div>`;
            if (nightBtn) nightBtn.style.display = showBtn ? '' : 'none';
            if (nightBtnLabel) nightBtnLabel.textContent = label;
            const runLink = document.getElementById('vpxsa-run-link');
            if (runLink && nightly && nightly.run_url) runLink.href = nightly.run_url;
        }
        this._setToolCardBadge('badge-card-vpxsa-nightly', nightPill[0], nightPill[1]);
        this._setToolCardBadge('pill-vpxsa-nightly', nightPill[0], nightPill[1]);

        const checkedEl = document.getElementById('vpxsa-last-checked');
        if (checkedEl) {
            checkedEl.textContent = info.last_check_iso
                ? `Last checked ${new Date(info.last_check_iso).toLocaleString()}`
                : '';
        }
        const removeBtn = document.getElementById('btn-vpxsa-remove');
        const removeFooter = document.getElementById('vpxsa-panel-footer');
        const showRemove = !!info.remnants;
        if (removeBtn) {
            removeBtn.style.display = showRemove ? '' : 'none';
            removeBtn.disabled = !!this._vpxsaPoll;
        }
        if (removeFooter) {
            removeFooter.style.display = showRemove ? 'flex' : 'none';
        }
        if (info.task && info.task.status === 'running') {
            this._pollVpxStandaloneProgress();
        }
    },

    _pollVpxStandaloneProgress() {
        if (this._vpxsaPoll) return;
        const wrap = document.getElementById('vpxsa-update-progress');
        const bar = document.getElementById('vpxsa-update-progress-bar');
        const text = document.getElementById('vpxsa-update-progress-text');
        const outcome = document.getElementById('vpxsa-update-outcome');
        const buttons = ['btn-vpxsa-install-release', 'btn-vpxsa-install-release-alt', 'btn-vpxsa-install-nightly', 'btn-vpxsa-rollback', 'btn-vpxsa-remove']
            .map(id => document.getElementById(id)).filter(Boolean);
        if (wrap) wrap.style.display = '';
        buttons.forEach(b => { b.disabled = true; });
        let timerId = null;
        const clearIfCurrent = () => {
            if (this._vpxsaPoll === timerId) this._vpxsaPoll = null;
        };
        const finish = () => {
            clearIfCurrent();
            if (wrap) wrap.style.display = 'none';
            buttons.forEach(b => { b.disabled = false; });
        };
        const tick = async () => {
            if (wrap && !wrap.isConnected) {
                clearIfCurrent();
                return;
            }
            try {
                const res = await fetch('/api/tools/vpx-standalone/update/progress');
                if (wrap && !wrap.isConnected) {
                    clearIfCurrent();
                    return;
                }
                if (!res.ok) {
                    finish();
                    return;
                }
                const data = await res.json();
                if (wrap && !wrap.isConnected) {
                    clearIfCurrent();
                    return;
                }
                const task = data.task || {};
                if (bar) bar.style.width = `${task.percentage || 0}%`;
                if (text) text.textContent = task.message || '';
                if (task.status === 'running' || task.status === 'idle') {
                    timerId = setTimeout(tick, 800);
                    this._vpxsaPoll = timerId;
                    return;
                }
                finish();
                if (outcome) {
                    if (task.status === 'completed') {
                        outcome.style.color = 'var(--accent-emerald)';
                        outcome.textContent = task.message || 'VPX Standalone installed.';
                        Toast.success(task.message || 'VPX Standalone installed');
                    } else if (task.status === 'deferred') {
                        outcome.style.color = 'var(--text-secondary)';
                        outcome.textContent = task.message || 'Close Visual Pinball X, then try again.';
                    } else {
                        const result = task.result || {};
                        const nightlyNotice = document.getElementById('vpxsa-nightly-notice');
                        if (result.status === 'actions_download_failed' && result.run_url && nightlyNotice) {
                            outcome.textContent = '';
                            nightlyNotice.style.display = '';
                            nightlyNotice.innerHTML = `
                                <div style="background: rgba(245, 158, 11, 0.08); border: 1px solid rgba(245, 158, 11, 0.25); border-radius: 10px; padding: 0.75rem 0.9rem; line-height: 1.5; color: var(--text-secondary);">
                                    <div style="color: var(--text-primary); font-weight: 600; margin-bottom: 0.25rem;">Manual download needed for nightly builds</div>
                                    <div>GitHub requires a free GitHub account to download nightly builds. <a href="${this._pacEsc(result.run_url)}" target="_blank" rel="noopener" style="color: var(--accent-blue); text-decoration: none;">Open the GitHub build page</a>, download the file for your computer, and drop it into the box below.</div>
                                </div>
                            `;
                        } else {
                            outcome.style.color = '#ef4444';
                            outcome.textContent = task.error || task.message || 'VPX Standalone install failed.';
                        }
                    }
                }
                this.loadVpxStandaloneStatus();
                this.loadPinoneSdlStatus();
            } catch (e) {
                finish();
            }
        };
        tick();
    },

    async installVpxStandalone(track, channel) {
        const outcome = document.getElementById('vpxsa-update-outcome');
        if (outcome) outcome.textContent = '';
        const nightlyNotice = document.getElementById('vpxsa-nightly-notice');
        if (nightlyNotice) { nightlyNotice.style.display = 'none'; nightlyNotice.innerHTML = ''; }
        try {
            const res = await fetch('/api/tools/vpx-standalone/update/install', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ track: track || 'release', channel: channel || undefined }),
            });
            const data = await res.json();
            if (!res.ok) throw new Error(data.detail || 'Could not start the install');
            this._pollVpxStandaloneProgress();
        } catch (e) {
            if (outcome) {
                outcome.style.color = '#ef4444';
                outcome.textContent = 'Could not start the install: ' + e.message;
            }
        }
    },

    async rollbackVpxStandalone() {
        const outcome = document.getElementById('vpxsa-update-outcome');
        const btn = document.getElementById('btn-vpxsa-rollback');
        if (btn) btn.disabled = true;
        try {
            const res = await fetch('/api/tools/vpx-standalone/update/rollback', { method: 'POST' });
            const data = await res.json();
            if (!res.ok || data.success === false) throw new Error(data.error || data.detail || 'Rollback failed');
            if (outcome) {
                outcome.style.color = 'var(--accent-emerald)';
                outcome.textContent = `Rolled back to VPX Standalone ${data.version || ''}.`.trim();
            }
            Toast.success('VPX Standalone rolled back');
        } catch (e) {
            if (outcome) {
                outcome.style.color = '#ef4444';
                outcome.textContent = e.message;
            }
        } finally {
            if (btn) btn.disabled = false;
            this.loadVpxStandaloneStatus();
            this.loadPinoneSdlStatus();
        }
    },

    removeVpxStandalone() {
        Modal.confirm(
            'Remove VPX Standalone',
            'This deletes the VPX Standalone build VPX Manager installed, its roll-back backups, and its setup records. Your tables, ROMs, and VPX settings (including VPinballX.ini) are not touched. To play again you would install VPX again.',
            async () => {
                const outcome = document.getElementById('vpxsa-update-outcome');
                const btn = document.getElementById('btn-vpxsa-remove');
                if (btn) btn.disabled = true;
                try {
                    const res = await fetch('/api/tools/vpx-standalone/remove', { method: 'POST' });
                    const data = await res.json().catch(() => ({}));
                    if (!res.ok || !data.success) throw new Error(data.error || data.detail || 'Remove failed');
                    if (outcome) {
                        outcome.style.color = 'var(--accent-emerald)';
                        outcome.textContent = data.removed && data.removed.length
                            ? 'VPX Standalone removed. Your tables and VPX settings were kept.'
                            : 'VPX Standalone was not installed.';
                    }
                    Toast.success('VPX Standalone removed');
                } catch (e) {
                    if (outcome) {
                        outcome.style.color = '#ef4444';
                        outcome.textContent = e.message;
                    }
                } finally {
                    if (btn) btn.disabled = false;
                    this.loadVpxStandaloneStatus();
                    this.loadPinoneSdlStatus();
                }
            }
        );
    },

    _renderEsdeAppStatus(info) {
        const el = document.getElementById('esde-app-update-status');
        const btn = document.getElementById('btn-esde-app-update');
        const btnLabel = document.getElementById('btn-esde-app-update-label');
        const rollbackBtn = document.getElementById('btn-esde-app-rollback');
        if (!el) return;
        const esc = (s) => this._pacEsc(s == null ? '' : String(s));
        const lastChecked = info.last_check_iso
            ? `Last checked ${new Date(info.last_check_iso).toLocaleString()}`
            : '';
        let main = '';
        let showBtn = false;
        let label = 'Download and install';
        if (info.state === 'update_available') {
            main = `Version <strong style="color: var(--text-primary);">${esc(info.latest_version)}</strong> is available. You currently have <strong style="color: var(--text-primary);">${esc(info.installed_version)}</strong>.`;
            showBtn = true;
        } else if (info.state === 'not_installed') {
            main = info.latest_version
                ? `ES-DE is not installed yet. Latest version: <strong style="color: var(--text-primary);">${esc(info.latest_version)}</strong>.`
                : 'ES-DE is not installed yet.';
            label = `Download and install ES-DE ${info.latest_version || ''}`.trim();
            showBtn = !!info.latest_version && info.asset_supported !== false;
        } else if (info.state === 'unknown_version') {
            main = `ES-DE is installed, but its version couldn't be read. Latest version: <strong style="color: var(--text-primary);">${esc(info.latest_version)}</strong>.`;
            showBtn = true;
        } else if (info.state === 'up_to_date') {
            main = `ES-DE <strong style="color: var(--text-primary);">${esc(info.installed_version)}</strong> is up to date.`;
        } else if (info.state === 'disabled') {
            main = info.installed_version
                ? `ES-DE <strong style="color: var(--text-primary);">${esc(info.installed_version)}</strong> is installed. Automatic update checks are turned off.`
                : 'Automatic update checks are turned off.';
        } else {
            main = info.installed_version
                ? `ES-DE <strong style="color: var(--text-primary);">${esc(info.installed_version)}</strong> is installed. Couldn't check for updates right now.`
                : "Couldn't check for ES-DE updates right now.";
            showBtn = !!info.latest_version && info.state !== 'error';
        }
        if (showBtn && info.asset_supported === false) {
            showBtn = false;
        }
        if (info.asset_supported === false && info.unsupported_reason) {
            main += ` ${esc(info.unsupported_reason)}`;
        }
        const whereNote = info.install_path
            ? `<div style="color: var(--text-tertiary); font-size: 0.82rem; margin-top: 0.25rem;">Installed at ${esc(info.install_path)}</div>`
            : '';
        el.innerHTML = `
            <div>${main}</div>
            ${whereNote}
            ${lastChecked ? `<div style="color: var(--text-tertiary); font-size: 0.82rem; margin-top: 0.25rem;">${lastChecked}</div>` : ''}
        `;
        if (btn) btn.style.display = showBtn ? '' : 'none';
        if (btnLabel) btnLabel.textContent = label;
        if (rollbackBtn) {
            if (info.backup) {
                rollbackBtn.style.display = '';
                rollbackBtn.textContent = `Roll back to ${info.backup.version || 'previous version'}`;
            } else {
                rollbackBtn.style.display = 'none';
            }
        }
        const removeBtn = document.getElementById('btn-esde-app-remove');
        const removeFooter = document.getElementById('esde-app-panel-footer');
        if (removeBtn) {
            removeBtn.style.display = info.remnants ? '' : 'none';
            removeBtn.disabled = !!this._esdeAppPoll;
        }
        if (removeFooter) {
            removeFooter.style.display = info.remnants ? 'flex' : 'none';
        }
        let pillText = '';
        let pillTone = '';
        if (info.state === 'update_available') {
            pillText = `Update ${info.latest_version || ''}`.trim();
            pillTone = 'blue';
        } else if (info.state === 'up_to_date' && info.installed_version) {
            pillText = `v${info.installed_version}`;
            pillTone = 'emerald';
        } else if (info.installed_version) {
            pillText = `v${info.installed_version}`;
            pillTone = 'muted';
        } else if (info.state === 'not_installed') {
            pillText = 'Not installed';
            pillTone = 'muted';
        }
        this._setToolCardBadge('badge-card-esde-app', pillText, pillTone);
        this._setToolCardBadge('pill-esde-app', pillText, pillTone);
        // An update may already be running (e.g. the page was reloaded).
        if (info.task && info.task.status === 'running') {
            this._pollEsdeAppProgress();
        }
    },

    async loadEsdeAppStatus() {
        const el = document.getElementById('esde-app-update-status');
        try {
            const res = await fetch('/api/tools/esde-app/update/status');
            const data = await res.json();
            this._renderEsdeAppStatus(data);
        } catch (e) {
            if (el) el.textContent = 'Could not load ES-DE App status.';
        }
    },

    _pollEsdeAppProgress() {
        if (this._esdeAppPoll) return;
        const wrap = document.getElementById('esde-app-update-progress');
        const bar = document.getElementById('esde-app-update-progress-bar');
        const text = document.getElementById('esde-app-update-progress-text');
        const outcome = document.getElementById('esde-app-update-outcome');
        const btn = document.getElementById('btn-esde-app-update');
        const removeBtn = document.getElementById('btn-esde-app-remove');
        if (wrap) wrap.style.display = '';
        if (btn) btn.disabled = true;
        if (removeBtn) removeBtn.disabled = true;
        let timerId = null;
        const clearIfCurrent = () => {
            if (this._esdeAppPoll === timerId) this._esdeAppPoll = null;
        };
        const tick = async () => {
            if (wrap && !wrap.isConnected) {
                clearIfCurrent();
                return;
            }
            try {
                const res = await fetch('/api/tools/esde-app/update/progress');
                if (wrap && !wrap.isConnected) {
                    clearIfCurrent();
                    return;
                }
                if (!res.ok) {
                    clearIfCurrent();
                    if (wrap) wrap.style.display = 'none';
                    if (btn) btn.disabled = false;
                    if (removeBtn) removeBtn.disabled = false;
                    return;
                }
                const data = await res.json();
                if (wrap && !wrap.isConnected) {
                    clearIfCurrent();
                    return;
                }
                const task = data.task || {};
                if (bar) bar.style.width = `${task.percentage || 0}%`;
                if (text) text.textContent = task.message || '';
                if (task.status === 'running' || task.status === 'idle') {
                    timerId = setTimeout(tick, 800);
                    this._esdeAppPoll = timerId;
                    return;
                }
                clearIfCurrent();
                if (wrap) wrap.style.display = 'none';
                if (btn) btn.disabled = false;
                if (removeBtn) removeBtn.disabled = false;
                if (outcome) {
                    if (task.status === 'completed') {
                        outcome.style.color = 'var(--accent-emerald)';
                        outcome.textContent = task.message || 'ES-DE updated.';
                        Toast.success(task.message || 'ES-DE updated');
                    } else if (task.status === 'deferred') {
                        outcome.style.color = 'var(--text-secondary)';
                        outcome.textContent = task.message || 'Close ES-DE, then try again.';
                    } else {
                        outcome.style.color = '#ef4444';
                        outcome.textContent = task.error || task.message || 'ES-DE update failed.';
                    }
                }
                this.loadEsdeAppStatus();
            } catch (e) {
                clearIfCurrent();
                if (wrap) wrap.style.display = 'none';
                if (btn) btn.disabled = false;
                if (removeBtn) removeBtn.disabled = false;
            }
        };
        tick();
    },

    async installEsdeAppUpdate() {
        const outcome = document.getElementById('esde-app-update-outcome');
        if (outcome) outcome.textContent = '';
        try {
            const res = await fetch('/api/tools/esde-app/update/install', { method: 'POST' });
            const data = await res.json();
            if (!res.ok) throw new Error(data.detail || 'Could not start the update');
            this._pollEsdeAppProgress();
        } catch (e) {
            if (outcome) {
                outcome.style.color = '#ef4444';
                outcome.textContent = 'Could not start the update: ' + e.message;
            }
        }
    },

    async rollbackEsdeAppUpdate() {
        const outcome = document.getElementById('esde-app-update-outcome');
        const btn = document.getElementById('btn-esde-app-rollback');
        if (btn) btn.disabled = true;
        try {
            const res = await fetch('/api/tools/esde-app/update/rollback', { method: 'POST' });
            const data = await res.json();
            if (!res.ok || data.success === false) throw new Error(data.error || data.detail || 'Rollback failed');
            if (outcome) {
                outcome.style.color = 'var(--accent-emerald)';
                outcome.textContent = `Rolled back to ES-DE ${data.version || ''}.`.trim();
            }
            Toast.success('ES-DE rolled back');
        } catch (e) {
            if (outcome) {
                outcome.style.color = '#ef4444';
                outcome.textContent = e.message;
            }
        } finally {
            if (btn) btn.disabled = false;
            this.loadEsdeAppStatus();
        }
    },

    removeEsdeApp() {
        Modal.confirm(
            'Remove ES-DE App',
            'This removes the ES-DE app and any rollback backups VPX Manager saved. Your settings, ROMs, and scraped media in ~/ES-DE will not be touched, so reinstalling later keeps your setup intact.',
            async () => {
                const outcome = document.getElementById('esde-app-update-outcome');
                const btn = document.getElementById('btn-esde-app-remove');
                const updateBtn = document.getElementById('btn-esde-app-update');
                const rollbackBtn = document.getElementById('btn-esde-app-rollback');
                if (btn) btn.disabled = true;
                if (updateBtn) updateBtn.disabled = true;
                if (rollbackBtn) rollbackBtn.disabled = true;
                try {
                    const res = await fetch('/api/tools/esde-app/remove', { method: 'POST' });
                    const data = await res.json().catch(() => ({}));
                    if (!res.ok || !data.success) throw new Error(data.error || data.detail || 'Remove failed');
                    if (outcome) {
                        outcome.style.color = 'var(--accent-emerald)';
                        if (data.removed && data.removed.length) {
                            outcome.textContent = 'ES-DE App removed. Your ES-DE data in ~/ES-DE was kept.';
                            Toast.success('ES-DE App removed');
                        } else {
                            outcome.textContent = 'ES-DE was not installed.';
                            Toast.info('ES-DE was not installed');
                        }
                    }
                } catch (e) {
                    if (outcome) {
                        outcome.style.color = '#ef4444';
                        outcome.textContent = e.message;
                    }
                } finally {
                    if (btn) btn.disabled = false;
                    if (updateBtn) updateBtn.disabled = false;
                    if (rollbackBtn) rollbackBtn.disabled = false;
                    this.loadEsdeAppStatus();
                }
            }
        );
    },

    _renderSetsDbStatus(info) {
        const el = document.getElementById('sets-db-status');
        if (!el) return;
        const version = info.db_version || 'unknown';
        const source = info.source === 'downloaded' ? 'Downloaded update' : 'Bundled copy';
        const upstream = info.upstream_repo ? ` · ${this._pacEsc(info.upstream_repo)}` : '';
        const lastChecked = info.last_check_iso
            ? `Last checked ${new Date(info.last_check_iso).toLocaleString()}`
            : 'Not checked yet';
        const waiting = Array.isArray(info.waiting_sets) ? info.waiting_sets : [];
        let waitingNote = '';
        if (waiting.length > 0) {
            const names = waiting.map(w => this._pacEsc(w.set));
            const lead = names.length === 1
                ? '1 set needs a newer VPX Manager'
                : `${names.length} sets need a newer VPX Manager`;
            const tail = names.length === 1
                ? 'It will appear once VPX Manager is updated.'
                : 'They will appear once VPX Manager is updated.';
            if (names.length <= 5) {
                waitingNote = `<div style="margin-top: 0.5rem;">${lead}: <strong style="color: var(--text-primary);">${names.join(', ')}</strong>. ${tail}</div>`;
            } else {
                waitingNote = `<div style="margin-top: 0.5rem;">${lead}. ${tail}</div><details style="margin-top: 0.25rem;"><summary style="color: var(--text-tertiary); font-size: 0.82rem; cursor: pointer;">Show the ${names.length} sets</summary><div style="color: var(--text-tertiary); font-size: 0.82rem; margin-top: 0.25rem; line-height: 1.5;">${names.join(', ')}</div></details>`;
            }
        }
        el.innerHTML = `
            <div>Game database: <strong style="color: var(--text-primary);">${this._pacEsc(version)}</strong> (${source}${upstream})</div>
            <div style="color: var(--text-tertiary); font-size: 0.82rem; margin-top: 0.25rem;">${lastChecked}</div>${waitingNote}
        `;
        if (info.db_version) {
            const dbTone = info.outcome === 'error' ? 'muted' : 'emerald';
            this._setToolCardBadge('badge-card-sets-db', `DB ${info.db_version}`, dbTone);
            this._setToolCardBadge('pill-sets-db', info.db_version, dbTone);
        } else {
            this._setToolCardBadge('badge-card-sets-db', '', '');
            this._setToolCardBadge('pill-sets-db', '', '');
        }
    },

    async loadSetsDbStatus() {
        const el = document.getElementById('sets-db-status');
        try {
            const res = await fetch('/api/tools/sets-db/status');
            const data = await res.json();
            this._renderSetsDbStatus(data);
        } catch (e) {
            if (el) el.textContent = 'Could not load database status.';
        }
    },

    async checkSetsDbNow() {
        const btn = document.getElementById('btn-check-sets-db');
        const outcome = document.getElementById('sets-db-outcome');
        const originalContent = btn.innerHTML;
        btn.disabled = true;
        btn.innerHTML = '<div class="spinner" style="width: 14px; height: 14px;"></div> Checking...';
        if (outcome) outcome.textContent = '';
        try {
            const res = await fetch('/api/tools/sets-db/check', { method: 'POST' });
            const data = await res.json();
            this._renderSetsDbStatus(data);
            if (outcome) {
                if (data.outcome === 'updated') {
                    outcome.style.color = 'var(--accent-emerald)';
                    outcome.textContent = `Updated to version ${data.db_version || ''}`.trim();
                } else if (data.outcome === 'current' || data.outcome === 'throttled') {
                    outcome.style.color = 'var(--text-secondary)';
                    outcome.textContent = "You're up to date";
                } else if (data.outcome === 'disabled') {
                    outcome.style.color = 'var(--text-secondary)';
                    outcome.textContent = 'Database updates are turned off.';
                } else {
                    outcome.style.color = '#ef4444';
                    outcome.textContent = "Couldn't check for an update. Please try again later.";
                }
            }
        } catch (e) {
            if (outcome) {
                outcome.style.color = '#ef4444';
                outcome.textContent = "Couldn't check for an update. Please try again later.";
            }
        } finally {
            btn.disabled = false;
            btn.innerHTML = originalContent;
        }
    },

    nvramFiles: [],

    openNvramManager() {
        this._closeAllPanels();
        const panel = document.getElementById('nvram-manager-panel');
        const body = document.getElementById('nvram-manager-body');

        body.innerHTML = `
            <div style="padding: 0.5rem; height: 100%; display: flex; flex-direction: column;">
                <p style="margin-bottom: 1rem; line-height: 1.6; color: var(--text-secondary); font-size: 0.92rem;">
                    Upload pre-initialized NVRAM files to your master repository to prevent "Factory Settings Restored" errors during table boots.
                </p>

                <!-- Action Area -->
                <div style="display: grid; grid-template-columns: 1fr 1fr; gap: 0.75rem; margin-bottom: 1.5rem;">
                    <div style="background: var(--bg-surface); padding: 1rem; border-radius: 12px; border: 1px solid var(--glass-border); display: flex; flex-direction: column; align-items: center; justify-content: center; text-align: center;">
                        <a href="https://www.vpforums.org/index.php?app=downloads&showfile=1362" target="_blank" style="color: var(--accent-blue); text-decoration: none; display: flex; flex-direction: column; align-items: center; gap: 0.5rem; font-weight: 600; font-size: 0.85rem;">
                            <svg width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
                                <path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"></path>
                                <polyline points="15 3 21 3 21 9"></polyline>
                                <line x1="10" y1="14" x2="21" y2="3"></line>
                            </svg>
                            Get NVRAM Pack
                        </a>
                    </div>
                    <button class="btn btn-primary" id="btn-install-nvrams" style="flex-direction: column; height: auto; padding: 1rem; gap: 0.5rem; font-size: 0.85rem; border-radius: 12px;" onclick="ToolsPage.installNvramFiles()">
                        <svg width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
                            <polyline points="22 12 18 12 15 21 9 3 6 12 2 12"></polyline>
                        </svg>
                        Install All NVRAMs
                    </button>
                </div>

                <div id="nvram-dropzone" style="padding: 1.15rem 1rem; border: 2px dashed rgba(59, 130, 246, 0.45); border-radius: 12px; text-align: center; cursor: pointer; transition: border-color 0.2s, background 0.2s; background: rgba(59, 130, 246, 0.03); margin-bottom: 1.5rem;">
                    <div style="width: 36px; height: 36px; background: rgba(59, 130, 246, 0.12); border-radius: 10px; display: flex; align-items: center; justify-content: center; margin: 0 auto 0.55rem; color: var(--accent-blue);">
                        <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
                            <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/>
                            <polyline points="17 8 12 3 7 8"/>
                            <line x1="12" y1="3" x2="12" y2="15"/>
                        </svg>
                    </div>
                    <div style="font-weight: 600; font-size: 0.9rem; color: var(--text-primary);">Drop NVRAM files here, or click to browse</div>
                    <div style="font-size: 0.78rem; color: var(--text-tertiary); margin-top: 0.25rem;">Accepts .nv or .zip</div>
                    <input type="file" id="nvram-file-input" accept=".nv,.zip" multiple style="display: none;">
                </div>

                <div id="nvram-upload-progress" style="display: none; margin-bottom: 1.5rem; text-align: center; padding: 1.5rem; background: var(--bg-surface); border-radius: 12px; border: 1px solid var(--glass-border);">
                    <div class="spinner" style="width: 24px; height: 24px; margin: 0 auto 0.75rem;"></div>
                    <div id="nvram-progress-text" style="color: var(--text-primary); font-size: 0.85rem; font-weight: 500;">Processing files...</div>
                </div>

                <!-- File List Section -->
                <div style="flex: 1; min-height: 0; display: flex; flex-direction: column;">
                    <div style="display: flex; align-items: center; justify-content: space-between; margin-bottom: 0.75rem;">
                        <span style="font-size: 0.85rem; font-weight: 600; text-transform: uppercase; letter-spacing: 0.05em; color: var(--text-tertiary);">Repository Files</span>
                        <span id="nvram-count" class="badge" style="background: var(--glass-border); color: var(--text-secondary);">0 files</span>
                    </div>
                    <div id="nvram-file-list" style="flex: 1; overflow-y: auto; background: rgba(0,0,0,0.1); border-radius: 12px; border: 1px solid var(--glass-border); padding: 0.5rem;">
                        <div style="text-align: center; padding: 3rem 1rem; color: var(--text-tertiary); font-style: italic; font-size: 0.9rem;">
                            No files uploaded to repository yet.
                        </div>
                    </div>
                </div>
            </div>
        `;

        panel.classList.add('open');

        // Bind events
        const dropzone = document.getElementById('nvram-dropzone');
        const input = document.getElementById('nvram-file-input');

        dropzone.addEventListener('click', () => input.click());

        dropzone.addEventListener('dragover', (e) => {
            e.preventDefault();
            dropzone.style.borderColor = 'var(--accent-blue)';
            dropzone.style.background = 'rgba(59, 130, 246, 0.1)';
        });

        dropzone.addEventListener('dragleave', (e) => {
            e.preventDefault();
            dropzone.style.borderColor = 'rgba(59, 130, 246, 0.45)';
            dropzone.style.background = 'rgba(59, 130, 246, 0.03)';
        });

        dropzone.addEventListener('drop', (e) => {
            e.preventDefault();
            dropzone.style.borderColor = 'rgba(59, 130, 246, 0.45)';
            dropzone.style.background = 'rgba(59, 130, 246, 0.03)';
            if (e.dataTransfer.files && e.dataTransfer.files.length > 0) {
                ToolsPage.uploadNvramFiles(e.dataTransfer.files);
            }
        });

        input.addEventListener('change', (e) => {
            if (e.target.files && e.target.files.length > 0) {
                ToolsPage.uploadNvramFiles(e.target.files);
            }
        });

        this.loadNvramFiles();
    },

    async loadNvramFiles() {
        try {
            const res = await fetch('/api/tools/nvram/list');
            const data = await res.json();
            this.nvramFiles = data.files || [];
            this.renderNvramFileList();
        } catch (e) {
            console.error('Failed to load NVRAM files:', e);
        }
    },

    renderNvramFileList() {
        const list = document.getElementById('nvram-file-list');
        const count = document.getElementById('nvram-count');
        const btnInstall = document.getElementById('btn-install-nvrams');
        const footer = document.getElementById('nvram-manager-footer');

        if (!list) return;

        count.textContent = `${this.nvramFiles.length} file${this.nvramFiles.length === 1 ? '' : 's'}`;

        if (btnInstall) {
            btnInstall.disabled = this.nvramFiles.length === 0;
            // Optionally change style if disabled
            btnInstall.style.opacity = this.nvramFiles.length === 0 ? '0.5' : '1';
        }

        if (footer) {
            footer.style.display = this.nvramFiles.length > 0 ? 'flex' : 'none';
        }

        if (this.nvramFiles.length === 0) {
            list.innerHTML = `
                <div style="text-align: center; padding: 3rem 1rem; color: var(--text-tertiary); font-style: italic; font-size: 0.9rem;">
                    No files uploaded to repository yet.
                </div>
            `;
            return;
        }

        list.innerHTML = this.nvramFiles.map(file => `
            <div style="display: flex; align-items: center; justify-content: space-between; padding: 0.6rem 0.75rem; background: var(--bg-surface); border-radius: 8px; margin-bottom: 0.4rem; border: 1px solid var(--glass-border);">
                <div style="display: flex; align-items: center; gap: 0.6rem; overflow: hidden;">
                    <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="var(--text-tertiary)" stroke-width="2">
                        <path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"></path>
                        <polyline points="14 2 14 8 20 8"></polyline>
                    </svg>
                    <span style="font-size: 0.85rem; color: var(--text-secondary); white-space: nowrap; overflow: hidden; text-overflow: ellipsis;">${file}</span>
                </div>
                <button class="btn-icon" style="padding: 4px; color: var(--text-tertiary);" onclick="ToolsPage.deleteNvramFile('${file}')">
                    <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg>
                </button>
            </div>
        `).join('');
    },

    async deleteNvramFile(filename) {
        Modal.confirm('Delete NVRAM File', `Are you sure you want to delete <strong>${filename}</strong>?`, async () => {
            try {
                const res = await fetch(`/api/tools/nvram/${filename}`, { method: 'DELETE' });
                const data = await res.json();
                if (data.success) {
                    Toast.success(`Deleted ${filename}`);
                    this.loadNvramFiles();
                } else {
                    Toast.error('Failed to delete: ' + data.error);
                }
            } catch (e) {
                Toast.error('Error deleting file: ' + e.message);
            }
        });
    },

    async deleteAllNvramFiles() {
        Modal.confirm('Delete All NVRAM Files', `Are you sure you want to delete <strong>all ${this.nvramFiles.length}</strong> files in the repository? This cannot be undone.`, async () => {
            try {
                const res = await fetch('/api/tools/nvram/all/delete', { method: 'DELETE' });
                const data = await res.json();
                if (data.success) {
                    Toast.success(`Deleted ${data.count} files`);
                    this.loadNvramFiles();
                } else {
                    Toast.error('Failed to delete: ' + data.error);
                }
            } catch (e) {
                Toast.error('Error deleting files: ' + e.message);
            }
        });
    },

    async installNvramFiles() {
        const btn = document.getElementById('btn-install-nvrams');
        const originalContent = btn.innerHTML;
        btn.disabled = true;
        btn.innerHTML = '<div class="spinner" style="width: 16px; height: 16px; margin-bottom: 0.25rem;"></div> Installing...';

        try {
            const res = await fetch('/api/tools/nvram/install', { method: 'POST' });
            const data = await res.json();
            if (data.success) {
                Toast.success(`Successfully installed ${data.installed} NVRAM files across your table library.`);
                if (data.failures && data.failures.length > 0) {
                    console.warn('Individual install failures:', data.failures);
                }
            } else {
                Toast.error('Installation failed: ' + data.error);
            }
        } catch (e) {
            Toast.error('Error during installation: ' + e.message);
        } finally {
            btn.disabled = false;
            btn.innerHTML = originalContent;
        }
    },

    closeNvramManager() {
        document.getElementById('nvram-manager-panel').classList.remove('open');
    },

    pacItems: [],
    pacKeySet: false,

    _pacEsc(text) {
        return String(text ?? '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
    },

    _pacFormatBytes(bytes) {
        if (!bytes && bytes !== 0) return '';
        const units = ['B', 'KB', 'MB', 'GB'];
        let i = 0;
        let n = bytes;
        while (n >= 1024 && i < units.length - 1) { n /= 1024; i++; }
        return `${n.toFixed(i === 0 ? 0 : 1)} ${units[i]}`;
    },

    openPacConverter() {
        this._closeAllPanels();
        const panel = document.getElementById('pac-converter-panel');
        const body = document.getElementById('pac-converter-body');
        this.dmdFile = null;
        this.dmdTables = [];
        this.pacResults = {};

        body.innerHTML = `
            <div style="padding: 0.5rem; height: 100%; display: flex; flex-direction: column;">
                <p style="margin-bottom: 1rem; line-height: 1.6; color: var(--text-secondary); font-size: 0.92rem;">
                    VPX 10.9 can't load older DMD color files directly. Drop in a color file below and this tool
                    converts it — whatever format it is — and places it in the table you choose. Files already
                    sitting in your tables are listed underneath and can all be converted in place.
                    Source files are never modified or deleted.
                </p>

                <!-- Drop Section -->
                <div style="background: var(--bg-surface); padding: 1rem; border-radius: 12px; border: 1px solid var(--glass-border); margin-bottom: 1.5rem;">
                    <div style="font-size: 0.82rem; font-weight: 600; text-transform: uppercase; letter-spacing: 0.05em; color: var(--text-tertiary); margin-bottom: 0.6rem;">Add a Color File</div>
                    <div id="dmd-dropzone" style="border: 2px dashed rgba(59, 130, 246, 0.45); border-radius: 12px; background: rgba(59, 130, 246, 0.03); padding: 1.15rem 1rem; text-align: center; cursor: pointer; transition: border-color 0.15s, background 0.15s;">
                        <div style="width: 36px; height: 36px; background: rgba(59, 130, 246, 0.12); border-radius: 10px; display: flex; align-items: center; justify-content: center; margin: 0 auto 0.55rem; color: var(--accent-blue);">
                            <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
                                <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"></path>
                                <polyline points="17 8 12 3 7 8"></polyline>
                                <line x1="12" y1="3" x2="12" y2="15"></line>
                            </svg>
                        </div>
                        <div style="font-size: 0.9rem; font-weight: 600; color: var(--text-primary);">Drop a color file here, or click to browse</div>
                        <div style="font-size: 0.78rem; color: var(--text-tertiary); margin-top: 0.25rem;">Accepts .pac, .cRZ, or .zip</div>
                    </div>
                    <input type="file" id="dmd-file-input" accept=".pac,.crz,.zip,.pal,.vni,.fsq,.cromc" style="display: none;">
                    <div id="dmd-drop-file-row" style="display: none; margin-top: 0.75rem; font-size: 0.88rem; color: var(--text-primary);"></div>
                    <div style="display: flex; gap: 0.5rem; align-items: center; margin-top: 0.75rem; min-width: 0;">
                        <select id="dmd-table-select" disabled
                            style="flex: 1 1 0; min-width: 0; max-width: 100%; overflow: hidden; text-overflow: ellipsis; padding: 0.55rem 0.75rem; border-radius: 8px; border: 1px solid var(--glass-border); background: rgba(0,0,0,0.15); color: var(--text-primary); font-size: 0.9rem;">
                            <option value="">Choose a Table…</option>
                        </select>
                        <button class="btn btn-primary" id="btn-dmd-place" disabled style="flex-shrink: 0; white-space: nowrap; opacity: 0.5;" onclick="ToolsPage.placeDroppedFile()">Convert &amp; Install</button>
                    </div>
                    <div id="dmd-drop-result" style="font-size: 0.85rem; margin-top: 0.6rem;"></div>
                </div>

                <!-- Key Section -->
                <div id="pac-key-section" style="background: var(--bg-surface); padding: 1rem; border-radius: 12px; border: 1px solid var(--glass-border); margin-bottom: 1.5rem;">
                    <div style="font-size: 0.82rem; color: var(--text-tertiary);">Checking PAC key…</div>
                </div>

                <!-- Scan List Section -->
                <div style="flex: 1; min-height: 0; display: flex; flex-direction: column;">
                    <div style="display: flex; align-items: center; justify-content: space-between; margin-bottom: 0.75rem;">
                        <span style="font-size: 0.85rem; font-weight: 600; text-transform: uppercase; letter-spacing: 0.05em; color: var(--text-tertiary);">Color Files in Your Tables</span>
                        <span id="pac-count" class="badge" style="background: var(--glass-border); color: var(--text-secondary);">0 files</span>
                    </div>
                    <div id="pac-file-list" style="flex: 1; overflow-y: auto; background: rgba(0,0,0,0.1); border-radius: 12px; border: 1px solid var(--glass-border); padding: 0.5rem;">
                        <div style="text-align: center; padding: 3rem 1rem; color: var(--text-tertiary); font-style: italic; font-size: 0.9rem;">
                            Scanning…
                        </div>
                    </div>
                </div>

                <div style="display: flex; justify-content: flex-end; margin-top: 1rem;">
                    <button class="btn btn-primary" id="btn-convert-pacs" onclick="ToolsPage.convertPacs()">
                        Convert All
                    </button>
                </div>

                <div style="font-size: 0.78rem; color: var(--text-tertiary); margin-top: 1rem; text-align: center; line-height: 1.7;">
                    PAC conversion by <a href="https://github.com/KrakenByteKraken/pac2vni" target="_blank" style="color: var(--accent-blue); text-decoration: none;">pac2vni © KrakenByte</a> (GPL-3.0)<br>
                    Serum conversion by <a href="https://github.com/PPUC/libserum" target="_blank" style="color: var(--accent-blue); text-decoration: none;">libserum © PPUC</a> (GPL)
                </div>
            </div>
        `;

        panel.classList.add('open');

        const dropzone = document.getElementById('dmd-dropzone');
        const fileInput = document.getElementById('dmd-file-input');
        dropzone.addEventListener('click', () => fileInput.click());
        fileInput.addEventListener('change', () => {
            if (fileInput.files && fileInput.files[0]) this.setDmdFile(fileInput.files[0]);
            fileInput.value = '';
        });
        ['dragenter', 'dragover'].forEach(evt => dropzone.addEventListener(evt, (e) => {
            e.preventDefault();
            dropzone.style.borderColor = 'var(--accent-blue)';
            dropzone.style.background = 'rgba(59, 130, 246, 0.08)';
        }));
        ['dragleave', 'drop'].forEach(evt => dropzone.addEventListener(evt, (e) => {
            e.preventDefault();
            dropzone.style.borderColor = 'rgba(59, 130, 246, 0.45)';
            dropzone.style.background = 'rgba(59, 130, 246, 0.03)';
        }));
        dropzone.addEventListener('drop', (e) => {
            const files = e.dataTransfer && e.dataTransfer.files;
            if (files && files[0]) this.setDmdFile(files[0]);
        });

        this.loadPacKey();
        this.loadPacScan();
    },

    closePacConverter() {
        document.getElementById('pac-converter-panel').classList.remove('open');
    },

    dmdFile: null,
    dmdTables: [],
    pacResults: {},

    async setDmdFile(file) {
        this.dmdFile = file;
        const row = document.getElementById('dmd-drop-file-row');
        const result = document.getElementById('dmd-drop-result');
        if (row) {
            row.style.display = 'block';
            row.innerHTML = `Selected: <strong>${this._pacEsc(file.name)}</strong> · ${this._pacFormatBytes(file.size)}`;
        }
        if (result) result.innerHTML = '';
        await this.loadDmdTables(file.name);
    },

    async loadDmdTables(filename) {
        const select = document.getElementById('dmd-table-select');
        const btn = document.getElementById('btn-dmd-place');
        if (!select) return;
        select.disabled = true;
        select.innerHTML = '<option value="">Loading tables…</option>';
        try {
            const res = await fetch('/api/tools/pac/tables?filename=' + encodeURIComponent(filename || ''));
            const data = await res.json();
            this.dmdTables = data.tables || [];
            if (this.dmdTables.length === 0) {
                select.innerHTML = '<option value="">No tables with a known ROM</option>';
                return;
            }
            select.innerHTML = this.dmdTables.map(t =>
                `<option value="${t.id}">${this._pacEsc(t.name)} (${this._pacEsc(t.rom)})</option>`
            ).join('');
            if (data.suggested_id != null) {
                select.value = String(data.suggested_id);
            }
            select.disabled = false;
            if (btn) { btn.disabled = false; btn.style.opacity = '1'; }
        } catch (e) {
            select.innerHTML = '<option value="">Could not load tables</option>';
        }
    },

    async placeDroppedFile() {
        if (!this.dmdFile) {
            Toast.error('Choose a color file first.');
            return;
        }
        const select = document.getElementById('dmd-table-select');
        const tableId = select ? select.value : '';
        if (!tableId) {
            Toast.error('Choose the table this file belongs to.');
            return;
        }
        const btn = document.getElementById('btn-dmd-place');
        const result = document.getElementById('dmd-drop-result');
        const originalContent = btn.innerHTML;
        btn.disabled = true;
        btn.innerHTML = '<div class="spinner" style="width: 14px; height: 14px;"></div> Working...';
        if (result) result.innerHTML = '';

        try {
            const formData = new FormData();
            formData.append('file', this.dmdFile);
            formData.append('table_id', tableId);
            const res = await fetch('/api/tools/pac/drop', { method: 'POST', body: formData });
            const data = await res.json();
            if (data.success) {
                const placed = (data.outputs || []).join(' + ');
                if (result) {
                    result.style.color = 'var(--accent-emerald)';
                    result.textContent = `✓ Placed ${placed} in ${data.table}.${data.note ? ' ' + data.note : ''}`;
                }
                Toast.success(`Color file placed in ${data.table}.`);
                this.loadPacScan();
            } else {
                if (result) {
                    result.style.color = '#ef4444';
                    result.textContent = `✗ ${data.error || 'Failed'}`;
                }
                Toast.error(data.error || 'Failed to place the file.');
                if (data.needs_key) {
                    this.loadPacKey();
                    const keyBox = document.getElementById('pac-key-section');
                    if (keyBox) keyBox.scrollIntoView({ behavior: 'smooth', block: 'center' });
                }
            }
        } catch (e) {
            Toast.error('Error placing file: ' + e.message);
        } finally {
            btn.disabled = false;
            btn.innerHTML = originalContent;
        }
    },

    _renderPacKeySection(keySet, keyMasked = '', discovered = null) {
        const box = document.getElementById('pac-key-section');
        if (!box) return;

        if (keySet) {
            box.style.background = 'rgba(16, 185, 129, 0.08)';
            box.style.border = '1px solid rgba(16, 185, 129, 0.32)';
            box.innerHTML = `
                <div style="display: flex; align-items: center; justify-content: space-between; gap: 0.75rem;">
                    <div style="display: flex; align-items: center; gap: 0.65rem; min-width: 0;">
                        <div style="width: 28px; height: 28px; border-radius: 50%; background: rgba(16, 185, 129, 0.16); color: #34d399; display: flex; align-items: center; justify-content: center; flex-shrink: 0;">
                            <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5">
                                <polyline points="20 6 9 17 4 12"></polyline>
                            </svg>
                        </div>
                        <div style="min-width: 0;">
                            <div style="font-size: 0.9rem; font-weight: 600; color: #34d399;">PAC key saved</div>
                            <div style="font-size: 0.78rem; color: var(--text-tertiary); margin-top: 1px;">Ready to convert · <span style="letter-spacing: 0.08em;">${this._pacEsc(keyMasked)}</span></div>
                        </div>
                    </div>
                    <button class="btn-icon" id="btn-delete-pac-key" title="Remove saved PAC key" onclick="ToolsPage.deletePacKey()"
                        style="padding: 6px; border-radius: 8px; color: var(--text-tertiary); flex-shrink: 0;">
                        <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
                            <line x1="18" y1="6" x2="6" y2="18"></line>
                            <line x1="6" y1="6" x2="18" y2="18"></line>
                        </svg>
                    </button>
                </div>
            `;
        } else {
            box.style.background = 'var(--bg-surface)';
            box.style.border = '1px solid var(--glass-border)';
            box.innerHTML = `
                <div style="display: flex; align-items: center; justify-content: space-between; margin-bottom: 0.6rem;">
                    <span style="font-size: 0.82rem; font-weight: 600; text-transform: uppercase; letter-spacing: 0.05em; color: var(--text-tertiary);">PAC Key</span>
                    <span class="badge" style="background: rgba(245, 158, 11, 0.14); color: #fbbf24; border: 1px solid rgba(245, 158, 11, 0.3);">Required</span>
                </div>
                <div style="display: flex; gap: 0.5rem; align-items: center;">
                    <input type="password" id="pac-key-input" placeholder="32-character hex key" autocomplete="off"
                        style="flex: 1; padding: 0.55rem 0.75rem; border-radius: 8px; border: 1px solid var(--glass-border); background: rgba(0,0,0,0.15); color: var(--text-primary); font-size: 0.9rem;">
                    <button class="btn btn-primary" id="btn-save-pac-key" onclick="ToolsPage.savePacKey()">Save Key</button>
                </div>
                <div style="font-size: 0.8rem; color: var(--text-tertiary); margin-top: 0.55rem;">
                    No key saved yet. <a href="https://www.vpforums.org/index.php?showtopic=56287" target="_blank" style="color: var(--accent-blue); text-decoration: none;">Where do I find the key?</a>
                    Windows users: it's the <code>vni.key</code> value in your DmdDevice.ini.
                </div>
                ${(discovered && discovered.available) ? `
                <div style="display: flex; align-items: center; gap: 0.6rem; margin-top: 0.75rem; padding: 0.6rem 0.75rem; background: rgba(59, 130, 246, 0.08); border: 1px solid rgba(59, 130, 246, 0.25); border-radius: 8px;">
                    <div style="font-size: 0.82rem; color: var(--text-secondary); flex: 1;">
                        A PAC key was found in your <strong>${this._pacEsc(discovered.source)}</strong> (<span style="letter-spacing: 0.08em;">${this._pacEsc(discovered.key_masked || '')}</span>).
                    </div>
                    <button class="btn btn-primary" id="btn-use-discovered-key" onclick="ToolsPage.useDiscoveredKey()">Use It</button>
                </div>` : ''}
            `;
        }
    },

    async useDiscoveredKey() {
        const btn = document.getElementById('btn-use-discovered-key');
        if (btn) btn.disabled = true;
        try {
            const res = await fetch('/api/tools/pac/key/discover', { method: 'POST' });
            const data = await res.json();
            if (data.success) {
                this.pacKeySet = true;
                Toast.success(`PAC key saved from ${data.source}.`);
                this._renderPacKeySection(true, data.key_masked || '');
            } else {
                Toast.error(data.error || 'No key was found.');
                if (btn) btn.disabled = false;
            }
        } catch (e) {
            Toast.error('Error saving key: ' + e.message);
            if (btn) btn.disabled = false;
        }
    },

    async loadPacKey() {
        try {
            const res = await fetch('/api/tools/pac/key');
            const data = await res.json();
            this.pacKeySet = !!data.key_set;
            this._renderPacKeySection(this.pacKeySet, data.key_masked || '', data.discovered || null);
        } catch (e) {
            const box = document.getElementById('pac-key-section');
            if (box) box.innerHTML = '<div style="font-size: 0.82rem; color: #f87171;">Could not check key status.</div>';
        }
    },

    async savePacKey() {
        const input = document.getElementById('pac-key-input');
        const btn = document.getElementById('btn-save-pac-key');
        const key = ((input && input.value) || '').trim();
        if (!key) {
            Toast.error('Paste the 32-character key first.');
            return;
        }
        if (btn) btn.disabled = true;
        try {
            const res = await fetch('/api/tools/pac/key', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ key })
            });
            const data = await res.json();
            if (data.success) {
                this.pacKeySet = true;
                Toast.success('PAC key saved.');
                this._renderPacKeySection(true, data.key_masked || '');
            } else {
                Toast.error(data.error || 'Failed to save key.');
            }
        } catch (e) {
            Toast.error('Error saving key: ' + e.message);
        } finally {
            if (btn) btn.disabled = false;
        }
    },

    async deletePacKey() {
        Modal.confirm(
            'Remove PAC Key',
            'Remove your saved PAC key? You will need to enter it again before converting <code>.pac</code> files.',
            async () => {
                try {
                    const res = await fetch('/api/tools/pac/key', {
                        method: 'POST',
                        headers: { 'Content-Type': 'application/json' },
                        body: JSON.stringify({ key: '' })
                    });
                    const data = await res.json();
                    if (data.success) {
                        this.pacKeySet = false;
                        Toast.success('PAC key removed.');
                        this._renderPacKeySection(false, '');
                    } else {
                        Toast.error(data.error || 'Failed to remove key.');
                    }
                } catch (e) {
                    Toast.error('Error removing key: ' + e.message);
                }
            }
        );
    },

    async loadPacScan() {
        try {
            const res = await fetch('/api/tools/pac/scan');
            const data = await res.json();
            this.pacItems = data.items || [];
            this.renderPacList();
        } catch (e) {
            console.error('Failed to scan PAC files:', e);
        }
    },

    renderPacList() {
        const list = document.getElementById('pac-file-list');
        const count = document.getElementById('pac-count');
        const btnConvert = document.getElementById('btn-convert-pacs');
        if (!list) return;

        count.textContent = `${this.pacItems.length} file${this.pacItems.length === 1 ? '' : 's'}`;
        if (btnConvert) {
            btnConvert.disabled = this.pacItems.length === 0;
            btnConvert.style.opacity = this.pacItems.length === 0 ? '0.5' : '1';
        }

        if (this.pacItems.length === 0) {
            list.innerHTML = `
                <div style="text-align: center; padding: 3rem 1rem; color: var(--text-tertiary); font-style: italic; font-size: 0.9rem;">
                    No unconverted color files found.
                </div>
            `;
            return;
        }

        list.innerHTML = this.pacItems.map((item) => {
            const last = this.pacResults[item.id];
            const failed = Boolean(last && !last.success);
            const status = failed
                ? `<span style="font-size: 0.8rem; color: #ef4444; white-space: nowrap; margin-left: 0.75rem; flex-shrink: 0;">✗ Failed</span>`
                : `<span style="font-size: 0.8rem; color: var(--text-tertiary); white-space: nowrap; margin-left: 0.75rem; flex-shrink: 0;">Not converted yet</span>`;
            const errorRow = failed
                ? `<div style="margin-top: 0.4rem; font-size: 0.8rem; line-height: 1.45; color: #ef4444; overflow-wrap: anywhere; word-break: break-word;">${this._pacEsc(last.error || 'Failed')}</div>`
                : '';
            return `
            <div style="padding: 0.6rem 0.75rem; background: var(--bg-surface); border-radius: 8px; margin-bottom: 0.4rem; border: 1px solid var(--glass-border);">
                <div style="display: flex; align-items: center; justify-content: space-between; min-width: 0;">
                    <div style="display: flex; align-items: center; gap: 0.6rem; overflow: hidden; min-width: 0; flex: 1;">
                        <div style="overflow: hidden; min-width: 0;">
                            <div style="font-size: 0.85rem; color: var(--text-primary); white-space: nowrap; overflow: hidden; text-overflow: ellipsis;">
                                ${this._pacEsc(item.table)}
                                ${item.zipped ? '<span class="badge" style="background: var(--glass-border); color: var(--text-secondary); margin-left: 0.35rem;">zipped</span>' : ''}
                            </div>
                            <div style="font-size: 0.78rem; color: var(--text-tertiary); white-space: nowrap; overflow: hidden; text-overflow: ellipsis;">
                                ${this._pacEsc(item.rom)} / ${this._pacEsc(item.filename)} · ${this._pacFormatBytes(item.size)}
                            </div>
                        </div>
                    </div>
                    ${status}
                </div>
                ${errorRow}
            </div>`;
        }).join('');
    },

    async convertPacs() {
        const ids = this.pacItems.map(item => item.id);
        if (ids.length === 0) {
            Toast.error('Nothing to convert.');
            return;
        }
        // If the user typed a key but never saved it, save it now so
        // PAC files in the batch can convert.
        const hasPac = this.pacItems.some(item => item.kind === 'pac');
        if (hasPac && !this.pacKeySet) {
            const input = document.getElementById('pac-key-input');
            if (input && input.value.trim()) {
                await this.savePacKey();
            }
        }

        const btn = document.getElementById('btn-convert-pacs');
        const originalContent = btn.innerHTML;
        btn.disabled = true;
        btn.innerHTML = '<div class="spinner" style="width: 14px; height: 14px;"></div> Converting...';

        try {
            const res = await fetch('/api/tools/pac/convert', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ ids })
            });
            const data = await res.json();
            this.pacResults = {};
            (data.results || []).forEach(r => { this.pacResults[r.id] = r; });

            if (data.converted > 0) {
                Toast.success(`Converted ${data.converted} file${data.converted === 1 ? '' : 's'}.`);
            } else {
                Toast.error('No files were converted. See the per-file errors.');
            }
            if ((data.results || []).some(r => r.needs_key)) {
                this.loadPacKey();
            }
            // Converted rows drop out of a fresh scan; failures stay
            // listed with their reason (kept in pacResults above).
            await this.loadPacScan();
        } catch (e) {
            Toast.error('Error during conversion: ' + e.message);
        } finally {
            btn.disabled = false;
            btn.innerHTML = originalContent;
        }
    },

    async uploadNvramFiles(files) {
        const progress = document.getElementById('nvram-upload-progress');
        const progressText = document.getElementById('nvram-progress-text');
        const dropzone = document.getElementById('nvram-dropzone');

        progress.style.display = 'block';
        dropzone.style.display = 'none';

        try {
            let totalAdded = 0;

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
                    Toast.error(`Failed to process ${file.name}: ${data.error}`);
                }
            }

            if (totalAdded > 0) {
                Toast.success(`Successfully added ${totalAdded} NVRAM files to repository`);
                this.loadNvramFiles();
            }
        } catch (e) {
            Toast.error('Upload failed: ' + e.message);
        } finally {
            progress.style.display = 'none';
            dropzone.style.display = 'block';
            document.getElementById('nvram-file-input').value = '';
        }
    },

    async openBackglassPanel() {
        this._closeAllPanels();
        const panel = document.getElementById('backglass-panel');
        const body = document.getElementById('backglass-panel-body');
        panel.classList.add('open');

        try {
            const res = await fetch('/api/backglass/settings');
            const settings = await res.json();
            this.currentBackglassSettings = settings;

            body.innerHTML = `
                <div style="padding: 1rem;">
                    <div style="display: flex; align-items: center; justify-content: space-between; margin-bottom: 2rem; background: rgba(255,255,255,0.03); padding: 1rem; border-radius: 12px; border: 1px solid var(--glass-border);">
                        <div>
                            <div style="font-weight: 700; color: var(--text-primary); margin-bottom: 2px;">Enable Backglass Companion</div>
                            <div style="font-size: 0.8rem; color: var(--text-tertiary);">Automatically start with Emulation Station</div>
                        </div>
                        <label class="switch">
                            <input type="checkbox" id="bg-enabled" ${settings.enabled ? 'checked' : ''}>
                            <span class="slider round"></span>
                        </label>
                    </div>

                    <div class="settings-group" style="margin-bottom: 2rem; border: 1px solid var(--border-subtle); padding: var(--space-md); border-radius: var(--radius-md); background: rgba(255,255,255,0.02);">
                        <div style="font-weight: 600; font-size: 0.9rem; margin-bottom: var(--space-xs); color: var(--text-secondary);">Backglass Assignment</div>
                        <div style="font-size: 0.85rem; color: var(--text-tertiary); line-height: 1.4;">
                            You can assign which monitor should show the backglass in your 
                            <a href="#settings" onclick="ToolsPage.closeBackglassPanel()" style="color: var(--accent-blue); text-decoration: none;">Cabinet Display Profile</a>.
                        </div>
                        <div style="margin-top: var(--space-sm); padding-top: var(--space-sm); border-top: 1px solid rgba(255,255,255,0.05); display: flex; justify-content: space-between; align-items: center;">
                            <span style="font-size: 0.75rem; font-weight: 600; text-transform: uppercase; letter-spacing: 0.05em; color: var(--text-muted);">Current monitor</span>
                            <span id="current-bg-assignment" style="font-size: 0.85rem; color: var(--accent-emerald); font-weight: 600;">-- None --</span>
                        </div>
                    </div>

                </div>
            `;

            // Display current assignment
            const assignmentText = document.getElementById('current-bg-assignment');
            if (settings.screen_name) {
                assignmentText.innerText = `[${settings.screen_index}] ${settings.screen_name}`;
            } else if (settings.screen_index !== undefined) {
                assignmentText.innerText = `Monitor ${settings.screen_index}`;
            }


        } catch (e) {
            body.innerHTML = `<div class="error-state">Failed to load settings: ${e.message}</div>`;
        }
    },


    async saveBackglassSettings() {
        const btn = document.getElementById('btn-save-backglass');
        btn.disabled = true;
        btn.innerText = 'Saving...';

        const settings = {
            enabled: document.getElementById('bg-enabled').checked
        };

        try {
            const res = await fetch('/api/backglass/settings', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(settings)
            });
            const data = await res.json();
            if (data.success) {
                Toast.success('Backglass settings saved');
                this.closeBackglassPanel();
            } else {
                Toast.error('Failed to save settings');
            }
        } catch (e) {
            Toast.error('Error saving settings: ' + e.message);
        } finally {
            btn.disabled = false;
            btn.innerText = 'Save Changes';
        }
    },

    closeBackglassPanel() {
        document.getElementById('backglass-panel').classList.remove('open');
    },

    async identifyScreens() {
        try {
            await fetch('/api/backglass/identify', { method: 'POST' });
            Toast.info('Check your monitors for identification numbers');
        } catch (e) {
            Toast.error('Failed to trigger screen identification');
        }
    }
};
