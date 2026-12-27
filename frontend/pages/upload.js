/* ═══════════════════════════════════════════════════════════
   Import Table Page — VPinFE-style with VPS search
   ═══════════════════════════════════════════════════════════ */

const UploadPage = {
    _state: {
        vpxFile: null,
        b2sFile: null,
        romFiles: [],
        puppackFile: [],
        flexdmdFile: [],
        musicFile: [],
        altsoundFile: [],
        altcolorFile: [],
        nvramFiles: [],
        vbsFile: null,
        iniFile: null,
        vpsId: '',
        vpsType: '',
        deletedFiles: [], // List of relative paths to delete on server
        spikeExpected: null, // {set, folder, version, image_display} when the table needs a built set
        spikeSetInfo: null, // {key_required, family, input_kind, playable_here} from spike status
        spikeIndex: [], // All known sets [{set, folder, version}] for local match checks
    },
    _searchTimeout: null,

    async render() {
        const container = document.getElementById('page-container');
        container.innerHTML = `
            <div class="page-header">
                <h1 class="page-title">Add New Table</h1>
                <p class="page-subtitle">Add a new table with all its associated files. Each slot guides files to the correct folder</p>
            </div>

            <div class="import-form">
                <div style="display: flex; justify-content: flex-end; margin-bottom: var(--space-md);">
                    <a href="https://virtualpinballspreadsheet.github.io/games?f=vpx" target="_blank" rel="noopener" class="btn btn-secondary" style="display: flex; align-items: center; gap: 8px; font-size: 0.85rem; padding: 6px 16px; border-radius: 8px; border: 1px solid rgba(255,255,255,0.05); background: rgba(255,255,255,0.03);">
                        <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"></path><polyline points="15 3 21 3 21 9"></polyline><line x1="10" y1="14" x2="21" y2="3"></line></svg>
                        Open Virtual Pinball Spreadsheet
                    </a>
                </div>
                <!-- Step 1: Table Info -->
                <div class="settings-section">
                    <div class="settings-section-title">
                        <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><circle cx="12" cy="12" r="3"/><path d="M12 2v4m0 12v4m-7.07-3.93l2.83-2.83m8.48-8.48l2.83-2.83M2 12h4m12 0h4M4.93 4.93l2.83 2.83m8.48 8.48l2.83 2.83"/></svg>
                        Step 1: Table Info
                    </div>
                    <div class="card">
                        <div class="import-info-grid">
                            <div class="input-group">
                                <label class="input-label">Table Name *</label>
                                <input class="input-field" id="import-table-name" placeholder="Start typing to search VPS database..." autocomplete="off">
                            </div>
                            <div class="input-group">
                                <label class="input-label">Manufacturer</label>
                                <input class="input-field" id="import-manufacturer" placeholder="e.g. Data East">
                            </div>
                            <div class="input-group">
                                <label class="input-label">Year</label>
                                <input class="input-field" id="import-year" placeholder="e.g. 1993">
                            </div>
                        </div>
                        <div id="vps-match-banner" style="display: none;"></div>
                        <div style="margin-top: var(--space-sm); font-size: 0.78rem; color: var(--text-muted);">
                            Creates folder: <code id="import-folder-preview" style="color: var(--accent-purple);">—</code>
                        </div>
                    </div>
                </div>

                <!-- Step 2: File Upload Slots -->
                <div class="settings-section">
                    <div class="settings-section-title">
                        <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M21 15v4a2 2 0 01-2 2H5a2 2 0 01-2-2v-4"/><polyline points="17 8 12 3 7 8"/><line x1="12" y1="3" x2="12" y2="15"/></svg>
                        Step 2: Upload Files
                    </div>

                    <div class="import-slots-grid">
                        ${this._renderFileSlot('vpx', 'Table File (.vpx)', '.vpx', true, 'blue', 'The Visual Pinball X table file', 'M12 2L2 7l10 5 10-5-10-5zM2 17l10 5 10-5M2 12l10 5 10-5')}
                        ${this._renderFileSlot('b2s', 'Backglass (.directb2s)', '.directb2s', false, 'purple', 'Direct B2S backglass file', 'M4 3h16a2 2 0 012 2v14a2 2 0 01-2 2H4a2 2 0 01-2-2V5a2 2 0 012-2zM9 3v18M15 3v18M3 9h6M15 9h6M3 15h6M15 15h6')}
                        ${this._renderFileSlot('rom', 'PinMAME / VPMU ROMs', '.zip,.7z,.spk,.iso,.raw,.img,.code,.pkg,.ed,.scooby', false, 'emerald', 'ROM .zip or VPMU game software → pinmame/roms/', 'M20 7l-8-4-8 4m16 0l-8 4m8-4v10l-8 4m0-10L4 7m8 4v10M4 7v10l8 4', [], true)}
                        ${this._renderFileSlot('vbs', 'VBS Script (.vbs)', '.vbs', false, 'purple', 'Extracted table file script', 'M8 9l3 3-3 3m5 0h3M5 20h14a2 2 0 002-2V6a2 2 0 00-2-2H5a2 2 0 00-2 2v12a2 2 0 002 2z')}
                        ${this._renderFileSlot('nvram', 'PinMAME NVRAMs (.nv)', '.nv', false, 'indigo', 'NVRAM file(s) → pinmame/nvram/', 'M14.7 6.3a1 1 0 0 0 0 1.4l1.6 1.6a1 1 0 0 0 1.4 0l3.77-3.77a6 6 0 0 1-7.94 7.94l-6.91 6.91a2.12 2.12 0 0 1-3-3l6.91-6.91a6 6 0 0 1 7.94-7.94l-3.76 3.76z', [], true)}
                        ${this._renderFileSlot('ini', 'Table Settings INI (.ini)', '.ini', false, 'emerald', 'Table-specific settings file', 'M10.325 4.317c.426-1.756 2.924-1.756 3.35 0a1.724 1.724 0 002.573 1.066c1.543-.94 3.31.826 2.37 2.37a1.724 1.724 0 001.065 2.572c1.756.426 1.756 2.924 0 3.35a1.724 1.724 0 00-1.066 2.573c.94 1.543-.826 3.31-2.37 2.37a1.724 1.724 0 00-2.572 1.065c-.426 1.756-2.924 1.756-3.35 0a1.724 1.724 0 00-2.573-1.066c-1.543.94-3.31-.826-2.37-2.37a1.724 1.724 0 00-1.065-2.572c-1.756-.426-1.756-2.924 0-3.35a1.724 1.724 0 001.066-2.573c-.94-1.543.826-3.31 2.37-2.37.996.608 2.296.07 2.572-1.065z M15 12a3 3 0 11-6 0 3 3 0 016 0z')}
                        ${this._renderFileSlot('puppack', 'PUP Pack (Archive/Files)', '.zip,.7z,.rar', false, 'amber', 'PuP-Pack arc → extracted to pupvideos/', 'M15 10l4.553-2.276A1 1 0 0121 8.618v6.764a1 1 0 01-1.447.894L15 14M5 18h8a2 2 0 002-2V8a2 2 0 00-2-2H5a2 2 0 00-2 2v8a2 2 0 002 2z', [], true)}
                        ${this._renderFileSlot('flexdmd', 'FlexDMD / UltraDMD Assets', '.zip,.7z,.rar', false, 'amber', 'Folder matching .vpx name for DMD assets', 'M4 5a1 1 0 011-1h14a1 1 0 011 1v2a1 1 0 01-1 1H5a1 1 0 01-1-1V5zM4 13a1 1 0 011-1h14a1 1 0 011 1v2a1 1 0 01-1 1H5a1 1 0 01-1-1v-2zM4 21a1 1 0 011-1h14a1 1 0 011 1v2a1 1 0 01-1 1H5a1 1 0 01-1-1v-2z', [], true)}
                        ${this._renderFileSlot('altcolor', 'AltColor (Archive/Files)', '.cROMc,.cROM,.zip,.7z,.rar,.vni,.pal,.pac,.vpp', false, 'orange', 'Serum or color files → pinmame/altcolor/', 'M7 21a4 4 0 01-4-4V5a2 2 0 012-2h4a2 2 0 012 2v12a4 4 0 01-4 4zm0 0h12a2 2 0 002-2v-4a2 2 0 00-2-2h-2.343M11 7.343l1.657-1.657a2 2 0 012.828 0l2.829 2.829a2 2 0 010 2.828l-8.486 8.485', [], true)}
                        ${this._renderFileSlot('altsound', 'AltSound (Archive/Files)', '.zip,.7z,.rar,.wav', false, 'pink', 'Alt sound pack → pinmame/altsound/', 'M15.536 8.464a5 5 0 010 7.072m2.828-9.9a9 9 0 010 12.728M5.586 15H4a1 1 0 01-1-1v-4a1 1 0 011-1h1.586l4.707-4.707A1 1 0 0112 5.586v12.828a1 1 0 01-1.707.707L5.586 15z', [], true)}
                        ${this._renderFileSlot('music', 'Music (Archive/Files)', '.zip,.7z,.rar,.mp3,.ogg,.wav,.flac,.m4a', false, 'cyan', 'Music arc → extracted to music/', 'M9 18V5l12-2v13M9 18a3 3 0 11-6 0 3 3 0 016 0zm12-2a3 3 0 11-6 0 3 3 0 016 0z', [], true)}
                    </div>
                </div>

                <!-- Import Options -->
                <div class="file-slot" id="group-scrape-media" style="cursor: pointer;" onclick="document.getElementById('import-scrape-media').click()">
                    <div class="file-slot-header">
                        <div class="file-slot-icon blue">
                            <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><circle cx="11" cy="11" r="8"/><line x1="21" y1="21" x2="16.65" y2="16.65"/></svg>
                        </div>
                        <div class="file-slot-info">
                            <div class="file-slot-label" style="display: flex; align-items: center; gap: 10px;">
                                <input type="checkbox" id="import-scrape-media" checked style="width: 16px; height: 16px; accent-color: var(--accent-blue); cursor: pointer;" onclick="event.stopPropagation()">
                                Auto-scrape media on import
                            </div>
                            <div class="file-slot-desc">Fetches media files and metadata for Emulation Station DE from VPMediaDB and ScreenScraper when adding the table.</div>
                        </div>
                    </div>
                </div>
                <div style="display: flex; gap: var(--space-md); align-items: center; margin-top: var(--space-md);">
                    <button class="btn btn-primary btn-lg" id="btn-do-import" disabled>
                        <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M21 15v4a2 2 0 01-2 2H5a2 2 0 01-2-2v-4"/><polyline points="17 8 12 3 7 8"/><line x1="12" y1="3" x2="12" y2="15"/></svg>
                        Add New Table
                    </button>
                    <button class="btn btn-secondary" id="btn-reset-import">
                        <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M2.5 2v6h6M21.5 22v-6h-6"/><path d="M22 11.5A10 10 0 003.2 7.2M2 12.5a10 10 0 0018.8 4.2"/></svg>
                        Reset
                    </button>
                    <div id="import-status" style="font-size: 0.85rem; color: var(--text-muted);"></div>
                </div>
                <div id="import-spike-panel"></div>

                <!-- Progress overlay -->
                <div id="import-overlay" class="import-overlay" style="display: none;">
                    <div id="import-progress-root"></div>
                </div>
            </div>
        `;

        this._resetState();
        this._bindEvents();
        this._maybeReattach('import');
    },

    _renderFileSlot(id, label, accept, required, color, description, iconPath, existingFiles = [], multiple = false) {
        const reqBadge = required ? `<span class="slot-badge required" id="badge-${id}">Required</span>` : `<span class="slot-badge optional" id="badge-${id}">Optional</span>`;

        let existingHtml = '';
        if (existingFiles && existingFiles.length > 0) {
            existingHtml = `
                <div class="existing-files-list">
                    ${existingFiles.map(file => {
                const relPath = this._getRelPathForSlot(id, file);
                const isDeleted = this._state.deletedFiles.includes(relPath);
                return `
                            <div class="existing-file-tag ${isDeleted ? 'to-delete' : ''}" data-rel-path="${relPath}" data-slot="${id}">
                                <span>${file}</span>
                                <button class="btn-remove-existing" title="${isDeleted ? 'Undo delete' : 'Mark for deletion'}">
                                    <svg width="10" height="10" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="3"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg>
                                </button>
                            </div>
                        `;
            }).join('')}
                </div>
            `;
        }

        return `
            <div class="file-slot file-slot-${color}" id="slot-${id}" data-accept="${accept}" data-slot-id="${id}">
                <div class="file-slot-header">
                    <div class="file-slot-icon ${color}">
                        <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="${iconPath}"/></svg>
                    </div>
                    <div class="file-slot-info">
                        <div class="file-slot-label">${label} ${reqBadge}</div>
                        <div class="file-slot-desc" id="desc-${id}">${description}</div>
                        ${existingHtml}
                    </div>
                </div>
                <button class="slot-clear-btn" id="clear-${id}" style="display: none;" title="Remove file">✕</button>
                <div class="file-slot-control">
                    <label class="file-slot-btn" for="file-${id}">
                        <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M21 15v4a2 2 0 01-2 2H5a2 2 0 01-2-2v-4"/><polyline points="17 8 12 3 7 8"/><line x1="12" y1="3" x2="12" y2="15"/></svg>
                        Choose File
                    </label>
                    <input type="file" id="file-${id}" accept="${accept}" style="display: none;" data-slot="${id}" ${multiple ? 'multiple' : ''}>
                    <span class="file-slot-drop-hint" id="drop-hint-${id}">or drop ${multiple ? 'files' : 'file'} here</span>
                    <div class="file-slot-status" id="status-${id}">No file selected</div>
                </div>
            </div>
        `;
    },

    _getRelPathForSlot(slotId, filename) {
        if (slotId === 'vpx' || slotId === 'b2s' || slotId === 'vbs' || slotId === 'ini') return filename;
        if (slotId === 'rom') return `pinmame/roms/${filename}`;
        if (slotId === 'puppack') return `pupvideos/${filename}`;
        if (slotId === 'music') return `music/${filename}`;
        if (slotId === 'altsound') return `pinmame/altsound/${filename}`;
        if (slotId === 'altcolor') return `pinmame/altcolor/${filename}`;
        return filename;
    },

    _resetState() {
        this._state = {
            vpxFile: null, b2sFile: null, romFiles: [],
            puppackFile: [], flexdmdFile: [], musicFile: [], altsoundFile: [], altcolorFile: [], nvramFiles: [],
            vbsFile: null, iniFile: null,
            vpsId: '', vpsType: '', vpsVersion: '', vpsTableUrl: '', ipdbId: '',
            deletedFiles: [],
            spikeExpected: null, spikeSetInfo: null, spikeIndex: [],
        };
        ['vpx', 'b2s', 'rom', 'puppack', 'flexdmd', 'music', 'altsound', 'altcolor', 'nvram', 'vbs', 'ini'].forEach(id => {
            const status = document.getElementById(`status-${id}`);
            const slot = document.getElementById(`slot-${id}`);
            const hint = document.getElementById(`drop-hint-${id}`);
            if (status) { status.textContent = 'No file selected'; status.classList.remove('has-file'); }
            if (slot) slot.classList.remove('has-file');
            if (hint) hint.style.display = '';
            const input = document.getElementById(`file-${id}`);
            if (input) input.value = '';
        });
        const nameEl = document.getElementById('import-table-name');
        const mfgEl = document.getElementById('import-manufacturer');
        const yearEl = document.getElementById('import-year');
        if (nameEl) nameEl.value = '';
        if (mfgEl) mfgEl.value = '';
        if (yearEl) yearEl.value = '';
        const romBadge = document.getElementById('badge-rom');
        if (romBadge) {
            romBadge.textContent = 'Optional';
            romBadge.className = 'slot-badge optional';
        }
        this._clearVpsMatch();
        this._updateFolderPreview();
        this._updateImportButton();
    },

    /* ── VPS Search ───────────────────────────────────── */

    async _searchVps(query) {
        if (!query || query.length < 2) {
            this._hideSearchResults();
            return;
        }
        try {
            const data = await apiFetch(`/api/vps/search?q=${encodeURIComponent(query)}&limit=8`);
            this._showSearchResults(data.results || []);
        } catch (e) {
            this._hideSearchResults();
        }
    },

    _getOrCreateDropdown() {
        let box = document.getElementById('vps-search-results');
        if (!box) {
            box = document.createElement('div');
            box.id = 'vps-search-results';
            box.className = 'vps-search-results';
            box.style.display = 'none';
            document.body.appendChild(box);
        }
        return box;
    },

    _positionDropdown() {
        const input = document.getElementById('import-table-name');
        const box = this._getOrCreateDropdown();
        if (!input || !box) return;
        const rect = input.getBoundingClientRect();
        box.style.position = 'fixed';
        box.style.top = (rect.bottom + 4) + 'px';
        box.style.left = rect.left + 'px';
        box.style.width = rect.width + 'px';
    },

    _showSearchResults(results) {
        const box = this._getOrCreateDropdown();
        this._positionDropdown();

        if (!results.length) {
            box.innerHTML = '<div class="vps-result-empty">No matches in VPS database</div>';
            box.style.display = 'block';
            return;
        }
        box.innerHTML = results.map(r => `
            <div class="vps-result-item" data-vps='${JSON.stringify(r).replace(/'/g, "&#39;")}'>
                <div class="vps-result-name">${this._esc(r.name)}</div>
                <div class="vps-result-meta">
                    ${r.manufacturer ? `<span>${this._esc(r.manufacturer)}</span>` : ''}
                    ${r.year ? `<span>${r.year}</span>` : ''}
                    ${r.type ? `<span class="vps-result-type">${r.type}</span>` : ''}
                </div>
            </div>
        `).join('');
        box.style.display = 'block';

        // Bind click handlers
        box.querySelectorAll('.vps-result-item').forEach(item => {
            item.addEventListener('click', () => {
                const vps = JSON.parse(item.dataset.vps);
                this._selectVpsResult(vps);
            });
        });
    },

    _hideSearchResults() {
        const box = document.getElementById('vps-search-results');
        if (box) box.style.display = 'none';
    },

    _selectVpsResult(vps) {
        console.log('DEBUG: VPS Result Selected:', vps);
        // Fill in fields
        document.getElementById('import-table-name').value = vps.name || '';
        document.getElementById('import-manufacturer').value = vps.manufacturer || '';
        document.getElementById('import-year').value = vps.year || '';

        // Store VPS match
        this._state.vpsId = vps.vps_id || '';
        this._state.vpsType = vps.type || '';
        this._state.vpsVersion = vps.version || '';
        this._state.vpsTableUrl = vps.table_url || '';
        this._state.ipdbId = vps.ipdb_id || '';

        // Show match banner
        this._showVpsMatchBanner(vps);

        // Update VPX table file guidance
        if (vps.vpx_tables && vps.vpx_tables.length > 0) {
            this._updateVpxGuidance(vps.vpx_tables);
        }

        // Update ROM description if we have ROM info from VPS
        if (vps.roms && vps.roms.length > 0) {
            this._updateRomGuidance(vps.roms);
        }

        // Update AltColor description if we have info from VPS
        if (vps.altcolors && vps.altcolors.length > 0) {
            this._updateAltcolorGuidance(vps.altcolors);
        }

        // Update B2S guidance
        if (vps.b2s && vps.b2s.length > 0) {
            this._updateB2sGuidance(vps.b2s);
        }
        // Update AltSound guidance
        if (vps.altsound && vps.altsound.length > 0) {
            this._updateAltSoundGuidance(vps.altsound);
        }
        // Update PUP Pack guidance
        if (vps.puppack && vps.puppack.length > 0) {
            this._updatePupPackGuidance(vps.puppack);
        }
        // Update Music guidance
        if (vps.music && vps.music.length > 0) {
            this._updateMusicGuidance(vps.music);
        }

        // Update preview and button
        this._hideSearchResults();
        this._updateFolderPreview();
        this._updateImportButton();

        // If a VPX is already uploaded, re-analyze it with the new VPS ID to find NVRAMs and ROMs
        if (this._state.vpxFile) {
            this._reanalyzeVpx(this._state.vpxFile);
        }
    },

    _showVpsMatchBanner(vps) {
        const banner = document.getElementById('vps-match-banner');
        banner.innerHTML = `
            <div class="vps-match-info">
                <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M22 11.08V12a10 10 0 11-5.93-9.14"/><polyline points="22 4 12 14.01 9 11.01"/></svg>
                <span>Matched to VPS: <strong>${this._esc(vps.name)}</strong></span>
                ${vps.manufacturer ? `<span style="color: var(--text-muted);">· ${this._esc(vps.manufacturer)}</span>` : ''}
                ${vps.year ? `<span style="color: var(--text-muted);">· ${vps.year}</span>` : ''}
                ${vps.type ? `<span class="badge badge-info" style="margin-left: 6px;">${vps.type}</span>` : ''}
                <a href="https://virtualpinballspreadsheet.github.io/?game=${encodeURIComponent(vps.vps_id)}&f=vpx" target="_blank" rel="noopener" class="vps-match-link" title="Open in VPS Database">
                    <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M18 13v6a2 2 0 01-2 2H5a2 2 0 01-2-2V8a2 2 0 012-2h6"/><polyline points="15 3 21 3 21 9"/><line x1="10" y1="14" x2="21" y2="3"/></svg>
                    View on VPS
                </a>
            </div>
            <button class="vps-match-clear" id="btn-clear-vps" title="Clear VPS match">✕</button>
        `;
        banner.style.display = 'flex';

        document.getElementById('btn-clear-vps').onclick = () => this._clearVpsMatch();
    },

    _clearVpsMatch() {
        this._state.vpsId = '';
        this._state.vpsType = '';
        const banner = document.getElementById('vps-match-banner');
        if (banner) { banner.style.display = 'none'; banner.innerHTML = ''; }

        // Reset ROM guidance and badge if NO VPX is currently uploaded
        if (!this._state.vpxFile) {
            this._updateRomGuidance([]);
            this._updateAltcolorGuidance([]);
            this._updateVpxGuidance([]);
            this._updateB2sGuidance([]);
            this._updateAltSoundGuidance([]);
            this._updatePupPackGuidance([]);
            this._updateMusicGuidance([]);
        }
    },

    _esc(str) {
        const d = document.createElement('div');
        d.textContent = str || '';
        return d.innerHTML;
    },

    /* ── Folder Preview & Import Button ──────────────── */

    _updateFolderPreview() {
        const name = document.getElementById('import-table-name')?.value?.trim() || '';
        const mfg = document.getElementById('import-manufacturer')?.value?.trim() || '';
        const year = document.getElementById('import-year')?.value?.trim() || '';
        const preview = document.getElementById('import-folder-preview');
        if (!preview) return;

        if (!name) {
            preview.textContent = '—';
        } else if (mfg && year) {
            preview.textContent = `${name} (${mfg} ${year})/`;
        } else if (mfg) {
            preview.textContent = `${name} (${mfg})/`;
        } else if (year) {
            preview.textContent = `${name} (${year})/`;
        } else {
            preview.textContent = `${name}/`;
        }
    },

    _updateImportButton() {
        const btn = document.getElementById('btn-do-import');
        if (!btn) return;
        const name = document.getElementById('import-table-name')?.value?.trim();
        const hasVpx = this._state.vpxFile !== null;
        btn.disabled = !(name && hasVpx);
    },

    /* ── File Slot Helpers ───────────────────────────── */

    async _setSlotFile(slotId, fileOrList) {
        const slotMap = {
            vpx: 'vpxFile', b2s: 'b2sFile', rom: 'romFiles',
            puppack: 'puppackFile', flexdmd: 'flexdmdFile', music: 'musicFile',
            altsound: 'altsoundFile', altcolor: 'altcolorFile', nvram: 'nvramFiles',
            vbs: 'vbsFile', ini: 'iniFile'
        };
        const stateKey = slotMap[slotId];
        if (!stateKey) return;

        const status = document.getElementById(`status-${slotId}`);
        const slot = document.getElementById(`slot-${slotId}`);
        const hint = document.getElementById(`drop-hint-${slotId}`);
        const clearBtn = document.getElementById(`clear-${slotId}`);

        if (fileOrList) {
            if (clearBtn) clearBtn.style.display = 'flex';

            const isMultipleSlot = ['rom', 'nvram', 'puppack', 'flexdmd', 'music', 'altsound', 'altcolor'].includes(slotId);

            if (isMultipleSlot) {
                // Handle multiple files
                const files = fileOrList instanceof FileList ? Array.from(fileOrList) : (Array.isArray(fileOrList) ? fileOrList : [fileOrList]);
                this._state[stateKey] = files;
                const count = files.length;

                if (count > 0) {
                    if (count === 1) {
                        const sizeMB = (files[0].size / (1024 * 1024)).toFixed(1);
                        status.innerHTML = `<span class="file-slot-check">✓</span> ${files[0].name} <span style="color: var(--text-muted);">(${sizeMB} MB)</span>`;
                    } else {
                        const totalSize = files.reduce((acc, f) => acc + f.size, 0);
                        const sizeMB = (totalSize / (1024 * 1024)).toFixed(1);
                        status.innerHTML = `<span class="file-slot-check">✓</span> ${count} files selected <span style="color: var(--text-muted);">(${sizeMB} MB total)</span>`;
                    }
                    status.classList.add('has-file');
                    slot.classList.add('has-file');
                    if (hint) hint.style.display = 'none';
                }
            } else {
                // Single file slots
                const file = fileOrList instanceof FileList ? fileOrList[0] : fileOrList;
                this._state[stateKey] = file;
                const sizeMB = (file.size / (1024 * 1024)).toFixed(1);
                status.innerHTML = `<span class="file-slot-check">✓</span> ${file.name} <span style="color: var(--text-muted);">(${sizeMB} MB)</span>`;
                status.classList.add('has-file');
                slot.classList.add('has-file');
                if (hint) hint.style.display = 'none';
                if (slotId === 'vpx') {
                    this._reanalyzeVpx(file);
                }
            }
        } else {
            if (clearBtn) clearBtn.style.display = 'none';
            if (['rom', 'nvram', 'puppack', 'flexdmd', 'music', 'altsound', 'altcolor'].includes(slotId)) {
                this._state[stateKey] = [];
            } else {
                this._state[stateKey] = null;
            }

            status.textContent = 'No file selected';
            status.classList.remove('has-file');
            slot.classList.remove('has-file');
            if (hint) hint.style.display = '';
        }
        if (slotId === 'rom') this._updateRomMatchIndicator();
        this._updateImportButton();
    },

    async _reanalyzeVpx(file) {
        const romDesc = document.getElementById('desc-rom');
        if (romDesc) {
            romDesc.innerHTML = 'Analyzing table for required ROMs...';
        }
        console.info('VPIN-MANAGER: Starting VPX parsing for', file.name, 'VPS:', this._state.vpsId);
        try {
            const formData = new FormData();
            formData.append('vpx_file', file);
            if (this._state.vpsId) {
                formData.append('vps_id', this._state.vpsId);
            }
            const data = await apiFetch('/api/upload/parse-vpx', {
                method: 'POST',
                body: formData
            });
            console.info('VPIN-MANAGER: VPX Parse Response:', data);

            if (data.success) {
                // Context for the ROM slot: what set this table needs, and the
                // known sets used to check dropped files locally. Silent —
                // no UI of its own beyond the ROM guidance/match line below.
                this._state.spikeExpected = data.spike_expected || null;
                this._state.spikeSetInfo = null;
                this._state.spikeIndex = Array.isArray(data.spike_index) ? data.spike_index : [];
                if (data.roms && data.roms.length > 0) {
                    this._updateRomGuidance(data.roms);
                } else {
                    this._updateRomGuidance([]);
                }
                this._updateRomMatchIndicator();

                if (data.altcolors && data.altcolors.length > 0) {
                    this._updateAltcolorGuidance(data.altcolors);
                } else if (!this._state.vpsId) {
                    this._updateAltcolorGuidance([]);
                }

                if (data.nvram && data.nvram.length > 0) {
                    this._autoPopulateNvram(data.nvram);
                }

                if (data.patch_info && data.patch_info.patch_url) {
                    this._showVbsAutoPatch(data.patch_info.patch_url);
                }

                // NEW: Refresh all other VPS guidance if we have a vpsId
                if (this._state.vpsId) {
                    fetch(`/api/vps/${this._state.vpsId}`)
                        .then(res => res.json())
                        .then(vps => {
                            if (vps.vpx_tables) this._updateVpxGuidance(vps.vpx_tables);
                            if (vps.b2s) this._updateB2sGuidance(vps.b2s);
                            if (vps.altsound) this._updateAltSoundGuidance(vps.altsound);
                            if (vps.puppack) this._updatePupPackGuidance(vps.puppack);
                            if (vps.music) this._updateMusicGuidance(vps.music);
                        }).catch(() => { });
                }
            }
        } catch (err) {
            console.error('VPIN-MANAGER: VPX Parse Error:', err);
            if (romDesc) romDesc.innerHTML = 'ROM zip file(s) → pinmame/roms/';
        }
    },

    _updateVpxGuidance(tables) {
        const el = document.getElementById('desc-vpx');
        if (!tables || tables.length === 0) {
            if (el) el.innerHTML = 'The Visual Pinball X table file';
            return;
        }
        if (el) {
            const html = tables.map(t => {
                const label = t.author || t.version || 'Table File';
                return t.url
                    ? `<a href="${t.url}" target="_blank" rel="noopener" class="rom-link" title="Download VPX from VPS">${this._esc(label)}</a>`
                    : `<span>${this._esc(label)}</span>`;
            }).join(', ');
            el.innerHTML = `Available VPX files: <strong>${html}</strong>`;
        }
    },

    _updateRomGuidance(roms) {
        const romDesc = document.getElementById('desc-rom');
        const romBadge = document.getElementById('badge-rom');

        // Tables that run through a built set: the ROM slot expects that
        // set's zip, or the game software package it is built from.
        const spikeExpected = this._state.spikeExpected;
        if (spikeExpected && spikeExpected.set) {
            if (romDesc) {
                const sys = spikeExpected.system;
                const imgName = spikeExpected.image_display ? ` <strong>${this._esc(spikeExpected.image_display)}</strong>` : '';
                let altDesc;
                if (sys === 'cgc') {
                    altDesc = `Chicago Gaming game software${imgName}`;
                } else if (sys === 'pedretti') {
                    altDesc = `Pedretti game software (.code / .img)${imgName}`;
                } else if (sys === 'spike1') {
                    altDesc = `Stern Spike 1 game code (.spk / .iso)${imgName}`;
                } else {
                    altDesc = `the Stern SD-card image${imgName || ' (.sdcard.raw.zip)'}`;
                }
                romDesc.innerHTML = `Expected ROMs: <strong>${this._esc(spikeExpected.set)}.zip</strong> or ${altDesc}`;
            }
            if (romBadge) {
                romBadge.textContent = 'Required';
                romBadge.className = 'slot-badge required';
            }
            this._syncRomSpikeExtra(this._state.spikeSetInfo || this._state.spikeExpected);
            return;
        }

        if (!roms || roms.length === 0) {
            if (romBadge) {
                romBadge.textContent = 'Optional';
                romBadge.className = 'slot-badge optional';
            }
            if (romDesc) romDesc.innerHTML = 'ROM .zip or VPMU game software → pinmame/roms/';
            this._syncRomSpikeExtra(this._state.spikeSetInfo || this._state.spikeExpected);
            return;
        }

        // If we already have some ROMs with URLs in the description, preserve them
        // This prevents re-analysis (which only finds names) from wiping out VPS-provided download links
        const existingLinks = {};
        if (romDesc && romDesc.innerHTML.includes('rom-link')) {
            const links = romDesc.querySelectorAll('.rom-link');
            links.forEach(l => {
                existingLinks[l.textContent.trim().toLowerCase()] = l.href;
            });
        }

        if (romDesc) {
            const romHtml = roms.map(r => {
                const ver = typeof r === 'string' ? r : r.version;
                let url = typeof r === 'string' ? '' : (r.url || '');

                // Fallback to existing link if we have one for this version
                if (!url && existingLinks[ver.toLowerCase()]) {
                    url = existingLinks[ver.toLowerCase()];
                }

                if (url) {
                    return `<a href="${url}" target="_blank" rel="noopener" class="rom-link" title="Download ROM from VPS">${this._esc(ver)}</a>`;
                }
                return `<span>${this._esc(ver)}</span>`;
            }).join(', ');
            romDesc.innerHTML = `Expected ROMs: <strong>${romHtml}</strong>`;
        }

        if (romBadge) {
            romBadge.textContent = 'Required';
            romBadge.className = 'slot-badge required';
        }
        this._syncRomSpikeExtra(this._state.spikeSetInfo || this._state.spikeExpected);
    },

    _syncRomSpikeExtra(info) {
        const slot = document.getElementById('slot-rom');
        if (!slot) return;
        let container = document.getElementById('rom-spike-extra');
        if (!container) {
            container = document.createElement('div');
            container.id = 'rom-spike-extra';
            slot.appendChild(container);
        }
        const existingKeyEl = document.getElementById('rom-spike-key');
        const prevKey = existingKeyEl ? existingKeyEl.value : '';
        const parts = [];
        if (info && info.key_required) {
            const isPassphraseKey = (info.family === 'spooky' && info.input_kind === 'pkg') || info.input_kind === 'fun';
            parts.push(`
                <div class="input-group" style="margin-top: var(--space-sm);">
                    <label class="input-label" for="rom-spike-key">${isPassphraseKey ? 'Game software passphrase' : 'Game software key'}</label>
                    <input type="password" class="input-field" id="rom-spike-key" autocomplete="off" placeholder="${isPassphraseKey ? "Type or paste the passphrase for this set's game software" : "Type or paste the key for this set's game software"}">
                    <div style="margin-top: 4px; font-size: 0.78rem; color: var(--text-muted);">${isPassphraseKey ? "This set's game software is encrypted. Type or paste its passphrase: it is typed as it is, every letter, digit and sign counts, and capitals too. It is used for this build only and is never saved." : "This set's game software is encrypted. Type or paste its key: the key is 32 characters, or the same key as 64 hex digits (0-9, a-f). It is used for this build only and is never saved."}</div>
                </div>
            `);
        }
        if (info && (info.family === 'spooky' || info.family === 'american_pinball' || info.family === 'dutch_pinball' || info.family === 'barrels_of_fun' || info.family === 'pinball_brothers') && info.playable_here === false) {
            parts.push(`
                <div style="margin-top: var(--space-sm); font-size: 0.82rem; color: var(--text-muted); line-height: 1.45;">
                    This set builds now, and it will play when VPMU support for this platform ships.
                </div>
            `);
        }
        container.innerHTML = parts.join('');
        if (prevKey && info && info.key_required) {
            const nextKeyEl = document.getElementById('rom-spike-key');
            if (nextKeyEl) nextKeyEl.value = prevKey;
        }
    },

    _updateAltcolorGuidance(altcolors) {
        const altDesc = document.getElementById('desc-altcolor');

        if (!altcolors || altcolors.length === 0) {
            if (altDesc) altDesc.innerHTML = 'Serum or color files → pinmame/altcolor/';
            return;
        }

        if (altDesc) {
            const altHtml = altcolors.map(c => {
                const name = c.fileName || c.version || 'Color File';
                const type = c.type ? `(${c.type})` : '';
                const url = c.url || '';

                if (url) {
                    return `<a href="${url}" target="_blank" rel="noopener" class="rom-link" title="Download AltColor from VPS">${this._esc(name)} ${this._esc(type)}</a>`;
                }
                return `<span>${this._esc(name)} ${this._esc(type)}</span>`;
            }).join(', ');
            altDesc.innerHTML = `Identified AltColor files: <strong>${altHtml}</strong>`;
        }
    },

    _updateB2sGuidance(b2s) {
        const el = document.getElementById('desc-b2s');
        if (!b2s || b2s.length === 0) {
            if (el) el.innerHTML = 'Direct B2S backglass file';
            return;
        }
        if (el) {
            const html = b2s.map(f => {
                const label = f.author || f.version || 'Backglass';
                return f.url
                    ? `<a href="${f.url}" target="_blank" rel="noopener" class="rom-link" title="Download B2S from VPS">${this._esc(label)}</a>`
                    : `<span>${this._esc(label)}</span>`;
            }).join(', ');
            el.innerHTML = `Available B2S files: <strong>${html}</strong>`;
        }
    },

    _updateAltSoundGuidance(altsound) {
        const el = document.getElementById('desc-altsound');
        if (!altsound || altsound.length === 0) {
            if (el) el.innerHTML = 'Alt sound pack → pinmame/altsound/';
            return;
        }
        if (el) {
            const html = altsound.map(f => {
                const label = f.author || f.version || 'AltSound';
                return f.url
                    ? `<a href="${f.url}" target="_blank" rel="noopener" class="rom-link" title="Download AltSound from VPS">${this._esc(label)}</a>`
                    : `<span>${this._esc(label)}</span>`;
            }).join(', ');
            el.innerHTML = `Identified AltSound packs: <strong>${html}</strong>`;
        }
    },

    _updatePupPackGuidance(puppack) {
        const el = document.getElementById('desc-puppack');
        if (!puppack || puppack.length === 0) {
            if (el) el.innerHTML = 'PuP-Pack arc → extracted to pupvideos/';
            return;
        }
        if (el) {
            const html = puppack.map(f => {
                const label = f.author || f.version || 'PUP Pack';
                return f.url
                    ? `<a href="${f.url}" target="_blank" rel="noopener" class="rom-link" title="Download PUP Pack from VPS">${this._esc(label)}</a>`
                    : `<span>${this._esc(label)}</span>`;
            }).join(', ');
            el.innerHTML = `Available PUP Packs: <strong>${html}</strong>`;
        }
    },

    _updateMusicGuidance(music) {
        const el = document.getElementById('desc-music');
        if (!music || music.length === 0) {
            if (el) el.innerHTML = 'Music arc → extracted to music/';
            return;
        }
        if (el) {
            const html = music.map(f => {
                const label = f.author || f.version || 'Music Pack';
                return f.url
                    ? `<a href="${f.url}" target="_blank" rel="noopener" class="rom-link" title="Download Music from VPS">${this._esc(label)}</a>`
                    : `<span>${this._esc(label)}</span>`;
            }).join(', ');
            el.innerHTML = `Available music files: <strong>${html}</strong>`;
        }
    },

    _updateNvramGuidance(nvramList) {
        const el = document.getElementById('desc-nvram');
        if (!nvramList || nvramList.length === 0) {
            if (el) el.innerHTML = 'NVRAM file(s) → pinmame/nvram/';
            return;
        }
        if (el) {
            const html = nvramList.map(n => {
                return `
                    <button class="btn-import-nvram-action" data-nvram="${this._esc(n)}">
                        <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="3"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="17 8 12 3 7 8"/><line x1="12" y1="3" x2="12" y2="15"/></svg>
                        Import: ${this._esc(n)}
                    </button>`;
            }).join(' ');
            el.innerHTML = `<div style="margin-top: 8px; display: flex; flex-wrap: wrap; gap: 8px;">${html}</div>`;

            // Add listeners to these new buttons
            el.querySelectorAll('.btn-import-nvram-action').forEach(btn => {
                btn.onclick = async (e) => {
                    e.preventDefault();
                    const nvName = btn.getAttribute('data-nvram');
                    await this._importNvram(nvName);
                };
            });
        }
    },

    async _importNvram(name) {
        const url = `/api/upload/import-nvram?name=${encodeURIComponent(name)}`;
        try {
            const res = await fetch(url);
            if (!res.ok) throw new Error("HTTP " + res.status);
            const blob = await res.blob();
            const file = new File([blob], name, { type: 'application/octet-stream' });
            this._setSlotFile('nvram', file);
            Toast.success(`NVRAM ${name} imported from master repository!`);
        } catch (err) {
            console.error("NVRAM import failed:", err);
            Toast.error("Failed to import NVRAM.");
        }
    },

    _clearSlot(slotId) {
        console.log('DEBUG: Clearing slot:', slotId);
        const input = document.getElementById(`file-${slotId}`);
        if (input) input.value = '';
        this._setSlotFile(slotId, null);

        // If VPX is cleared, also clear the ROM detection text and reset badge
        if (slotId === 'vpx') {
            this._updateRomGuidance([]);
            this._updateAltcolorGuidance([]);
            this._updateVpxGuidance([]);
            this._updateB2sGuidance([]);
            this._updateAltSoundGuidance([]);
            this._updatePupPackGuidance([]);
            this._updateMusicGuidance([]);
            const hints = document.querySelectorAll('.vbs-patch-hint');
            hints.forEach(h => h.remove());
            console.info('VPIN-MANAGER: VPX cleared, resetting all slot guidance and hints.');
        }
    },

    _showVbsAutoPatch(url) {
        if (this._state.vbsFile) return; // Don't override user's manual VBS

        const slotId = 'vbs';
        const status = document.getElementById(`status-${slotId}`);
        const slot = document.getElementById(`slot-${slotId}`);
        const hint = document.getElementById(`drop-hint-${slotId}`);

        // Hide normal text, show banner
        if (hint) hint.style.display = 'none';

        const banner = document.createElement('div');
        banner.className = 'vbs-patch-hint';
        banner.style.width = '100%';
        banner.innerHTML = `
            <div style="display: flex; align-items: center; justify-content: space-between; width: 100%; border: 1px dashed var(--accent-amber); padding: var(--space-md); border-radius: var(--radius-md); background: rgba(245, 158, 11, 0.05);">
                <span style="font-size: 0.9rem;"><span style="color: var(--accent-amber); font-weight: 700;">⚠ VBS Patch File Available</span><br/><span style="color: var(--text-muted); font-size: 0.8rem;">This is necessary for proper operation.</span></span>
                <button id="btn-auto-patch" class="btn btn-sm" style="background: var(--accent-amber); color: #000; padding: 6px 12px; font-weight: 600;">Import Patched File</button>
            </div>
        `;

        status.innerHTML = '';
        status.appendChild(banner);
        status.classList.add('has-file');

        const btn = document.getElementById('btn-auto-patch');
        btn.onclick = async (e) => {
            e.preventDefault();
            e.stopPropagation();
            btn.innerHTML = `<div class="spinner" style="width: 14px; height: 14px; display: inline-block;"></div> Fetching...`;
            btn.disabled = true;
            try {
                const res = await fetch(url);
                if (!res.ok) throw new Error("HTTP " + res.status);
                const blob = await res.blob();
                const filename = url.split('/').pop() || 'patched.vbs';
                const file = new File([blob], filename, { type: 'text/vbscript' });
                this._setSlotFile('vbs', file);
                Toast.success("Patched VBS automatically attached!");
            } catch (err) {
                console.error("Auto patch failed:", err);
                Toast.error("Failed to fetch patch file.");
                btn.innerHTML = 'Import Patched File';
                btn.disabled = false;
            }
        };
    },

    _autoPopulateNvram(matchedFiles) {
        if (!matchedFiles || matchedFiles.length === 0) return;

        const slotId = 'nvram';
        const fileNames = matchedFiles.join(', ');
        const status = document.getElementById(`status-${slotId}`);
        const slot = document.getElementById(`slot-${slotId}`);
        const hint = document.getElementById(`drop-hint-${slotId}`);
        const clearBtn = document.getElementById(`clear-${slotId}`);

        this._state.nvramFiles = matchedFiles;

        status.innerHTML = `<span class="file-slot-check">✓</span> Matched from Repository: <strong>${this._esc(fileNames)}</strong>`;
        status.classList.add('has-file');
        slot.classList.add('has-file');
        if (hint) hint.style.display = 'none';
        if (clearBtn) clearBtn.style.display = 'flex';

        this._updateImportButton();
    },

    /* ── Event Binding ───────────────────────────────── */

    _bindEvents() {
        const nameInput = document.getElementById('import-table-name');

        // VPS search on typing (debounced)
        nameInput.addEventListener('input', () => {
            this._updateFolderPreview();
            this._updateImportButton();
            // If user edits after a VPS match, clear the match
            if (this._state.vpsId) {
                this._clearVpsMatch();
            }
            clearTimeout(this._searchTimeout);
            this._searchTimeout = setTimeout(() => {
                this._searchVps(nameInput.value.trim());
            }, 300);
        });

        // Close search results on blur (with delay for click)
        nameInput.addEventListener('blur', () => {
            setTimeout(() => this._hideSearchResults(), 200);
        });

        // Re-open search on focus if there's text
        nameInput.addEventListener('focus', () => {
            if (nameInput.value.trim().length >= 2 && !this._state.vpsId) {
                this._searchVps(nameInput.value.trim());
            }
        });

        // Other info fields
        ['import-manufacturer', 'import-year'].forEach(id => {
            const el = document.getElementById(id);
            if (el) {
                el.addEventListener('input', () => {
                    this._updateFolderPreview();
                    this._updateImportButton();
                });
            }
        });

        // File inputs and Clear buttons
        const slotIds = ['vpx', 'b2s', 'rom', 'puppack', 'flexdmd', 'music', 'altsound', 'altcolor', 'nvram', 'vbs', 'ini'];

        slotIds.forEach(slotId => {
            const input = document.getElementById(`file-${slotId}`);
            const clearBtn = document.getElementById(`clear-${slotId}`);

            if (clearBtn) {
                clearBtn.addEventListener('click', (e) => {
                    e.preventDefault();
                    e.stopPropagation();
                    this._clearSlot(slotId);
                });
            }

            if (!input) return;

            // Only force folder selection for PuP Packs and FlexDMD which are structured directories
            if (['puppack', 'flexdmd'].includes(slotId)) {
                input.setAttribute('webkitdirectory', '');
                input.setAttribute('directory', '');
            }
            input.setAttribute('multiple', '');

            input.addEventListener('change', async (e) => {
                await this._setSlotFile(slotId, e.target.files);
            });
        });

        // Drag-and-drop on each slot
        slotIds.forEach(slotId => {
            const slot = document.getElementById(`slot-${slotId}`);
            if (!slot) return;

            slot.addEventListener('dragover', (e) => { e.preventDefault(); e.stopPropagation(); slot.classList.add('dragover'); });
            slot.addEventListener('dragenter', (e) => { e.preventDefault(); e.stopPropagation(); slot.classList.add('dragover'); });
            slot.addEventListener('dragleave', (e) => { e.preventDefault(); e.stopPropagation(); if (!slot.contains(e.relatedTarget)) slot.classList.remove('dragover'); });

            slot.addEventListener('drop', async (e) => {
                e.preventDefault(); e.stopPropagation(); slot.classList.remove('dragover');
                
                let files = [];
                // Check if it's a folder drop using DataTransferItem API
                if (e.dataTransfer && e.dataTransfer.items && e.dataTransfer.items.length > 0) {
                    const items = e.dataTransfer.items;
                    let isFolderDrop = false;

                    // We only process folder drops for puppack, flexdmd, music, altsound, altcolor
                    if (['puppack', 'flexdmd', 'music', 'altsound', 'altcolor'].includes(slotId)) {
                        for (let i = 0; i < items.length; i++) {
                            const item = items[i].webkitGetAsEntry ? items[i].webkitGetAsEntry() : null;
                            if (item && item.isDirectory) {
                                isFolderDrop = true;
                                break;
                            }
                        }
                    }

                    if (isFolderDrop) {
                        Toast.info("Reading folder contents...");
                        files = await this._traverseFileTree(items);
                    } else {
                        files = e.dataTransfer.files;
                    }
                } else {
                    files = e.dataTransfer?.files;
                }

                if (files && files.length > 0) {
                    await this._setSlotFile(slotId, files);
                }
            });
        });

        // Reset button
        document.getElementById('btn-reset-import').onclick = () => {
            this._resetState();
            Toast.info('Import form reset');
        };

        // Import button
        document.getElementById('btn-do-import').onclick = () => this._doImport();
    },

    /* ── Import Action ───────────────────────────────── */

    /* ═══════════════════════════════════════════════════
       Descriptive progress (Add/Edit Files)
       A progress card with a stage checklist, an honest
       progress bar, heartbeat reassurance, and held
       completion / error states. Server-side work runs as
       jobs (see /api/jobs) that the card polls; file
       transfers are measured locally with XHR.
       ═══════════════════════════════════════════════════ */

    _fmtBytes(n) {
        if (n == null || isNaN(n)) return '';
        const units = ['B', 'KB', 'MB', 'GB'];
        let v = Math.max(0, Number(n));
        let i = 0;
        while (v >= 1024 && i < units.length - 1) { v /= 1024; i++; }
        const text = i === 0 ? String(Math.round(v)) : (Math.round(v * 10) / 10).toString();
        return `${text} ${units[i]}`;
    },

    _fmtClock(totalSeconds) {
        const s = Math.max(0, Math.floor(totalSeconds || 0));
        return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`;
    },

    _fmtEta(seconds) {
        if (!isFinite(seconds) || seconds <= 0) return '';
        if (seconds < 60) return `About ${Math.max(1, Math.round(seconds))} seconds left`;
        return `About ${Math.round(seconds / 60)} minute${Math.round(seconds / 60) === 1 ? '' : 's'} left`;
    },

    _storeJobSession(info) {
        try { sessionStorage.setItem('vpx_active_job', JSON.stringify(info)); } catch (e) { /* ignore */ }
    },

    _clearJobSession() {
        try { sessionStorage.removeItem('vpx_active_job'); } catch (e) { /* ignore */ }
    },

    _readJobSession() {
        try { return JSON.parse(sessionStorage.getItem('vpx_active_job') || 'null'); } catch (e) { return null; }
    },

    _createProgressCard({ title, stages }) {
        const root = document.getElementById('import-progress-root');
        const overlay = document.getElementById('import-overlay');
        const esc = (s) => this._esc(s == null ? '' : String(s));
        const stageList = stages.map(s => ({ key: s.key, label: s.label, state: 'pending', fact: null }));
        root.innerHTML = `
            <div class="progress-card">
                <div class="progress-card-title"><span>${esc(title)}</span><span class="progress-card-elapsed">0:00</span></div>
                <div class="progress-card-activity"></div>
                <div class="progress-bar"><div class="progress-bar-fill"></div></div>
                <div class="progress-card-sub"></div>
                <div class="progress-card-telemetry"></div>
                <div class="progress-card-heartbeat" style="display:none;"></div>
                <div class="progress-stages"></div>
                <button type="button" class="progress-details-toggle" style="display:none;">▸ Details</button>
                <div class="progress-details" style="display:none;"></div>
                <div class="progress-callout" style="display:none;"></div>
                <div class="progress-actions"></div>
            </div>`;
        const q = (sel) => root.querySelector(sel);
        const els = {
            elapsed: q('.progress-card-elapsed'),
            activity: q('.progress-card-activity'),
            bar: q('.progress-bar'),
            fill: q('.progress-bar-fill'),
            sub: q('.progress-card-sub'),
            telemetry: q('.progress-card-telemetry'),
            heartbeat: q('.progress-card-heartbeat'),
            stages: q('.progress-stages'),
            detailsToggle: q('.progress-details-toggle'),
            details: q('.progress-details'),
            callout: q('.progress-callout'),
            actions: q('.progress-actions'),
        };
        const HEARTBEAT = {
            lookup: ['Still searching. Some databases answer slowly.', 'Still searching. Nothing is wrong, this step takes as long as the databases take.'],
            download: ['Still downloading. A slow server can pause between files.', 'Still working. Nothing is wrong, artwork downloads are often the slowest part.'],
            save: ['Still saving. Writing and checking a large table file can take a while.', 'Still going. Large table files take time to write and check.'],
            snapshot: ['Still copying. A table with many files takes a while to back up.', 'Still copying your safety snapshot. Nothing is wrong.'],
            _default: ['Still working on this step.', 'Still going. Nothing is stuck as far as VPX Manager can tell.'],
        };
        const card = {
            startedAt: Date.now(),
            lastUpdateAt: Date.now(),
            terminal: false,
            lostContact: false,
            phaseKey: null,
            _actions: new Map(),
            _details: new Map(),
            _detailsOpen: false,
            _lastJobStamp: null,
        };

        card.elapsedText = () => this._fmtClock((Date.now() - card.startedAt) / 1000);
        card.touch = () => {
            card.lastUpdateAt = Date.now();
            if (!card.lostContact) els.heartbeat.style.display = 'none';
        };
        card.setLostContact = () => {
            card.lostContact = true;
            els.heartbeat.textContent = 'Lost contact with VPX Manager. Retrying...';
            els.heartbeat.classList.add('warning');
            els.heartbeat.style.display = 'block';
        };
        card.clearLostContact = () => {
            if (!card.lostContact) return;
            card.lostContact = false;
            els.heartbeat.classList.remove('warning');
            els.heartbeat.style.display = 'none';
            card.touch();
        };
        card._timer = setInterval(() => {
            els.elapsed.textContent = card.elapsedText();
            if (card.terminal || card.lostContact) return;
            const quiet = (Date.now() - card.lastUpdateAt) / 1000;
            const lines = HEARTBEAT[card.phaseKey] || HEARTBEAT._default;
            if (quiet >= 25) {
                els.heartbeat.textContent = lines[1];
                els.heartbeat.style.display = 'block';
            } else if (quiet >= 10) {
                els.heartbeat.textContent = lines[0];
                els.heartbeat.style.display = 'block';
            } else {
                els.heartbeat.style.display = 'none';
            }
        }, 1000);

        const stageIcon = (state) => {
            if (state === 'done') return '✓';
            if (state === 'active') return '<span class="stage-dot"></span>';
            if (state === 'error') return '✕';
            if (state === 'skipped') return '–';
            return '○';
        };
        card.renderStages = () => {
            els.stages.innerHTML = stageList.map(s => `
                <div class="progress-stage ${s.state}">
                    <span class="stage-icon">${stageIcon(s.state)}</span>
                    <span>${esc(s.label)}</span>
                    ${s.fact ? `<span class="stage-fact">${esc(s.fact)}</span>` : ''}
                </div>`).join('');
        };
        card.setStage = (key, patch) => {
            const stage = stageList.find(s => s.key === key);
            if (!stage) return;
            Object.assign(stage, patch);
            card.renderStages();
            card.touch();
        };
        card.setActivity = (text) => { els.activity.textContent = text || ''; card.touch(); };
        card.setSub = (text) => { els.sub.textContent = text || ''; card.touch(); };
        card.setTelemetry = (text) => { els.telemetry.textContent = text || ''; };
        card.setBar = (mode) => {
            els.bar.classList.remove('progress-bar-indeterminate', 'progress-bar-complete', 'progress-bar-error');
            if (mode.indeterminate) {
                els.fill.style.width = '0%';
                els.bar.classList.add('progress-bar-indeterminate');
            } else if (mode.complete) {
                els.fill.style.width = '100%';
                els.bar.classList.add('progress-bar-complete');
            } else if (mode.error) {
                els.bar.classList.add('progress-bar-error');
            } else {
                els.fill.style.width = `${Math.round(Math.min(1, Math.max(0, mode.fraction || 0)) * 100)}%`;
            }
        };
        card._renderDetails = () => {
            const rows = [...card._details.values()];
            els.detailsToggle.style.display = rows.length ? 'inline-block' : 'none';
            els.details.innerHTML = rows.map(r => `
                <div class="progress-detail-row ${r.status || ''}">
                    <span class="detail-icon">${r.status === 'done' ? '✓' : r.status === 'error' ? '✕' : '…'}</span>
                    <span>${esc(r.name)}</span>
                    ${r.size ? `<span class="detail-size">${esc(r.size)}</span>` : ''}
                </div>`).join('');
            if (card._detailsOpen) els.details.scrollTop = els.details.scrollHeight;
        };
        card.addDetail = (key, row) => { card._details.set(key, { ...row }); card._renderDetails(); };
        card.updateDetail = (key, patch) => {
            const existing = card._details.get(key) || {};
            card._details.set(key, { ...existing, ...patch });
            card._renderDetails();
        };
        els.detailsToggle.addEventListener('click', () => {
            card._detailsOpen = !card._detailsOpen;
            els.details.style.display = card._detailsOpen ? 'block' : 'none';
            els.detailsToggle.textContent = card._detailsOpen ? '▾ Details' : '▸ Details';
            if (card._detailsOpen) els.details.scrollTop = els.details.scrollHeight;
        });
        card._renderActions = () => {
            els.actions.innerHTML = '';
            card._actions.forEach((spec, key) => {
                const btn = document.createElement('button');
                btn.type = 'button';
                btn.className = spec.kind === 'primary' ? 'btn btn-primary' : 'btn btn-secondary';
                if (spec.kind === 'danger') btn.style.borderColor = 'rgba(248, 113, 113, 0.5)';
                btn.textContent = spec.label;
                btn.addEventListener('click', () => spec.onClick && spec.onClick());
                els.actions.appendChild(btn);
            });
        };
        card.setAction = (key, spec) => {
            if (spec) card._actions.set(key, spec); else card._actions.delete(key);
            card._renderActions();
        };
        card.clearActions = () => { card._actions.clear(); card._renderActions(); };

        // Merge a server job payload into the card: stages by key,
        // activity, sub-status, bar and telemetry from its counters.
        card.mergeJob = (job) => {
            if (job.updated_at && job.updated_at !== card._lastJobStamp) {
                card._lastJobStamp = job.updated_at;
                card.touch();
            }
            (job.stages || []).forEach(js => {
                const local = stageList.find(s => s.key === js.key);
                if (local) {
                    local.state = js.state;
                    if (js.fact != null) local.fact = js.fact;
                }
            });
            card.renderStages();
            if (job.phase) card.phaseKey = job.phase;
            if (job.activity) els.activity.textContent = job.activity;
            let sub = job.message || '';
            const d = job.detail;
            if (d && d.item_name) {
                sub = sub ? `${sub} · ${d.item_name}` : d.item_name;
                if (d.item_total) sub += ` (${this._fmtBytes(d.item_loaded || 0)} of ${this._fmtBytes(d.item_total)})`;
            }
            els.sub.textContent = sub;
            if (job.total && job.total > 0) {
                card.setBar({ fraction: (job.current || 0) / job.total });
                els.telemetry.textContent = job.unit === 'bytes'
                    ? `${this._fmtBytes(job.current || 0)} of ${this._fmtBytes(job.total)}`
                    : `${job.current || 0} of ${job.total}`;
            } else {
                card.setBar({ indeterminate: true });
                els.telemetry.textContent = '';
            }
            if (Array.isArray(job.details)) {
                job.details.forEach(row => card._details.set('srv-' + row.name, {
                    name: row.name,
                    status: row.status,
                    size: row.size ? this._fmtBytes(row.size) : '',
                }));
                card._renderDetails();
            }
        };

        card._finish = (kind, { heading, lines, actions }) => {
            card.terminal = true;
            clearInterval(card._timer);
            els.elapsed.textContent = card.elapsedText();
            els.heartbeat.style.display = 'none';
            card.setBar(kind === 'error' ? { error: true } : { complete: true });
            els.activity.textContent = heading;
            els.sub.textContent = '';
            els.telemetry.textContent = '';
            els.callout.className = 'progress-callout' + (kind === 'partial' ? ' partial' : kind === 'complete' ? ' success' : '');
            els.callout.innerHTML = (lines || []).map(l => `<p>${esc(l)}</p>`).join('');
            els.callout.style.display = 'block';
            card.clearActions();
            (actions || []).forEach((spec, i) => card.setAction('final-' + i, spec));
        };
        card.showComplete = ({ heading, lines, partial, actions }) => {
            card._finish(partial ? 'partial' : 'complete', { heading, lines, actions });
        };
        card.showError = ({ message, savedNote, technical, onRetry, onClose }) => {
            card.terminal = true;
            clearInterval(card._timer);
            els.heartbeat.style.display = 'none';
            card.setBar({ error: true });
            els.activity.textContent = 'Something went wrong';
            els.sub.textContent = '';
            els.telemetry.textContent = '';
            els.callout.className = 'progress-callout';
            els.callout.innerHTML = `<p>${esc(message)}</p>` +
                (savedNote ? `<p>${esc(savedNote)}</p>` : '') +
                (technical ? `<button type="button" class="progress-details-toggle" data-tech-toggle>▸ Technical details</button><div class="progress-tech" style="display:none;">${esc(technical)}</div>` : '');
            els.callout.style.display = 'block';
            const techToggle = els.callout.querySelector('[data-tech-toggle]');
            if (techToggle) {
                techToggle.addEventListener('click', () => {
                    const tech = els.callout.querySelector('.progress-tech');
                    const open = tech.style.display !== 'none';
                    tech.style.display = open ? 'none' : 'block';
                    techToggle.textContent = open ? '▸ Technical details' : '▾ Technical details';
                });
            }
            card.clearActions();
            if (onRetry) card.setAction('retry', { label: 'Try again', kind: 'primary', onClick: onRetry });
            card.setAction('close', { label: 'Close', kind: 'secondary', onClick: onClose || (() => card.destroy()) });
        };
        card.showJobError = (job, opts = {}) => {
            if (job) card.mergeJob(job);
            const err = (job && job.error) || {};
            card.showError({
                message: err.message || 'Something went wrong.',
                technical: err.technical || '',
                ...opts,
            });
        };
        card.showLostJobError = (onRetry) => {
            card.showError({
                message: 'VPX Manager lost track of this job, so it cannot report the result.',
                savedNote: 'If the table appears in your library, the work may have finished anyway.',
                technical: 'The progress job was not found on the server. It may have been cleared by a restart.',
                onRetry,
            });
        };
        card.show = () => { overlay.style.display = 'flex'; };
        card.destroy = () => {
            clearInterval(card._timer);
            overlay.style.display = 'none';
            root.innerHTML = '';
        };
        card.renderStages();
        return card;
    },

    // Poll a server job until it reaches a terminal state (or
    // opts.stopWhen accepts it). Returns the last payload, or null
    // when the server no longer knows the job.
    async _pollJob(jobId, card, opts = {}) {
        let failures = 0;
        while (true) {
            await new Promise(r => setTimeout(r, 650));
            let job = null;
            try {
                job = await apiFetch(`/api/jobs/${jobId}`);
                failures = 0;
                card.clearLostContact();
            } catch (e) {
                if (e && e.message === 'Job not found') return null;
                failures++;
                if (failures >= 3) card.setLostContact();
                continue;
            }
            card.mergeJob(job);
            if (opts.onJob) opts.onJob(job);
            if (job.state !== 'running') return job;
            if (opts.stopWhen && opts.stopWhen(job)) return job;
        }
    },

    // Wire the server-driven Cancel / Skip buttons for a job payload.
    _wireJobActions(card, job, jobId) {
        if (job.can_cancel) {
            card.setAction('cancel', {
                label: 'Cancel', kind: 'danger',
                onClick: async () => {
                    card.setAction('cancel', null);
                    card.setSub('Stopping after the current step...');
                    try { await apiFetch(`/api/jobs/${jobId}/cancel`, { method: 'POST' }); } catch (e) { /* ignore */ }
                },
            });
        } else {
            card.setAction('cancel', null);
        }
        if (job.can_skip) {
            card.setAction('skip', {
                label: 'Skip remaining artwork', kind: 'secondary',
                onClick: async () => {
                    card.setAction('skip', null);
                    try { await apiFetch(`/api/jobs/${jobId}/skip`, { method: 'POST' }); } catch (e) { /* ignore */ }
                },
            });
        } else {
            card.setAction('skip', null);
        }
    },

    // After a page refresh, reattach the progress card to a job that
    // is still running on the server (stored in sessionStorage).
    async _maybeReattach(flow) {
        const saved = this._readJobSession();
        if (!saved || saved.flow !== flow || !saved.jobId) return;
        let job = null;
        try { job = await apiFetch(`/api/jobs/${saved.jobId}`); } catch (e) { /* fall through */ }
        if (!job || job.state !== 'running') { this._clearJobSession(); return; }

        if (flow === 'update' && job.phase === 'send') {
            // The files lived in the old page; they cannot be resumed.
            const card = this._createProgressCard({
                title: 'Updating table',
                stages: [...job.stages, { key: 'finish', label: 'Update library' }],
            });
            card.show();
            card.mergeJob(job);
            card.showComplete({
                heading: 'Update interrupted',
                partial: true,
                lines: ['This update was interrupted, for example by a page refresh. Files that were already sent stay in place.'],
                actions: [{
                    label: 'Close', kind: 'primary',
                    onClick: async () => {
                        try { await apiFetch(`/api/jobs/${saved.jobId}/cancel`, { method: 'POST' }); } catch (e) { /* ignore */ }
                        this._clearJobSession();
                        card.destroy();
                    },
                }],
            });
            return;
        }

        const card = this._createProgressCard({
            title: flow === 'import' ? `Importing: ${saved.tableName || 'table'}` : 'Updating table',
            stages: [...job.stages, { key: 'finish', label: 'Update library' }],
        });
        card.show();
        const final = await this._pollJob(saved.jobId, card, {
            onJob: (j) => this._wireJobActions(card, j, saved.jobId),
        });
        this._clearJobSession();
        if (!final) { card.showLostJobError(null); return; }
        if (final.state === 'complete') {
            card.showComplete({
                heading: flow === 'import' ? 'Import complete' : 'Update complete',
                lines: ['The work finished while this page was reloading.'],
                actions: [{ label: 'Done', kind: 'primary', onClick: () => { card.destroy(); window.location.hash = '#tables'; } }],
            });
        } else if (final.state === 'error') {
            card.showJobError(final, {});
        } else {
            card.showComplete({
                heading: 'Stopped',
                partial: true,
                lines: ['The job was stopped before it finished.'],
                actions: [{ label: 'Close', kind: 'primary', onClick: () => card.destroy() }],
            });
        }
    },
    async _doImport() {
        if (!this._state.vpxFile) return;

        const name = document.getElementById('import-table-name').value.trim();
        if (!name) {
            Toast.error('Please enter a table name');
            return;
        }

        const spikePanel = document.getElementById('import-spike-panel');
        if (spikePanel) spikePanel.innerHTML = '';

        const autoScrape = !!document.getElementById('import-scrape-media')?.checked;
        const vpsId = this._state.vpsId || '';

        // Companion files are sent one by one after the table exists,
        // so folder structure is preserved via headers.
        const secondaryFiles = [];
        if (this._state.romFiles && this._state.romFiles.length > 0) {
            this._state.romFiles.forEach(f => secondaryFiles.push({ file: f, type: 'rom' }));
        }
        const pushList = (value, type) => {
            if (!value) return;
            (Array.isArray(value) ? value : [value]).forEach(f => secondaryFiles.push({ file: f, type }));
        };
        pushList(this._state.puppackFile, 'puppack');
        pushList(this._state.flexdmdFile, 'flexdmd');
        pushList(this._state.musicFile, 'music');
        pushList(this._state.altsoundFile, 'altsound');
        pushList(this._state.altcolorFile, 'altcolor');

        const stages = [
            { key: 'send', label: 'Send table file' },
            { key: 'save', label: 'Save table to library' },
            ...(secondaryFiles.length ? [{ key: 'companions', label: 'Send companion files' }] : []),
            ...(autoScrape ? [
                { key: 'lookup', label: 'Look up artwork and details' },
                { key: 'download', label: 'Download artwork and videos' },
            ] : []),
            { key: 'finish', label: 'Update library' },
        ];
        const card = this._createProgressCard({ title: `Importing: ${name}`, stages });
        card.show();
        const session = { cancelled: false, xhr: null };
        card.setAction('cancel', {
            label: 'Cancel', kind: 'danger',
            onClick: () => {
                session.cancelled = true;
                if (session.xhr) session.xhr.abort();
            },
        });

        let tableId = null;
        let spikePipeline = null;

        try {
            // ── Send the main files (progress measured by XHR) ──
            const formData = new FormData();
            formData.append('table_name', name);
            formData.append('manufacturer', document.getElementById('import-manufacturer')?.value?.trim() || '');
            formData.append('year', document.getElementById('import-year')?.value?.trim() || '');
            formData.append('vps_id', vpsId);
            formData.append('table_type', this._state.vpsType || '');
            formData.append('vps_version', this._state.vpsVersion || '');
            formData.append('vps_table_url', this._state.vpsTableUrl || '');
            formData.append('ipdb_id', this._state.ipdbId || '');
            formData.append('vpx_file', this._state.vpxFile);
            formData.append('auto_scrape', autoScrape || false);
            if (this._state.b2sFile) formData.append('directb2s_file', this._state.b2sFile);
            if (this._state.vbsFile) formData.append('vbs_file', this._state.vbsFile);
            if (this._state.iniFile) formData.append('ini_file', this._state.iniFile);
            if (this._state.nvramFiles && this._state.nvramFiles.length > 0) {
                const repoNames = [];
                this._state.nvramFiles.forEach(f => {
                    if (typeof f === 'string') repoNames.push(f);
                    else formData.append('uploaded_nvram_files', f);
                });
                if (repoNames.length > 0) formData.append('nvram_files', repoNames.join(','));
            }

            const mainFiles = [this._state.vpxFile, this._state.b2sFile, this._state.vbsFile, this._state.iniFile]
                .filter(Boolean)
                .concat((this._state.nvramFiles || []).filter(f => typeof f !== 'string'));
            const mainTotal = mainFiles.reduce((sum, f) => sum + (f.size || 0), 0);

            card.phaseKey = 'send';
            card.setStage('send', { state: 'active' });
            card.setActivity('Sending table file');
            card.setSub(`Sending ${this._state.vpxFile.name}`);
            card.setBar({ fraction: 0 });
            card.touch();

            let lastLoaded = 0;
            let lastTime = performance.now();
            let rate = 0;
            const importPromise = window.uploadWithProgress('/api/upload/import-table', formData, {
                onProgress: (e) => {
                    if (!e.total) return;
                    const now = performance.now();
                    const dt = (now - lastTime) / 1000;
                    if (dt >= 0.25) {
                        const instant = (e.loaded - lastLoaded) / dt;
                        rate = rate > 0 ? rate * 0.6 + instant * 0.4 : instant;
                        lastLoaded = e.loaded;
                        lastTime = now;
                    }
                    card.touch();
                    if (e.loaded >= e.total) {
                        // Hand off at once: never sit on a full bar.
                        card.setBar({ indeterminate: true });
                        card.setSub('Finishing the send...');
                        card.setTelemetry('');
                        return;
                    }
                    card.setBar({ fraction: e.loaded / e.total });
                    let telemetry = `${this._fmtBytes(e.loaded)} of ${this._fmtBytes(e.total)}`;
                    if (rate > 0) {
                        telemetry += ` · ${this._fmtBytes(rate)}/s`;
                        const eta = this._fmtEta((e.total - e.loaded) / rate);
                        if (eta) telemetry += ` · ${eta}`;
                    }
                    card.setTelemetry(telemetry);
                },
            });
            session.xhr = importPromise.xhr;
            let data;
            try {
                data = await importPromise;
            } catch (e) {
                if (e.aborted || session.cancelled) { card.destroy(); return; }
                throw e;
            }
            session.xhr = null;
            if (!data || data.success === false || !data.job_id) {
                throw new Error((data && data.error) || 'Import failed');
            }
            card.setStage('send', { state: 'done', fact: this._fmtBytes(mainTotal) });
            this._storeJobSession({ flow: 'import', jobId: data.job_id, phase: 'save', tableName: name });

            // ── The server saves the table (polled job) ──
            card.setAction('cancel', null);
            const importJob = await this._pollJob(data.job_id, card);
            if (!importJob) { card.showLostJobError(() => this._doImport()); return; }
            if (importJob.state === 'error') {
                this._clearJobSession();
                card.showJobError(importJob, {
                    savedNote: 'The import did not finish. If a partial table folder was left behind, remove it from the Tables page before trying again.',
                    onRetry: () => this._doImport(),
                });
                return;
            }
            const result = importJob.result || {};
            tableId = result.id;
            spikePipeline = result.spike_pipeline || null;

            // ── Companion files, one by one ──
            const failedFiles = [];
            let stoppedEarly = false;
            if (secondaryFiles.length > 0) {
                card.setAction('cancel', {
                    label: 'Cancel', kind: 'danger',
                    onClick: () => {
                        session.cancelled = true;
                        if (session.xhr) session.xhr.abort();
                    },
                });
                const totalBytes = secondaryFiles.reduce((sum, x) => sum + (x.file.size || 0), 0);
                card.phaseKey = 'companions';
                card.setStage('companions', { state: 'active' });
                card.setActivity('Sending companion files');
                card.setBar({ fraction: 0 });
                let sentBytes = 0;
                let sentCount = 0;
                for (let i = 0; i < secondaryFiles.length; i++) {
                    if (session.cancelled) { stoppedEarly = true; break; }
                    const { file, type } = secondaryFiles[i];
                    card.setSub(`File ${i + 1} of ${secondaryFiles.length}: ${file.name} (${this._fmtBytes(sentBytes + (file.size || 0))} of ${this._fmtBytes(totalBytes)})`);
                    card.addDetail('c' + i, { name: file.name, status: 'active', size: this._fmtBytes(file.size || 0) });
                    const fData = new FormData();
                    fData.append('file_type', type);
                    fData.append('file', file);
                    const spikeKeyEl = document.getElementById('rom-spike-key');
                    if (spikeKeyEl && spikeKeyEl.value) fData.append('spike_key', spikeKeyEl.value);
                    const headers = {};
                    if (file.webkitRelativePath) headers['x-webkit-relative-path'] = encodeURIComponent(file.webkitRelativePath);
                    const base = sentBytes;
                    const p = window.uploadWithProgress(`/api/upload/file-to-table/${tableId}`, fData, {
                        headers,
                        onProgress: (e) => {
                            card.touch();
                            card.setBar({ fraction: totalBytes ? (base + (e.loaded || 0)) / totalBytes : 0 });
                        },
                    });
                    session.xhr = p.xhr;
                    try {
                        const res = await p;
                        if (res && res.spike_pipeline) spikePipeline = res.spike_pipeline;
                        if (res && res.success === false) throw new Error(res.error || 'Upload failed');
                        card.updateDetail('c' + i, { status: 'done' });
                        sentCount++;
                    } catch (e) {
                        if (e.aborted) { stoppedEarly = true; break; }
                        card.updateDetail('c' + i, { status: 'error' });
                        failedFiles.push(file.name);
                    }
                    session.xhr = null;
                    sentBytes += file.size || 0;
                }
                card.setAction('cancel', null);
                card.setStage('companions', {
                    state: failedFiles.length ? 'error' : 'done',
                    fact: `${sentCount} of ${secondaryFiles.length} files`,
                });
            }

            // ── Artwork lookup + download (its own polled job) ──
            let mediaResult = null;
            let mediaFailed = false;
            if (autoScrape && !stoppedEarly) {
                try {
                    const started = await apiFetch(`/api/upload/scrape-job/${tableId}`, {
                        method: 'POST',
                        headers: { 'Content-Type': 'application/json' },
                        body: JSON.stringify({ vps_id: vpsId }),
                    });
                    if (started && started.job_id) {
                        this._storeJobSession({ flow: 'import', jobId: started.job_id, phase: 'scrape', tableName: name, tableId });
                        const scrapeJob = await this._pollJob(started.job_id, card, {
                            onJob: (j) => this._wireJobActions(card, j, started.job_id),
                        });
                        card.setAction('cancel', null);
                        card.setAction('skip', null);
                        if (!scrapeJob) {
                            mediaFailed = true;
                        } else if (scrapeJob.state === 'complete' || scrapeJob.state === 'cancelled') {
                            mediaResult = scrapeJob.result || null;
                            if (mediaResult && mediaResult.errors && mediaResult.errors.length) mediaFailed = true;
                            if (scrapeJob.state === 'cancelled') {
                                card.setStage('download', { state: 'skipped' });
                            }
                        } else {
                            mediaFailed = true;
                            card.setStage('download', { state: 'error' });
                        }
                    } else {
                        card.setStage('lookup', { state: 'skipped' });
                        card.setStage('download', { state: 'skipped' });
                    }
                } catch (e) {
                    mediaFailed = true;
                }
            } else if (autoScrape && stoppedEarly) {
                card.setStage('lookup', { state: 'skipped' });
                card.setStage('download', { state: 'skipped' });
            }

            // ── Refresh the library ──
            card.phaseKey = 'finish';
            card.setStage('finish', { state: 'active' });
            card.setActivity('Updating library');
            card.setSub('Refreshing the table list so everything shows up');
            card.setBar({ indeterminate: true });
            card.touch();
            await fetch('/api/tables/scan', { method: 'POST' }).catch(() => { });
            card.setStage('finish', { state: 'done' });
            this._clearJobSession();

            // ── Held completion state ──
            const lines = [`${name} is in your library.`];
            if (stoppedEarly) lines.push('Stopped early. The table and the files that were already sent are in your library.');
            if (failedFiles.length) lines.push(`These files could not be sent: ${failedFiles.join(', ')}. You can add them later from the table's Edit Files page.`);
            if (mediaResult && mediaResult.downloaded_count) lines.push(`${mediaResult.downloaded_count} artwork and video files were downloaded.`);
            if (mediaFailed) lines.push('Some artwork could not be downloaded. The table itself is fine, and you can fetch missing artwork later from the table\'s page.');
            lines.push(`Total time ${card.elapsedText()}.`);
            const partial = stoppedEarly || failedFiles.length > 0 || mediaFailed;
            card.showComplete({
                heading: partial ? (mediaFailed && !stoppedEarly && !failedFiles.length ? 'Table imported with a few missing images' : 'Table imported with a few gaps') : 'Import complete',
                partial,
                lines,
                actions: [
                    { label: 'Done', kind: 'primary', onClick: () => this._finishImport(card, spikePipeline, tableId, name) },
                    { label: 'View table', kind: 'secondary', onClick: () => { card.destroy(); window.location.hash = '#tables'; } },
                ],
            });
        } catch (e) {
            this._clearJobSession();
            card.showError({
                message: e.message && e.message.includes('already running')
                    ? e.message
                    : 'Something went wrong while importing the table.',
                savedNote: 'Nothing was saved. You can fix the problem and try again.',
                technical: e.message || String(e),
                onRetry: () => this._doImport(),
            });
        }
    },

    _finishImport(card, spikePipeline, tableId, name) {
        card.destroy();
        if (spikePipeline && Array.isArray(spikePipeline.parts_needed) && spikePipeline.parts_needed.length > 0) {
            this._showSpikePartsPrompt(spikePipeline.parts_needed, tableId);
            this._resetState();
            return;
        }
        // Game-code setup runs as part of the import: silent on
        // success, a plain error / readiness panel only when a step
        // could not complete.
        if (spikePipeline && !spikePipeline.success) {
            this._handleSpikePipelineFailure(spikePipeline, document.getElementById('import-spike-panel'));
        }
        const hasPupPack = this._state.puppackFile && (!Array.isArray(this._state.puppackFile) || this._state.puppackFile.length > 0);
        if (hasPupPack && tableId) {
            this._showPupPackPrompt(tableId, name);
        } else if (this._hasStagedPac()) {
            this._showPacPrompt(name);
        } else {
            this._resetState();
        }
    },

    _showSpikePartsPrompt(partsNeeded, tableId) {
        const keyEl = document.getElementById('rom-spike-key');
        this._pendingSpikeKey = (keyEl && keyEl.value) ? keyEl.value : '';
        const partsList = Array.isArray(partsNeeded) ? partsNeeded : [];
        const files = partsList.flatMap(p => (p && Array.isArray(p.files)) ? p.files : []);
        const fileRows = files.map(f => {
            let host = '';
            if (f && f.url) {
                try { host = new URL(f.url).host; } catch (e) { host = ''; }
            }
            const sourceParts = [f && f.maker, host].filter(Boolean).map(s => this._esc(s));
            const sizeText = f && f.size != null ? this._fmtBytes(f.size) : '';
            return `
                <div style="font-size: 0.85rem; color: var(--text-primary); margin-bottom: 0.35rem; line-height: 1.45;">
                    <strong>${this._esc((f && f.file) || '')}</strong>${sizeText ? ` <span style="color: var(--text-muted);">${this._esc(sizeText)}</span>` : ''}${sourceParts.length ? ` <span style="color: var(--text-muted);">(${sourceParts.join(', ')})</span>` : ''}
                </div>
            `;
        }).join('');
        const totalText = this._fmtBytes(partsList.reduce((sum, p) => sum + ((p && Number(p.total_bytes)) || 0), 0));
        const tableIdArg = JSON.stringify(tableId).replace(/"/g, '&quot;');
        Modal.show(`
            <h3 class="modal-title">Download build parts?</h3>
            <p style="margin-bottom: 1rem; color: var(--text-secondary); line-height: 1.5;">Building this set on this computer needs these parts. They are downloaded once and kept for future builds.</p>
            <div style="margin-bottom: 0.75rem;">${fileRows}</div>
            <p style="margin-bottom: 1.5rem; font-size: 0.88rem; color: var(--text-secondary);">Total download: <strong>${this._esc(totalText)}</strong></p>
            <div class="modal-actions" style="display: flex; gap: 10px; justify-content: flex-end;">
                <button class="btn btn-secondary" onclick="UploadPage._cancelSpikePartsPrompt()">Cancel</button>
                <button class="btn btn-primary" onclick="UploadPage._downloadSpikeParts(${tableIdArg})">Download and build</button>
            </div>
        `);
    },

    _cancelSpikePartsPrompt() {
        this._pendingSpikeKey = '';
        Modal.hide();
        Toast.info('The set was not built. You can build it any time from the table page.');
    },

    async _downloadSpikeParts(tableId) {
        Modal.hide();
        const keyEl = document.getElementById('rom-spike-key');
        const key = (keyEl && keyEl.value) ? keyEl.value : (this._pendingSpikeKey || '');
        this._pendingSpikeKey = '';
        try {
            const res = await apiFetch('/api/tools/spike/build', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    table_id: tableId,
                    parts_consent: true,
                    key,
                }),
            });
            if (res && res.success === true) {
                Toast.success('Game code set built.');
            } else {
                Toast.error((res && res.error) || 'The set could not be built.');
            }
        } catch (e) {
            Toast.error((e && e.message) || 'The set could not be built.');
        }
    },

    _showPupPackPrompt(tableId, tableName) {
        Modal.show(`
            <h3 class="modal-title">Configure PUP Pack?</h3>
            <p style="margin-bottom: 1.5rem; color: var(--text-secondary); line-height: 1.5;">You uploaded a PUP Pack for <strong>${this._esc(tableName)}</strong>.</p>
            <p style="margin-bottom: 2rem; color: var(--text-secondary); line-height: 1.5;">Would you like to review and configure its screen layouts now?</p>
            <div class="modal-actions" style="display: flex; gap: 10px; justify-content: flex-end;">
                <button class="btn btn-secondary" onclick="Modal.hide(); window.location.hash='#tables';">No, Thanks</button>
                <button class="btn btn-primary" onclick="Modal.hide(); window.location.hash='#puppack-manager/${tableId}';">Yes, Configure</button>
            </div>
        `);
        this._resetState();
    },

    _hasStagedPac() {
        const staged = this._state.altcolorFile;
        if (!staged) return false;
        const list = Array.isArray(staged) ? staged : [staged];
        return list.some(f => f && f.name && /\.(pac|crz)$/i.test(f.name));
    },

    _showPacPrompt(tableName, fromEdit = false) {
        Modal.show(`
            <h3 class="modal-title">Convert Colorization?</h3>
            <p style="margin-bottom: 1.5rem; color: var(--text-secondary); line-height: 1.5;">You uploaded a DMD colorization for <strong>${this._esc(tableName)}</strong> in a format VPX 10.9 can't load directly.</p>
            <p style="margin-bottom: 2rem; color: var(--text-secondary); line-height: 1.5;">The DMD Colorization Converter in Tools turns it into the format VPX loads. Open it now?</p>
            <div class="modal-actions" style="display: flex; gap: 10px; justify-content: flex-end;">
                <button class="btn btn-secondary" onclick="Modal.hide(); window.location.hash='#tables';">No, Thanks</button>
                <button class="btn btn-primary" onclick="UploadPage._openPacConverter();">Yes, Open Converter</button>
            </div>
        `);
        if (!fromEdit) this._resetState();
    },

    _openPacConverter() {
        Modal.hide();
        if (window.location.hash === '#tools' && typeof ToolsPage !== 'undefined') {
            ToolsPage.openPacConverter();
        } else {
            sessionStorage.setItem('vpx_open_tool', 'pac2vni');
            window.location.hash = '#tools';
        }
    },

    /* ── Game-code set context (silent on the happy path) ── */

    // Stern game-code packages look like
    // "godzilla_pro-1_31_0.Release.sdcard.raw.zip": game words (with an
    // edition word such as pro/premium/le), a dash, then the version with
    // underscores. Returns {game, edition, folder, version, isSdImage} or
    // null. Purely a local classifier — it never renders or toasts.
    _parseSternSpikeFilename(filename) {
        if (!filename) return null;
        const name = String(filename).split(/[\\/]/).pop().trim();
        const isSdImage = /\.sdcard(?:\.raw)?(?:\.zip)?$/i.test(name) && /\.(raw|zip)$/i.test(name);
        const m = name.match(/^([a-z0-9]+(?:_[a-z0-9]+)*)-(\d+(?:_\d+)+)(?:[.\-_].*)?\.(?:zip|raw)$/i);
        if (!m && !isSdImage) return null;

        const gamePart = m ? m[1] : name.replace(/\.sdcard(?:\.raw)?(?:\.zip)?$/i, '').replace(/-\d+(?:_\d+)+.*$/, '');
        const words = gamePart.split('_').filter(Boolean);
        const editions = { pro: 'Pro', premium: 'Premium', prem: 'Premium', le: 'LE', limited: 'Limited', se: 'SE' };
        let edition = '';
        let editionWord = '';
        if (words.length > 1 && editions[words[words.length - 1].toLowerCase()]) {
            editionWord = words.pop().toLowerCase();
            edition = editions[editionWord];
        }
        const game = words.map(w => w.charAt(0).toUpperCase() + w.slice(1)).join(' ');
        return {
            game,
            edition,
            folder: [...words.map(w => w.toLowerCase()), ...(editionWord ? [editionWord] : [])].join('_'),
            version: m ? m[2].replace(/_/g, '.') : '',
            isSdImage,
        };
    },

    // Spike 1 game-code names look like "ghostbusters_le-1_17.iso",
    // "Ghostbusters_le-1_17_0.spk" or "GOT_LE-1_37_0.spk": game words
    // (with an edition word), a dash, then the version with
    // underscores (two or three parts; padded to three here). Returns
    // {folder, version} or null. Mirrors the backend's
    // parse_spike1_filename; .sdcard names are Spike 2, never this.
    _parseSpike1Filename(filename) {
        if (!filename) return null;
        let stem = String(filename).split(/[\\/]/).pop().trim().toLowerCase();
        if (stem.includes('.sdcard')) return null;
        stem = stem.replace(/\.(zip|iso|spk|raw|img)$/i, '').replace(/\.(iso|spk)$/i, '');
        const m = stem.match(/^([a-z0-9]+(?:_[a-z0-9]+)*)-(\d+(?:_\d+)+)$/);
        if (!m) return null;
        const parts = m[2].split('_');
        while (parts.length < 3) parts.push('0');
        return { folder: m[1], version: parts.join('.') };
    },

    _versionKey(version) {
        if (!version) return '';
        const parts = String(version).split('.').map(p => parseInt(p, 10) || 0);
        while (parts.length < 3) parts.push(0);
        return parts.slice(0, 3).join('.');
    },

    // Classify one dropped ROM file against what this table expects.
    // Returns 'match' | 'incompatible' | 'unrecognized' | null (null =
    // not game code at all, no indicator). Uses the known-sets index from
    // parse-vpx when available; without it, a file that is not the
    // expected set/image can only be reported as unrecognized.
    _classifyRomFile(file) {
        const expected = this._state.spikeExpected;
        if (!expected || !expected.set || !file || !file.name) return null;
        const name = String(file.name).split(/[\\/]/).pop().trim();
        if (!/\.(zip|7z|raw|img|spk|iso|code)$/i.test(name)) return null;
        const index = Array.isArray(this._state.spikeIndex) ? this._state.spikeIndex : [];

        // Pedretti .code packages, raw .img images, and .7z archives are
        // built directly by VPMU --build when targeting a VPMU set.
        if (/\.(code|img|7z)$/i.test(name)) {
            return 'match';
        }

        // Spike 2 tables need the full SD-card image (.sdcard.raw.zip);
        // Stern's .spk / .spk.zip USB update packages cannot build a Spike 2 set.
        if (expected.system === 'spike2' && /\.spk(\.zip)?$/i.test(name)) {
            return 'incompatible_spk';
        }

        // Spike 1 downloads (.spk packages and .iso card images) match
        // by folder + version, with the index's mixed-case Spike 1
        // folders compared case-insensitively.
        const spike1 = this._parseSpike1Filename(name);
        if (spike1) {
            const sameFolder = index.filter(e => e && e.folder && String(e.folder).toLowerCase() === spike1.folder);
            const exact = sameFolder.find(e => this._versionKey(e.version) === this._versionKey(spike1.version));
            if (exact) return exact.set === expected.set ? 'match' : 'incompatible';
            if (sameFolder.length > 0) return 'incompatible';
            if (expected.folder && spike1.folder === String(expected.folder).toLowerCase()) {
                return this._versionKey(spike1.version) === this._versionKey(expected.version) ? 'match' : 'incompatible';
            }
            return 'unrecognized';
        }

        if (/\.sdcard\b/i.test(name)) {
            const parsed = this._parseSternSpikeFilename(name);
            if (!parsed || !parsed.folder) return 'unrecognized';
            const sameFolder = index.filter(e => e && e.folder === parsed.folder);
            const exact = sameFolder.find(e => e.version === parsed.version);
            if (exact) return exact.set === expected.set ? 'match' : 'incompatible';
            if (sameFolder.length > 0) return 'incompatible';
            if (parsed.folder === expected.folder) {
                return parsed.version === expected.version ? 'match' : 'incompatible';
            }
            return 'unrecognized';
        }

        const stem = name.replace(/\.zip$/i, '').toLowerCase();
        if (stem === String(expected.set).toLowerCase()) return 'match';
        if (index.some(e => e && String(e.set).toLowerCase() === stem)) return 'incompatible';
        // Set-shaped name (e.g. "swars_131h") that is not a known set.
        if (/^[a-z0-9]+_\d+[a-z]?$/.test(stem)) return 'unrecognized';
        return null;
    },

    // One indicator line under the ROM slot description, in the slot's
    // existing desc idiom. Shows the worst state across all game-code
    // files currently in the slot; nothing at all for other tables/files.
    _updateRomMatchIndicator() {
        const desc = document.getElementById('desc-rom');
        let note = document.getElementById('rom-match-note');
        const clear = () => { if (note) note.remove(); };
        if (!desc || !this._state.spikeExpected) { clear(); return; }

        const files = Array.isArray(this._state.romFiles) ? this._state.romFiles : [];
        const states = files.map(f => this._classifyRomFile(f)).filter(Boolean);
        if (states.length === 0) { clear(); return; }
        const worst = states.includes('incompatible_spk') ? 'incompatible_spk'
            : states.includes('incompatible') ? 'incompatible'
            : states.includes('unrecognized') ? 'unrecognized' : 'match';

        if (!note) {
            note = document.createElement('div');
            note.id = 'rom-match-note';
            desc.after(note);
        }
        note.style.cssText = 'margin-top: 4px; font-size: 0.82rem; line-height: 1.45; overflow-wrap: anywhere; word-break: break-word;';
        if (worst === 'match') {
            note.innerHTML = `<span style="color: var(--accent-emerald); font-weight: 600;">✓ looks correct</span>`;
        } else if (worst === 'incompatible_spk') {
            const imgHint = this._state.spikeExpected.image_display
                ? ` (${this._esc(this._state.spikeExpected.image_display)})`
                : ' (.sdcard.raw.zip)';
            note.innerHTML = `<span style="color: #f87171;">✕ This is a Stern .spk USB update package, which can't build a Spike 2 ROM set — use the full SD-card image${imgHint} instead.</span>`;
        } else if (worst === 'incompatible') {
            note.innerHTML = `<span style="color: #f87171;">✕ This file is Stern game code for a different game or version than this table needs.</span>`;
        } else {
            note.innerHTML = `<span style="color: var(--text-muted);">This file could not be recognized as the game code this table needs.</span>`;
        }
    },

    /* ── VPMU readiness drop area ─────────────────────── */

    // Compact drop zone shown only when Visual Pinball X is not ready
    // for the plugin this table needs: plain text, a small plain link to
    // the official releases (same idiom as the Pac2VNI key link in
    // tools.js), and the zone itself is the .tar.gz drop target.
    _vpmuReadinessHtml(readiness, zoneId, inputId) {
        const message = (readiness && readiness.message) || 'Visual Pinball X needs the VPMU plugin to run this table.';
        return `
            <div id="${zoneId}" style="border: 1px dashed var(--glass-border); border-radius: var(--radius-md); padding: var(--space-md); margin-top: var(--space-md); font-size: 0.88rem; color: var(--text-secondary); line-height: 1.5; cursor: pointer;">
                <div>${this._esc(message)}</div>
                <div style="font-size: 0.8rem; color: var(--text-tertiary); margin-top: 0.35rem;">
                    Drop the VPMU package (.tar.gz) here to install it, or choose the file.
                    <a href="https://github.com/VPMUnleashed/vpmu/releases" target="_blank" rel="noopener" style="color: var(--accent-blue); text-decoration: none;" onclick="event.stopPropagation()">Download the VPMU package (.tar.gz for your system) from the official releases</a>
                </div>
                ${readiness && readiness.ini_pending ? `<div style="font-size: 0.82rem; color: var(--text-muted); margin-top: 0.35rem;">VPMU will be switched on the next time Visual Pinball X is closed.</div>` : ''}
                <input type="file" id="${inputId}" accept=".tar.gz,.tgz" style="display: none;">
                <div style="font-size: 0.78rem; color: var(--text-tertiary); margin-top: 0.5rem; text-align: center;">
                    Emulation by <a href="https://github.com/VPMUnleashed/vpmu" target="_blank" rel="noopener" style="color: var(--accent-blue); text-decoration: none;" onclick="event.stopPropagation()">VPMU © VPMUnleashed</a> (GPLv3+)
                </div>
            </div>
        `;
    },

    _bindVpmuDrop(zoneId, inputId, onInstalled) {
        const zone = document.getElementById(zoneId);
        const input = document.getElementById(inputId);
        if (!zone || !input) return;
        zone.addEventListener('click', () => input.click());
        input.addEventListener('change', async (e) => {
            const file = e.target.files && e.target.files[0];
            if (file) await this._installVpmuPackage(file, onInstalled);
            input.value = '';
        });
        zone.addEventListener('dragover', (e) => { e.preventDefault(); e.stopPropagation(); zone.style.borderColor = 'var(--accent-blue)'; });
        zone.addEventListener('dragleave', (e) => { e.preventDefault(); e.stopPropagation(); zone.style.borderColor = 'var(--glass-border)'; });
        zone.addEventListener('drop', async (e) => {
            e.preventDefault(); e.stopPropagation();
            zone.style.borderColor = 'var(--glass-border)';
            const file = e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files[0];
            if (file) await this._installVpmuPackage(file, onInstalled);
        });
    },

    async _installVpmuPackage(file, onInstalled) {
        try {
            const formData = new FormData();
            formData.append('file', file);
            const data = await apiFetch('/api/tools/vpmu/install', { method: 'POST', body: formData });
            if (data && data.success === false) throw new Error(data.error || 'Install failed');
            Toast.success('VPMU package installed');
            if (typeof onInstalled === 'function') onInstalled(data && data.readiness ? data.readiness : null);
        } catch (e) {
            Toast.error('VPMU install failed: ' + e.message);
        }
    },

    // Show the readiness drop area in a panel element (upload completion
    // area / add-files form). Re-renders itself from fresh readiness
    // after an install; removes itself once everything is ready.
    _showVpmuReadinessPanel(panel, readiness) {
        if (!panel) return;
        const render = (current) => {
            if (current && current.ready) {
                panel.innerHTML = '';
                return;
            }
            panel.innerHTML = this._vpmuReadinessHtml(current, 'vpmu-drop-upload', 'vpmu-file-upload');
            this._bindVpmuDrop('vpmu-drop-upload', 'vpmu-file-upload', async (fresh) => {
                if (fresh) { render(fresh); return; }
                try {
                    const next = await apiFetch('/api/tools/vpmu/readiness');
                    render(next);
                } catch (e) { panel.innerHTML = ''; }
            });
        };
        render(readiness);
    },

    // Post-import/add-files failure handling: a readiness gap gets the
    // drop area; anything else is a plain error toast. Success is silent.
    _handleSpikePipelineFailure(pipeline, panel) {
        if (!pipeline || pipeline.success) return;
        if (Array.isArray(pipeline.parts_needed) && pipeline.parts_needed.length > 0) return;
        if (pipeline.readiness && !pipeline.readiness.ready && panel) {
            this._showVpmuReadinessPanel(panel, pipeline.readiness);
        } else {
            Toast.error(pipeline.error || 'The game code for this table could not be set up.');
        }
    },

    /* ═══════════════════════════════════════════════════
       Add Files to Existing Table Mode
       ═══════════════════════════════════════════════════ */


    async renderAddFiles(tableId) {
        const container = document.getElementById('page-container');
        container.innerHTML = `
            <div class="page-header">
                <h1 class="page-title">Edit Table Files</h1>
            </div>
            <div style="margin-bottom: var(--space-lg);">
                <button class="btn btn-secondary btn-sm" onclick="window.location.hash='#tables'">
                    <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M19 12H5M12 19l-7-7 7-7"/></svg>
                    Back to Tables
                </button>
            </div>
            <div id="maintenance-content">
                <div style="text-align: center; padding: 40px;"><div class="spinner"></div></div>
            </div>
        `;

        try {
            const [tableRes, inventoryRes] = await Promise.all([
                fetch(`/api/tables/${tableId}`),
                fetch(`/api/tables/${tableId}/inventory`)
            ]);

            const t = await tableRes.json();
            const invData = await inventoryRes.json();
            const inv = invData.inventory || {};

            // Check for updates
            const isDirect = t.latest_vps_version && t.version && window.isVersionNewer(t.latest_vps_version, t.version) && (!t.ignored_version || window.isVersionNewer(t.latest_vps_version, t.ignored_version));
            const isCommunity = t.is_community_newer && t.community_vps_updated_at > t.vps_updated_at && (!t.ignored_version || window.isVersionNewer(t.community_vps_version, t.ignored_version));

            let html = `
                <div class="import-form">
                    <div class="settings-section">
                        <div class="settings-section-title">
                            <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M12 2L2 7l10 5 10-5-10-5z"/><path d="M2 17l10 5 10-5"/><path d="M2 12l10 5 10-5"/></svg>
                            Table Info
                        </div>
                        <div class="card">
                            <div style="display: flex; justify-content: space-between; align-items: flex-start;">
                                <div style="display: flex; align-items: center; gap: var(--space-md);">
                                    <div class="file-slot-icon blue" style="flex-shrink: 0;">
                                        <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M12 2L2 7l10 5 10-5-10-5z"/><path d="M2 17l10 5 10-5"/><path d="M2 12l10 5 10-5"/></svg>
                                    </div>
                                    <div>
                                        <div style="font-weight: 700; font-size: 1.1rem; color: var(--text-primary);">${this._esc(t.display_name)}</div>
                                        <div style="font-size: 0.85rem; color: var(--text-muted); margin-top: 2px;">
                                            ${t.author ? `by ${this._esc(t.author)} · ` : ''}
                                            ${t.manufacturer || ''} ${t.year ? `· ${t.year}` : ''}
                                            ${t.vps_id ? ` · <a href="https://virtualpinballspreadsheet.github.io/?game=${t.vps_id}${t.vps_file_id ? `&fileType=table&fileId=${t.vps_file_id}` : ''}&f=vpx" target="_blank" rel="noopener" style="color: var(--accent-blue); text-decoration: none; font-family: monospace; background: rgba(0, 150, 255, 0.1); padding: 2px 4px; border-radius: 4px; display: inline-flex; align-items: center; gap: 4px;">${t.vps_id} <svg width="10" height="10" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5"><path d="M18 13v6a2 2 0 01-2 2H5a2 2 0 01-2-2V8a2 2 0 012-2h6"/><polyline points="15 3 21 3 21 9"/><line x1="10" y1="14" x2="21" y2="3"/></svg></a>` : ''}
                                        </div>
                                    </div>
                                </div>
                                <div style="text-align: right;">
                                    <div style="font-size: 0.75rem; color: var(--text-tertiary); text-transform: uppercase; letter-spacing: 0.05em;">Current Version</div>
                                    <div style="font-weight: 700; color: ${isDirect ? 'var(--accent-amber)' : 'var(--accent-emerald)'}; font-size: 1.2rem;">${t.version || 'Unknown'}</div>
                                </div>
                            </div>

                            ${isDirect ? `
                                <div class="update-banner" style="margin-top: var(--space-md); background: rgba(245, 158, 11, 0.1); border: 1px solid rgba(245, 158, 11, 0.2); border-radius: var(--radius-md); padding: var(--space-md); display: flex; justify-content: space-between; align-items: center; animation: pulse-slow 2s infinite;">
                                    <div style="display: flex; align-items: center; gap: 12px;">
                                        <div style="width: 32px; height: 32px; border-radius: 50%; background: var(--accent-amber); color: #000; display: flex; align-items: center; justify-content: center;">
                                            <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5"><polyline points="18 15 12 9 6 15"/></svg>
                                        </div>
                                        <div>
                                            <div style="font-weight: 700; color: var(--accent-amber);">Author Update Available: ${t.latest_vps_version}</div>
                                            <div style="font-size: 0.82rem; color: var(--text-muted);">The original creator has published a newer version.</div>
                                        </div>
                                    </div>
                                    <div style="display: flex; gap: var(--space-sm);">
                                        <button class="btn btn-secondary btn-sm" id="btn-ignore-direct">Ignore Version</button>
                                        <a href="${t.vps_file_url}" target="_blank" rel="noopener" class="btn btn-accent btn-sm">
                                            <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M21 15v4a2 2 0 01-2 2H5a2 2 0 01-2-2v-4"/><polyline points="17 8 12 3 7 8"/><line x1="12" y1="3" x2="12" y2="15"/></svg>
                                            Download
                                        </a>
                                    </div>
                                </div>
                            ` : ''}

                            ${isCommunity ? `
                                <div class="update-banner" style="margin-top: var(--space-md); background: rgba(34, 211, 238, 0.1); border: 1px solid rgba(34, 211, 238, 0.2); border-radius: var(--radius-md); padding: var(--space-md); display: flex; justify-content: space-between; align-items: center;">
                                    <div style="display: flex; align-items: center; gap: 12px;">
                                        <div style="width: 32px; height: 32px; border-radius: 50%; background: var(--accent-cyan); color: #000; display: flex; align-items: center; justify-content: center;">
                                            <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5"><path d="M17 21v-2a4 4 0 00-4-4H5a4 4 0 00-4 4v2"/><circle cx="9" cy="7" r="4"/><path d="M23 21v-2a4 4 0 00-3-3.87"/><path d="M16 3.13a4 4 0 010 7.75"/></svg>
                                        </div>
                                        <div>
                                            <div style="font-weight: 700; color: var(--accent-cyan);">Community Newcomer: ${t.community_vps_version} by ${t.community_vps_author}</div>
                                            <div style="font-size: 0.82rem; color: var(--text-muted);">A potentially newer/better recreation exists by another author.</div>
                                        </div>
                                    </div>
                                    <div style="display: flex; gap: var(--space-sm);">
                                        <button class="btn btn-secondary btn-sm" id="btn-switch-track">Switch Tracking</button>
                                        <a href="${t.community_vps_url}" target="_blank" rel="noopener" class="btn btn-sm" style="background: var(--accent-cyan); color: #000;">
                                            <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M21 15v4a2 2 0 01-2 2H5a2 2 0 01-2-2v-4"/><polyline points="17 8 12 3 7 8"/><line x1="12" y1="3" x2="12" y2="15"/></svg>
                                            View Table
                                        </a>
                                    </div>
                                </div>
                            ` : ''}
                        </div>
                    </div>

                    <div class="settings-section">
                        <div class="settings-section-title">
                            <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M21 15v4a2 2 0 01-2 2H5a2 2 0 01-2-2v-4"/><polyline points="17 8 12 3 7 8"/><line x1="12" y1="3" x2="12" y2="15"/></svg>
                            File Management
                        </div>
                        <div class="import-slots-grid">
                            ${this._renderFileSlot('vpx', 'Primary Table (.vpx)', '.vpx', false, 'blue', 'Replace existing table file', 'M12 2L2 7l10 5 10-5-10-5zM2 17l10 5 10-5M2 12l10 5 10-5', inv.vpx)}
                            ${this._renderFileSlot('b2s', 'Backglass (.directb2s)', '.directb2s', false, 'purple', 'Direct B2S backglass', 'M4 3h16a2 2 0 012 2v14a2 2 0 01-2 2H4a2 2 0 01-2-2V5a2 2 0 012-2zM9 3v18M15 3v18M3 9h6M15 9h6M3 15h6M15 15h6', inv.backglass)}
                            ${this._renderFileSlot('rom', 'PinMAME / VPMU ROMs', '.zip,.7z,.spk,.iso,.raw,.img,.code,.pkg,.ed,.scooby', false, 'emerald', 'Add ROM .zip or VPMU game software → pinmame/roms/', 'M20 7l-8-4-8 4m16 0l-8 4m8-4v10l-8 4m0-10L4 7m8 4v10M4 7v10l8 4', inv.rom, true)}
                            ${this._renderFileSlot('vbs', 'VBS Script (.vbs)', '.vbs', false, 'purple', 'Extracted table file script', 'M8 9l3 3-3 3m5 0h3M5 20h14a2 2 0 002-2V6a2 2 0 00-2-2H5a2 2 0 00-2 2v12a2 2 0 002 2z', inv.vbs)}
                            ${this._renderFileSlot('nvram', 'PinMAME NVRAMs', '.nv', false, 'indigo', 'NVRAM file(s) → pinmame/nvram/', 'M14.7 6.3a1 1 0 0 0 0 1.4l1.6 1.6a1 1 0 0 0 1.4 0l3.77-3.77a6 6 0 0 1-7.94 7.94l-6.91 6.91a2.12 2.12 0 0 1-3-3l6.91-6.91a6 6 0 0 1 7.94-7.94l-3.76 3.76z', inv.nvram, true)}
                            ${this._renderFileSlot('ini', 'Table Settings (.ini)', '.ini', false, 'emerald', 'Replaces standardized .ini file', 'M10.325 4.317c.426-1.756 2.924-1.756 3.35 0a1.724 1.724 0 002.573 1.066c1.543-.94 3.31.826 2.37 2.37a1.724 1.724 0 001.065 2.572c1.756.426 1.756 2.924 0 3.35a1.724 1.724 0 00-1.066 2.573c.94 1.543-.826 3.31-2.37 2.37a1.724 1.724 0 00-2.572 1.065c-.426 1.756-2.924 1.756-3.35 0a1.724 1.724 0 00-2.573-1.066c-1.543.94-3.31-.826-2.37-2.37a1.724 1.724 0 00-1.065-2.572c-1.756-.426-1.756-2.924 0-3.35a1.724 1.724 0 001.066-2.573c-.94-1.543.826-3.31 2.37-2.37.996.608 2.296.07 2.572-1.065zM12 15a3 3 0 100-6 3 3 0 000 6z', inv.ini)}
                            ${this._renderFileSlot('puppack', 'PUP Pack', '.zip', false, 'amber', 'Extract to pupvideos/', 'M15 10l4.553-2.276A1 1 0 0121 8.618v6.764a1 1 0 01-1.447.894L15 14M5 18h8a2 2 0 002-2V8a2 2 0 00-2-2H5a2 2 0 00-2 2v8a2 2 0 002 2z', inv.puppack)}
                            ${this._renderFileSlot('flexdmd', 'FlexDMD / UltraDMD', '.zip,.7z,.rar', false, 'amber', 'Extracted to match .vpx name', 'M4 5a1 1 0 011-1h14a1 1 0 011 1v2a1 1 0 01-1 1H5a1 1 0 01-1-1V5zM4 13a1 1 0 011-1h14a1 1 0 011 1v2a1 1 0 01-1 1H5a1 1 0 01-1-1v-2zM4 21a1 1 0 011-1h14a1 1 0 011 1v2a1 1 0 01-1 1H5a1 1 0 01-1-1v-2z', inv.flexdmd)}
                            ${this._renderFileSlot('altcolor', 'AltColor (Archive/Files)', '.cROMc,.cROM,.zip,.7z,.rar,.vni,.pal,.pac,.vpp', false, 'orange', 'Serum or color files → pinmame/altcolor/', 'M7 21a4 4 0 01-4-4V5a2 2 0 012-2h4a2 2 0 012 2v12a4 4 0 01-4 4zm0 0h12a2 2 0 002-2v-4a2 2 0 00-2-2h-2.343M11 7.343l1.657-1.657a2 2 0 012.828 0l2.829 2.829a2 2 0 010 2.828l-8.486 8.485', inv.altcolor, true)}
                            ${this._renderFileSlot('altsound', 'AltSound (Archive/Files)', '.zip,.7z,.rar', false, 'pink', 'Alt sound pack → pinmame/altsound/', 'M15.536 8.464a5 5 0 010 7.072m2.828-9.9a9 9 0 010 12.728M5.586 15H4a1 1 0 01-1-1v-4a1 1 0 011-1h1.586l4.707-4.707A1 1 0 0112 5.586v12.828a1 1 0 01-1.707.707L5.586 15z', inv.altsound, true)}
                            ${this._renderFileSlot('music', 'Music (Archive/Files)', '.zip,.7z,.rar,.mp3,.ogg,.wav,.flac,.m4a', false, 'cyan', 'Music arc → extracted to music/', 'M9 18V5l12-2v13M9 18a3 3 0 11-6 0 3 3 0 016 0zm12-2a3 3 0 11-6 0 3 3 0 016 0z', inv.music, true)}
                        </div>
                    </div>

                    <div class="file-slot" id="group-backup-before" style="cursor: pointer; margin-top: var(--space-lg); border-style: dashed; border-color: var(--accent-emerald-alpha);" onclick="document.getElementById('edit-backup-before').click()">
                        <div class="file-slot-header">
                            <div class="file-slot-icon emerald">
                                <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><circle cx="12" cy="12" r="10"/><polyline points="12 6 12 12 16 14"/></svg>
                            </div>
                            <div class="file-slot-info">
                                <div class="file-slot-label" style="display: flex; align-items: center; gap: 10px;">
                                    <input type="checkbox" id="edit-backup-before" style="width: 16px; height: 16px; accent-color: var(--accent-emerald); cursor: pointer;" onclick="event.stopPropagation()">
                                    Backup table before applying changes
                                </div>
                                <div class="file-slot-desc">Creates a safety snapshot of the current table files before they are replaced.</div>
                            </div>
                        </div>
                    </div>

                    <div style="display: flex; gap: var(--space-md); align-items: center; margin-top: var(--space-md);">
                        <button class="btn btn-primary btn-lg" id="btn-upload-files" disabled>
                            <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M21 15v4a2 2 0 01-2 2H5a2 2 0 01-2-2v-4"/><polyline points="17 8 12 3 7 8"/><line x1="12" y1="3" x2="12" y2="15"/></svg>
                            Apply Changes
                        </button>
                        <button class="btn btn-secondary" onclick="window.location.hash='#tables'">
                            Cancel
                        </button>
                    </div>
                    <div id="addfiles-spike-panel"></div>

                    <div id="import-overlay" class="import-overlay" style="display: none;">
                        <div id="import-progress-root"></div>
                    </div>
                </div>
            `;

            document.getElementById('maintenance-content').innerHTML = html;
            this._maybeReattach('update');

            // Re-init file state
            this._resetState();
            this._state.vpsId = t.vps_id;

            // Context-aware ROM slot for tables that run through a built
            // set: show the expected set / SD-card image and check dropped
            // files against it (same guidance + match line as import).
            fetch(`/api/tools/spike/status/${tableId}`)
                .then(res => res.json())
                .then(st => {
                    if (st && st.relevant && st.expected && st.expected.set) {
                        this._state.spikeExpected = st.expected;
                        this._state.spikeSetInfo = st.set_info || null;
                        if (Array.isArray(st.spike_index)) this._state.spikeIndex = st.spike_index;
                        this._updateRomGuidance([]);
                        this._updateRomMatchIndicator();
                        this._syncRomSpikeExtra(st && st.set_info ? st.set_info : (st && st.expected ? st.expected : null));
                    }
                })
                .catch(() => { });

            // If matched to VPS, fetch metadata to show guidance links
            if (t.vps_id) {
                fetch(`/api/vps/${t.vps_id}`)
                    .then(res => res.json())
                    .then(vps => {
                        if (vps.vpx_tables) this._updateVpxGuidance(vps.vpx_tables);
                        // ROM guidance deliberately NOT set from raw VPS
                        // data here: whether this table needs a ROM is
                        // decided by the table analysis below (which uses
                        // the table's own script, with its VPS entry
                        // merged in) — a VPS listing alone must not mark
                        // the ROM slot Required for ROM-free tables.
                        if (vps.altcolors) this._updateAltcolorGuidance(vps.altcolors);
                        if (vps.b2s) this._updateB2sGuidance(vps.b2s);
                        if (vps.altsound) this._updateAltSoundGuidance(vps.altsound);
                        if (vps.puppack) this._updatePupPackGuidance(vps.puppack);
                        if (vps.music) this._updateMusicGuidance(vps.music);
                    })
                    .catch(err => console.error('Failed to fetch VPS guidance for maintenance:', err));
            }

            // NEW: Also analyze existing table for local assets (ROMs, NVRAM, Patches)
            fetch(`/api/tables/${t.id}/analyze`)
                .then(res => res.json())
                .then(data => {
                    if (data.success) {
                        if (data.roms) this._updateRomGuidance(data.roms);
                        if (data.nvram) this._updateNvramGuidance(data.nvram);
                        if (data.patch_info && data.patch_info.patch_url) {
                            // Don't show auto-patch banner for existing table on initial load
                            // as requested by the user. Only show if replacing VPX.
                            // this._showVbsAutoPatch(data.patch_info.patch_url);
                        }
                        if (data.altcolors) this._updateAltcolorGuidance(data.altcolors);
                    }
                }).catch(err => console.error('Failed to analyze existing table:', err));

            // Bind events for slots
            const slotIds = ['vpx', 'b2s', 'rom', 'puppack', 'flexdmd', 'music', 'altsound', 'altcolor', 'vbs', 'ini'];
            slotIds.forEach(slotId => {
                const input = document.getElementById(`file-${slotId}`);
                if (!input) return;

                // Set allow folder attributes for relevant slots
                if (['puppack', 'flexdmd'].includes(slotId)) {
                    input.setAttribute('webkitdirectory', '');
                    input.setAttribute('directory', '');
                }
                input.setAttribute('multiple', '');

                input.addEventListener('change', async (e) => {
                    await this._setSlotFile(slotId, e.target.files);
                    this._updateAddFilesButton();
                });
                const slot = document.getElementById(`slot-${slotId}`);
                if (!slot) return;
                slot.addEventListener('dragover', (e) => { e.preventDefault(); e.stopPropagation(); slot.classList.add('dragover'); });
                slot.addEventListener('dragenter', (e) => { e.preventDefault(); e.stopPropagation(); slot.classList.add('dragover'); });
                slot.addEventListener('dragleave', (e) => { e.preventDefault(); e.stopPropagation(); if (!slot.contains(e.relatedTarget)) slot.classList.remove('dragover'); });
                slot.addEventListener('drop', async (e) => {
                    e.preventDefault(); e.stopPropagation(); slot.classList.remove('dragover');

                    let files = [];
                    // Check if it's a folder drop using DataTransferItem API
                    if (e.dataTransfer && e.dataTransfer.items && e.dataTransfer.items.length > 0) {
                        const items = e.dataTransfer.items;
                        let isFolderDrop = false;

                        // We only process folder drops for puppack, flexdmd, music, altsound, altcolor
                        if (['puppack', 'flexdmd', 'music', 'altsound', 'altcolor'].includes(slotId)) {
                            for (let i = 0; i < items.length; i++) {
                                const item = items[i].webkitGetAsEntry ? items[i].webkitGetAsEntry() : null;
                                if (item && item.isDirectory) {
                                    isFolderDrop = true;
                                    break;
                                }
                            }
                        }

                        if (isFolderDrop) {
                            Toast.info("Reading folder contents...");
                            files = await this._traverseFileTree(items);
                        } else {
                            files = e.dataTransfer.files;
                        }
                    } else {
                         files = e.dataTransfer?.files;
                    }

                    if (files && files.length > 0) {
                        await this._setSlotFile(slotId, files);
                        this._updateAddFilesButton();
                    }
                });
            });

            // Bind existing file removal
            document.querySelectorAll('.btn-remove-existing').forEach(btn => {
                btn.onclick = (e) => {
                    e.preventDefault();
                    e.stopPropagation();
                    const tag = btn.closest('.existing-file-tag');
                    const relPath = tag.dataset.relPath;

                    if (this._state.deletedFiles.includes(relPath)) {
                        this._state.deletedFiles = this._state.deletedFiles.filter(p => p !== relPath);
                        tag.classList.remove('to-delete');
                        btn.title = 'Mark for deletion';
                    } else {
                        this._state.deletedFiles.push(relPath);
                        tag.classList.add('to-delete');
                        btn.title = 'Undo delete';
                    }
                    this._updateAddFilesButton();
                };
            });

            // Bind ignore button
            const ignoreBtn = document.getElementById('btn-ignore-direct');
            if (ignoreBtn) {
                ignoreBtn.onclick = async () => {
                    try {
                        const res = await fetch(`/api/tables/${tableId}/ignore`, {
                            method: 'POST',
                            headers: { 'Content-Type': 'application/json' },
                            body: JSON.stringify({ version: t.latest_vps_version })
                        });
                        if (res.ok) {
                            Toast.success(`Ignored version ${t.latest_vps_version}`);
                            this.renderAddFiles(tableId);
                        }
                    } catch (e) {
                        Toast.error("Failed to ignore version");
                    }
                };
            }

            // Bind switch track button
            const switchBtn = document.getElementById('btn-switch-track');
            if (switchBtn) {
                switchBtn.onclick = async () => {
                    try {
                        // We use the VPS match API to update the vps_file_id
                        await fetch(`/api/vps/match/${tableId}`, {
                            method: 'POST',
                            headers: { 'Content-Type': 'application/json' },
                            body: JSON.stringify({
                                vps_id: t.vps_id,
                                vps_file_id: t.community_vps_file_id || t.community_vps_version_id, // we might need to return the ID too
                                name: t.display_name,
                                manufacturer: t.manufacturer,
                                year: t.year,
                                table_type: t.table_type,
                                ipdb_id: t.ipdb_id
                            })
                        });
                        Toast.success(`Switched track to version by ${t.community_vps_author}`);
                        this.renderAddFiles(tableId);
                    } catch (e) {
                        Toast.error("Failed to switch track");
                    }
                };
            }

            document.getElementById('btn-upload-files').onclick = () => this._doAddFiles(tableId);

        } catch (e) {
            document.getElementById('maintenance-content').innerHTML = `
                <div class="empty-state">
                    <div class="empty-state-title">Could not load table data</div>
                    <div class="empty-state-desc">${e.message}</div>
                </div>
            `;
        }
    },

    async _traverseFileTree(items) {
        const files = [];
        const readEntriesPromise = (dirReader) => {
            return new Promise((resolve, reject) => {
                dirReader.readEntries(resolve, reject);
            });
        };

        const traverse = async (entry, path = '') => {
            if (entry.isFile) {
                const file = await new Promise((resolve) => entry.file(resolve));
                // Add the relative path to the file object so the backend knows the structure
                Object.defineProperty(file, 'webkitRelativePath', {
                    value: path + file.name,
                    writable: false
                });
                files.push(file);
            } else if (entry.isDirectory) {
                const dirReader = entry.createReader();
                let entries = await readEntriesPromise(dirReader);
                while (entries.length > 0) {
                    for (const childEntry of entries) {
                        await traverse(childEntry, path + entry.name + '/');
                    }
                    entries = await readEntriesPromise(dirReader);
                }
            }
        };

        for (let i = 0; i < items.length; i++) {
            const item = items[i].webkitGetAsEntry ? items[i].webkitGetAsEntry() : null;
            if (item) {
                await traverse(item);
            } else if (items[i].getAsFile) {
                files.push(items[i].getAsFile());
            }
        }
        return files;
    },

    _updateAddFilesButton() {
        const btn = document.getElementById('btn-upload-files');
        if (!btn) return;
        const hasAnyStaged = this._state.b2sFile || (this._state.romFiles?.length > 0) || (this._state.puppackFile?.length > 0) || (this._state.flexdmdFile?.length > 0) ||
            (this._state.musicFile?.length > 0) || (this._state.altsoundFile?.length > 0) || (this._state.altcolorFile?.length > 0) || this._state.vpxFile || this._state.vbsFile || this._state.iniFile;
        const hasAnyDeleted = this._state.deletedFiles && this._state.deletedFiles.length > 0;
        btn.disabled = !(hasAnyStaged || hasAnyDeleted);
    },

    async _doAddFiles(tableId) {
        const backupRequested = !!document.getElementById('edit-backup-before')?.checked;

        const fileMap = {
            vpx: { files: this._state.vpxFile ? [this._state.vpxFile] : [], type: 'vpx' },
            b2s: { files: this._state.b2sFile ? [this._state.b2sFile] : [], type: 'backglass' },
            vbs: { files: this._state.vbsFile ? [this._state.vbsFile] : [], type: 'vbs' },
            ini: { files: this._state.iniFile ? [this._state.iniFile] : [], type: 'ini' },
            rom: { files: this._state.romFiles, type: 'rom' },
            puppack: { files: this._state.puppackFile ? (Array.isArray(this._state.puppackFile) ? this._state.puppackFile : [this._state.puppackFile]) : [], type: 'puppack' },
            flexdmd: { files: this._state.flexdmdFile ? (Array.isArray(this._state.flexdmdFile) ? this._state.flexdmdFile : [this._state.flexdmdFile]) : [], type: 'flexdmd' },
            music: { files: this._state.musicFile ? (Array.isArray(this._state.musicFile) ? this._state.musicFile : [this._state.musicFile]) : [], type: 'music' },
            altsound: { files: this._state.altsoundFile ? (Array.isArray(this._state.altsoundFile) ? this._state.altsoundFile : [this._state.altsoundFile]) : [], type: 'altsound' },
            altcolor: { files: this._state.altcolorFile ? (Array.isArray(this._state.altcolorFile) ? this._state.altcolorFile : [this._state.altcolorFile]) : [], type: 'altcolor' },
            nvram: { files: this._state.nvramFiles ? this._state.nvramFiles.filter(f => typeof f !== 'string') : [], type: 'nvram' },
        };

        const itemsToUpload = [];
        Object.values(fileMap).forEach(group => {
            (group.files || []).forEach(file => itemsToUpload.push({ file, type: group.type }));
        });
        const deletePaths = [...(this._state.deletedFiles || [])];

        const stages = [
            { key: 'snapshot', label: 'Create safety snapshot' },
            { key: 'cleanup', label: 'Remove old files' },
            { key: 'send', label: 'Send updated files' },
            { key: 'finish', label: 'Update library' },
        ];
        const card = this._createProgressCard({ title: 'Updating table', stages });
        card.show();
        const session = { cancelled: false, xhr: null };

        let jobId = null;
        let spikePipeline = null;

        try {
            // ── Server phases: snapshot, then cleanup. The job then
            // waits while this page sends the files. ──
            const begin = await apiFetch(`/api/upload/begin-update/${tableId}`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    backup: backupRequested,
                    label: `Pre-Edit Backup (${new Date().toLocaleString()})`,
                    delete_paths: deletePaths,
                    file_count: itemsToUpload.length,
                }),
            });
            if (!begin || begin.success === false || !begin.job_id) {
                throw new Error((begin && begin.error) || 'Could not start the update.');
            }
            jobId = begin.job_id;
            this._storeJobSession({ flow: 'update', jobId, phase: 'server', tableId });

            const ready = await this._pollJob(jobId, card, {
                stopWhen: (j) => j.phase === 'send',
                onJob: (j) => this._wireJobActions(card, j, jobId),
            });
            if (!ready) { card.showLostJobError(() => this._doAddFiles(tableId)); return; }
            if (ready.state === 'error') {
                this._clearJobSession();
                card.showJobError(ready, {
                    savedNote: 'The update did not start. Your table was not changed.',
                    onRetry: () => this._doAddFiles(tableId),
                });
                return;
            }
            if (ready.state === 'cancelled') {
                this._clearJobSession();
                card.showComplete({
                    heading: 'Update stopped',
                    partial: true,
                    lines: ['The update was stopped before any files were changed.'],
                    actions: [{ label: 'Close', kind: 'primary', onClick: () => card.destroy() }],
                });
                return;
            }
            card.setAction('cancel', null);
            const warnings = ready.warnings || [];

            // ── Send the files, one by one ──
            const failedFiles = [];
            let stoppedEarly = false;
            card.setAction('cancel', {
                label: 'Cancel', kind: 'danger',
                onClick: () => {
                    session.cancelled = true;
                    if (session.xhr) session.xhr.abort();
                },
            });
            if (itemsToUpload.length > 0) {
                const totalBytes = itemsToUpload.reduce((sum, x) => sum + (x.file.size || 0), 0);
                card.phaseKey = 'send';
                card.setActivity('Sending updated files');
                card.setBar({ fraction: 0 });
                let sentBytes = 0;
                let sentCount = 0;
                for (let i = 0; i < itemsToUpload.length; i++) {
                    if (session.cancelled) { stoppedEarly = true; break; }
                    const { file, type } = itemsToUpload[i];
                    card.setSub(`File ${i + 1} of ${itemsToUpload.length}: ${file.name} (${this._fmtBytes(sentBytes + (file.size || 0))} of ${this._fmtBytes(totalBytes)})`);
                    card.addDetail('u' + i, { name: file.name, status: 'active', size: this._fmtBytes(file.size || 0) });
                    const formData = new FormData();
                    formData.append('file_type', type);
                    formData.append('file', file);
                    formData.append('job_id', jobId);
                    const spikeKeyEl = document.getElementById('rom-spike-key');
                    if (spikeKeyEl && spikeKeyEl.value) formData.append('spike_key', spikeKeyEl.value);
                    const headers = {};
                    if (file.webkitRelativePath) headers['x-webkit-relative-path'] = encodeURIComponent(file.webkitRelativePath);
                    const base = sentBytes;
                    const p = window.uploadWithProgress(`/api/upload/file-to-table/${tableId}`, formData, {
                        headers,
                        onProgress: (e) => {
                            card.touch();
                            card.setBar({ fraction: totalBytes ? (base + (e.loaded || 0)) / totalBytes : 0 });
                        },
                    });
                    session.xhr = p.xhr;
                    try {
                        const data = await p;
                        if (data && data.spike_pipeline) spikePipeline = data.spike_pipeline;
                        if (data && data.success === false) throw new Error(data.error || 'Upload failed');
                        card.updateDetail('u' + i, { status: 'done' });
                        sentCount++;
                    } catch (e) {
                        if (e.aborted) { stoppedEarly = true; break; }
                        card.updateDetail('u' + i, { status: 'error' });
                        failedFiles.push(file.name);
                    }
                    session.xhr = null;
                    sentBytes += file.size || 0;
                }
                card.setStage('send', {
                    state: failedFiles.length ? 'error' : 'done',
                    fact: `${sentCount} of ${itemsToUpload.length} files`,
                });
            }
            card.setAction('cancel', null);

            // ── Refresh the library, then close the job ──
            card.phaseKey = 'finish';
            card.setStage('finish', { state: 'active' });
            card.setActivity('Updating library');
            card.setSub('Refreshing the table list so everything shows up');
            card.setBar({ indeterminate: true });
            card.touch();
            await fetch('/api/tables/scan', { method: 'POST' }).catch(() => { });
            card.setStage('finish', { state: 'done' });

            const allFailed = itemsToUpload.length > 0 && failedFiles.length === itemsToUpload.length;
            const outcome = allFailed ? 'error' : (stoppedEarly || failedFiles.length || warnings.length) ? 'partial' : 'complete';
            await apiFetch(`/api/jobs/${jobId}/finish`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ outcome, summary: 'Update finished from the Edit Files page.' }),
            }).catch(() => { });
            this._clearJobSession();

            if (allFailed) {
                card.showError({
                    message: 'None of the files could be sent.',
                    savedNote: 'Your existing table files were not replaced.',
                    technical: `Failed: ${failedFiles.join(', ')}`,
                    onRetry: () => this._doAddFiles(tableId),
                });
                return;
            }

            const lines = [];
            warnings.forEach(w => lines.push(w));
            if (stoppedEarly) lines.push('Stopped early. Files that were already sent stay in place.');
            if (failedFiles.length) lines.push(`These files could not be sent: ${failedFiles.join(', ')}.`);
            if (!lines.length) lines.push('Your changes are in place.');
            lines.push(`Total time ${card.elapsedText()}.`);
            card.showComplete({
                heading: outcome === 'partial' ? 'Update finished with a few gaps' : 'Update complete',
                partial: outcome === 'partial',
                lines,
                actions: [
                    { label: 'Done', kind: 'primary', onClick: () => this._finishUpdate(card, spikePipeline, tableId) },
                    { label: 'View table', kind: 'secondary', onClick: () => { card.destroy(); window.location.hash = `#upload-to/${tableId}`; } },
                ],
            });
        } catch (e) {
            this._clearJobSession();
            card.showError({
                message: e.message && e.message.includes('already running')
                    ? e.message
                    : 'Something went wrong while updating the table.',
                savedNote: jobId
                    ? 'Changes that were already sent stay in place.'
                    : 'The update did not start. Your table was not changed.',
                technical: e.message || String(e),
                onRetry: () => this._doAddFiles(tableId),
            });
        }
    },

    _finishUpdate(card, spikePipeline, tableId) {
        card.destroy();
        if (spikePipeline && Array.isArray(spikePipeline.parts_needed) && spikePipeline.parts_needed.length > 0) {
            this._showSpikePartsPrompt(spikePipeline.parts_needed, tableId);
            return;
        }
        // Game-code setup is silent on success; failures surface here.
        const spikeFailed = spikePipeline && !spikePipeline.success;
        const readinessGap = spikeFailed && spikePipeline.readiness && !spikePipeline.readiness.ready;
        if (spikeFailed) {
            this._handleSpikePipelineFailure(spikePipeline, document.getElementById('addfiles-spike-panel'));
        }
        // With a readiness gap, stay on this page so the drop area
        // above can be used; otherwise follow the usual flow.
        if (readinessGap) return;
        const hasPupPack = this._state.puppackFile && (!Array.isArray(this._state.puppackFile) || this._state.puppackFile.length > 0);
        const tableName = document.querySelector('.page-header .badge-neutral')?.nextSibling?.textContent?.trim() || 'this table';
        if (hasPupPack && tableId) {
            this._showPupPackPrompt(tableId, tableName);
        } else if (this._hasStagedPac()) {
            this._showPacPrompt(tableName, true);
        } else {
            window.location.hash = '#tables';
        }
    },
};
