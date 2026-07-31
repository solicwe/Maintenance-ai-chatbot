// Documents admin page Alpine component — extracted from templates/documents.html.
// Loaded via <script defer> BEFORE alpine.min.js (x-data="documentManager()").
// window.MTNBOT_ROOT is set by a small inline bootstrap in documents.html.
// โครงใหม่: brand → model → kind (Manual/Knowledge) → category → ไฟล์ + tag ต่อไฟล์.
const ROOT = (window.MTNBOT_ROOT || '');

        // Smooth height-collapse directive: x-vcollapse="<boolean expr>".
        // Animates the element's height open AND closed. (The CSS grid 0fr trick
        // doesn't collapse in every renderer, so we drive height in JS.)
        document.addEventListener('alpine:init', () => {
            Alpine.directive('vcollapse', (el, { expression }, { evaluateLater, effect }) => {
                const getVal = evaluateLater(expression);
                el.style.overflow = 'hidden';
                let init = false;
                effect(() => getVal(show => {
                    if (!init) {
                        init = true;
                        el.style.height = show ? 'auto' : '0px';
                        requestAnimationFrame(() => { el.style.transition = 'height 300ms ease-in-out'; });
                        return;
                    }
                    if (show) {
                        el.style.height = el.scrollHeight + 'px';
                        const onEnd = (e) => {
                            if (e.target === el && e.propertyName === 'height') {
                                el.style.height = 'auto';          // let nested content resize freely
                                el.removeEventListener('transitionend', onEnd);
                            }
                        };
                        el.addEventListener('transitionend', onEnd);
                    } else {
                        el.style.height = el.getBoundingClientRect().height + 'px';
                        void el.offsetHeight;                       // reflow so the next set animates
                        el.style.height = '0px';
                    }
                }));
            });
        });

        function documentManager() {
            return {
                // Form — `files` เป็น array (อัปหลายไฟล์พร้อมกัน แชร์ type/brand/model/kind/category).
                form: { doc_type: '', brand: '', model: '', kind: 'Manual', category: '', tag: '', files: [] },
                uploadDone: 0,        // progress counter while multi-uploading
                uploadTotal: 0,
                uploading: false,
                refreshing: false,
                processing: false,
                scanning: false,
                rebuilding: false,
                rebuildPct: 0,
                rebuildStage: '',
                processPct: 0,
                processStage: '',
                scanPct: 0,
                scanStage: '',
                processingId: null,
                statusMessage: '',
                statusType: 'success',
                showUpload: false,    // upload form lives in a modal opened from the toolbar

                // Document list
                documents: [],
                tree: {},
                collections: [],
                viewMode: 'list',         // default to the table (see every file at a glance)
                expanded: {},
                search: '',
                kindFilter: 'all',        // 'all' | 'Manual' | 'Knowledge'  (ตัวกรองมุมมอง)

                // meta จาก /api/documents/meta
                kinds: ['Manual', 'Knowledge'],
                catByKind: {},            // { Manual:[...], Knowledge:[...] }
                tags: [],                 // รายการ tag ทั้งหมด (ตั้งต่อไฟล์ในตาราง)

                // Master data (type/brand/model curated lists; category ตายตัวตาม kind)
                masterTypes: [],
                masterBrands: [],
                masterModels: [],
                existingModels: [],

                masterConfig: {
                    type: { field: 'doc_type', api: 'types', store: 'masterTypes', label: 'ประเภทเอกสาร (Type)' },
                    brand: { field: 'brand', api: 'brands', store: 'masterBrands', label: 'ยี่ห้อ (Brand)' },
                    model: { field: 'model', api: 'models', store: 'masterModels', label: 'รุ่น (Model)' },
                },

                masterModal: {
                    show: false,
                    kind: 'brand',
                    title: '',
                    items: [],
                    newValue: '',
                    status: '',
                    statusType: 'success',
                },

                // หมวดของ kind ที่เลือกในฟอร์มอัปโหลด
                get categories() {
                    return this.catByKind[this.form.kind] || [];
                },
                // ลำดับหมวดสำหรับจัดกลุ่มในต้นไม้ (รวมทุก kind ตามลำดับที่กำหนด)
                get catOrder() {
                    let o = [];
                    for (const k of this.kinds) o = o.concat(this.catByKind[k] || []);
                    return o;
                },

                get pendingCount() {
                    return this.documents.filter(d => d.status !== 'processed').length;
                },
                get processedCount() {
                    return this.documents.filter(d => d.status === 'processed').length;
                },
                get modelCount() {
                    const s = new Set();
                    this.documents.forEach(d => s.add((d.doc_type || '') + '|' + (d.brand || '') + '|' + (d.model || '')));
                    return s.size;
                },

                // ไฟล์ที่ตรงกับ search + ตัวกรอง Manual/Knowledge.
                get filteredDocuments() {
                    const q = (this.search || '').trim().toLowerCase();
                    return this.documents.filter(d => {
                        if (this.kindFilter !== 'all' && (d.kind || 'Manual') !== this.kindFilter) return false;
                        if (!q) return true;
                        return [d.filename, d.doc_type, d.brand, d.model, d.kind, d.category, d.tag]
                            .some(v => (v || '').toString().toLowerCase().includes(q));
                    });
                },
                // ต้นไม้ doc_type → brand → model → kind → [files] จากรายการที่กรองแล้ว.
                get filteredTree() {
                    const t = {};
                    this.filteredDocuments.forEach(d => {
                        const ty = d.doc_type || '—', br = d.brand || '—', mo = d.model || '—', ki = d.kind || 'Manual';
                        t[ty] = t[ty] || {};
                        t[ty][br] = t[ty][br] || {};
                        t[ty][br][mo] = t[ty][br][mo] || {};
                        t[ty][br][mo][ki] = t[ty][br][mo][ki] || [];
                        t[ty][br][mo][ki].push(d);
                    });
                    return t;
                },
                // Flatten a tree node down to its file list.
                _filesOf(node) {
                    if (Array.isArray(node)) return node;
                    let out = [];
                    for (const k in node) out = out.concat(this._filesOf(node[k]));
                    return out;
                },
                typeCounts(node) {
                    const files = this._filesOf(node);
                    const processed = files.filter(f => f.status === 'processed').length;
                    return { total: files.length, processed, pending: files.length - processed };
                },

                async init() {
                    await Promise.all([this.loadDocuments(), this.loadMasterData(), this.loadMeta()]);
                },

                async loadMeta() {
                    try {
                        const res = await fetch(ROOT + '/api/documents/meta');
                        const d = await res.json();
                        this.kinds = d.kinds || ['Manual', 'Knowledge'];
                        this.catByKind = d.categories || {};
                        this.tags = d.tags || [];
                        if (!this.form.category) this.form.category = (this.catByKind[this.form.kind] || [])[0] || '';
                    } catch (e) {
                        console.error('Failed to load documents meta:', e);
                    }
                },
                // เปลี่ยน kind → รีเซ็ตหมวดเป็นตัวแรกของ kind นั้น
                onKindChange() {
                    this.form.category = (this.catByKind[this.form.kind] || [])[0] || '';
                },

                async loadMasterData() {
                    try {
                        const res = await fetch(ROOT + '/api/master-data');
                        const data = await res.json();
                        this.masterTypes = data.types || [];
                        this.masterBrands = data.brands || [];
                        this.masterModels = data.models || [];
                        this.updateModelsAutocomplete();
                    } catch (e) {
                        console.error('Failed to load master data:', e);
                    }
                },

                async refreshDocs() {
                    this.refreshing = true;
                    try { await this.loadDocuments(); } finally { this.refreshing = false; }
                    this.scrollToList();
                },
                scrollToList() {
                    const el = document.getElementById('doc-list');
                    if (el) el.scrollIntoView({ behavior: 'smooth', block: 'start' });
                },

                async loadDocuments() {
                    try {
                        const res = await fetch(ROOT + '/api/documents');
                        const data = await res.json();
                        this.documents = data.documents || [];
                        this.tree = data.tree || {};
                        this.collections = data.collections || [];
                        this.updateModelsAutocomplete();
                        // ค่าเริ่มต้น: กางทุกกลุ่ม brand/model/kind/category ครั้งแรกที่เห็น
                        this.documents.forEach(d => {
                            const ty = d.doc_type || '—', br = d.brand || '—', mo = d.model || '—', ki = d.kind || 'Manual', cat = d.category || '(ไม่มีหมวด)';
                            const kb = ty + '-' + br, km = kb + '-' + mo, kk = km + '-' + ki, kc = kk + '-' + cat;
                            if (this.expanded['ty-' + ty] === undefined) this.expanded['ty-' + ty] = true;
                            if (this.expanded['br-' + kb] === undefined) this.expanded['br-' + kb] = true;
                            if (this.expanded['mo-' + km] === undefined) this.expanded['mo-' + km] = true;
                            if (this.expanded['ki-' + kk] === undefined) this.expanded['ki-' + kk] = true;
                            if (this.expanded['cat-' + kc] === undefined) this.expanded['cat-' + kc] = true;
                        });
                    } catch (e) {
                        console.error('Failed to load documents:', e);
                    }
                },

                updateModelsAutocomplete() {
                    const models = new Set(this.masterModels);
                    this.documents.forEach(d => { if (d.model) models.add(d.model); });
                    this.existingModels = [...models].sort();
                },

                // ─── Master Data Modal (brand/model) ─────────
                openMasterModal(kind) {
                    const cfg = this.masterConfig[kind];
                    if (kind === 'model') this.updateModelsAutocomplete();
                    this.masterModal = {
                        show: true,
                        kind,
                        title: cfg.label,
                        items: kind === 'model' ? [...this.existingModels] : [...this[cfg.store]],
                        newValue: '',
                        status: '',
                        statusType: 'success',
                    };
                },

                _applyMasterList(kind, list) {
                    const cfg = this.masterConfig[kind];
                    this[cfg.store] = list;
                    if (kind === 'model') {
                        this.updateModelsAutocomplete();
                        this.masterModal.items = [...this.existingModels];
                    } else {
                        this.masterModal.items = list;
                    }
                },

                async addMasterItem() {
                    const v = this.masterModal.newValue.trim();
                    if (!v) return;
                    const cfg = this.masterConfig[this.masterModal.kind];
                    try {
                        const res = await fetch(`${ROOT}/api/master-data/${cfg.api}`, {
                            method: 'POST',
                            headers: { 'Content-Type': 'application/json' },
                            body: JSON.stringify({ value: v }),
                        });
                        const data = await res.json();
                        if (res.ok) {
                            this._applyMasterList(this.masterModal.kind, data[cfg.api]);
                            this.masterModal.newValue = '';
                            this.masterModal.status = `เพิ่ม "${v}" เรียบร้อย`;
                            this.masterModal.statusType = 'success';
                        } else {
                            this.masterModal.status = data.detail || 'เกิดข้อผิดพลาด';
                            this.masterModal.statusType = 'error';
                        }
                    } catch (e) {
                        this.masterModal.status = 'การเชื่อมต่อล้มเหลว';
                        this.masterModal.statusType = 'error';
                    }
                    setTimeout(() => { this.masterModal.status = ''; }, 3000);
                },

                async deleteMasterItem(value) {
                    const kind = this.masterModal.kind;
                    const cfg = this.masterConfig[kind];
                    if (kind === 'model' && !this.masterModels.includes(value)) {
                        this.masterModal.status = 'รุ่นนี้มาจากเอกสารที่อัปโหลด — ลบที่นี่ไม่ได้ (แก้ที่เอกสารแทน)';
                        this.masterModal.statusType = 'error';
                        setTimeout(() => { this.masterModal.status = ''; }, 3000);
                        return;
                    }
                    if (!await window.confirmUI(`ลบ "${value}" หรือไม่?`)) return;
                    try {
                        const res = await fetch(`${ROOT}/api/master-data/${cfg.api}/${encodeURIComponent(value)}`, { method: 'DELETE' });
                        const data = await res.json();
                        if (res.ok) {
                            this._applyMasterList(kind, data[cfg.api]);
                            if (this.form[cfg.field] === value) this.form[cfg.field] = '';
                            this.masterModal.status = `ลบ "${value}" เรียบร้อย`;
                            this.masterModal.statusType = 'success';
                        } else {
                            this.masterModal.status = data.detail || 'ลบไม่สำเร็จ';
                            this.masterModal.statusType = 'error';
                        }
                    } catch (e) {
                        this.masterModal.status = 'การเชื่อมต่อล้มเหลว';
                        this.masterModal.statusType = 'error';
                    }
                    setTimeout(() => { this.masterModal.status = ''; }, 3000);
                },

                // ─── Rename ไฟล์/โฟลเดอร์ → สะท้อนลงดิสก์ ──────
                docPath(id) {
                    const d = this.documents.find(x => x.id === id);
                    return d ? (d.file_path || '') : '';
                },
                async renamePath(target, isDir, curName) {
                    if (!target) { this.showStatus('ไม่พบ path ของรายการนี้', 'error'); return; }
                    const nn = window.prompt(`เปลี่ยนชื่อ${isDir ? 'โฟลเดอร์' : 'ไฟล์'} "${curName}" เป็น:`, curName);
                    if (nn === null) return;
                    const v = nn.trim();
                    if (!v || v === curName) return;
                    try {
                        const fd = new FormData();
                        fd.append('target', target);
                        fd.append('new_name', v);
                        const res = await fetch(ROOT + '/api/documents/rename', { method: 'POST', body: fd });
                        const data = await res.json();
                        if (res.ok) {
                            this.showStatus(data.message || 'เปลี่ยนชื่อเรียบร้อย', 'success');
                            await this.loadDocuments();
                        } else {
                            this.showStatus(data.detail || 'เปลี่ยนชื่อไม่สำเร็จ', 'error');
                        }
                    } catch (e) {
                        this.showStatus('การเชื่อมต่อล้มเหลว', 'error');
                    }
                },

                // ─── Tag ต่อไฟล์ (ตั้งในตาราง) ────────────────
                async setDocTag(docId, tag) {
                    try {
                        const fd = new FormData();
                        fd.append('tag', tag || '');
                        const res = await fetch(`${ROOT}/api/documents/${docId}/tag`, { method: 'POST', body: fd });
                        if (res.ok) {
                            await this.loadDocuments();
                        } else {
                            const data = await res.json();
                            this.showStatus(data.detail || 'ตั้ง tag ไม่สำเร็จ', 'error');
                        }
                    } catch (e) {
                        this.showStatus('การเชื่อมต่อล้มเหลว', 'error');
                    }
                },

                // ─── Process Single Document ─────────────────
                async processDoc(docId, filename) {
                    this.processingId = docId;
                    try {
                        const res = await fetch(`${ROOT}/api/documents/${docId}/process`, { method: 'POST' });
                        const data = await res.json();
                        if (res.ok) {
                            this.showStatus(`ประมวลผล ${filename} เรียบร้อย (${data.chunks} chunks)`, 'success');
                            await this.loadDocuments();
                        } else {
                            this.showStatus(data.detail || 'ประมวลผลไม่สำเร็จ', 'error');
                        }
                    } catch (e) {
                        this.showStatus('การเชื่อมต่อล้มเหลว', 'error');
                    } finally {
                        this.processingId = null;
                    }
                },

                // ─── Process All Pending / Scan (poll shared progress) ──
                async _pollJob(kind) {
                    const stageLabel = { scanning: 'กำลังสแกนไฟล์', loading: 'กำลังโหลด PDF', embedding: 'กำลังฝังข้อมูล (embedding)', done: 'เสร็จสิ้น' };
                    await new Promise((resolve) => {
                        const timer = setInterval(async () => {
                            try {
                                const p = await (await fetch(ROOT + '/api/documents/rebuild/progress')).json();
                                const pct = p.percent || 0;
                                const stage = stageLabel[p.stage] || p.stage || '';
                                if (kind === 'process') { this.processPct = pct; this.processStage = stage; }
                                else { this.scanPct = pct; this.scanStage = stage; }
                                if (p.done || !p.running) {
                                    clearInterval(timer);
                                    if (p.error) this.showStatus('ล้มเหลว: ' + p.error, 'error');
                                    else { this.showStatus(p.message || 'เสร็จสิ้น ✓', 'success'); await this.loadDocuments(); }
                                    resolve();
                                }
                            } catch (e) { /* keep polling */ }
                        }, 800);
                    });
                },

                async processAllPending() {
                    this.processing = true; this.processPct = 0; this.processStage = 'เริ่ม...';
                    this.statusMessage = '';
                    try {
                        const res = await fetch(ROOT + '/api/documents/process-pending', { method: 'POST' });
                        const data = await res.json();
                        if (!res.ok) { this.showStatus(data.detail || 'เกิดข้อผิดพลาด', 'error'); return; }
                        if (data.status === 'running') { this.showStatus(data.message, 'error'); return; }
                        await this._pollJob('process');
                    } catch (e) {
                        this.showStatus('การเชื่อมต่อล้มเหลว', 'error');
                    } finally {
                        this.processing = false;
                    }
                },

                async scanNewFiles() {
                    this.scanning = true; this.scanPct = 0; this.scanStage = 'เริ่ม...';
                    this.statusMessage = '';
                    try {
                        const res = await fetch(ROOT + '/api/documents/scan-new', { method: 'POST' });
                        const data = await res.json();
                        if (!res.ok) { this.showStatus(data.detail || 'เกิดข้อผิดพลาด', 'error'); return; }
                        if (data.status === 'running') { this.showStatus(data.message, 'error'); return; }
                        await this._pollJob('scan');
                    } catch (e) {
                        this.showStatus('การเชื่อมต่อล้มเหลว', 'error');
                    } finally {
                        this.scanning = false;
                    }
                },

                // ─── Upload / Delete ──────────────────────────
                handleFileSelect(event) {
                    const picked = Array.from(event.target.files || []);
                    const pdfs = picked.filter(f => f.type === 'application/pdf' || /\.pdf$/i.test(f.name));
                    const rejected = picked.length - pdfs.length;

                    const key = f => f.name + '|' + f.size;
                    const seen = new Set(this.form.files.map(key));
                    pdfs.forEach(f => { if (!seen.has(key(f))) { this.form.files.push(f); seen.add(key(f)); } });

                    if (rejected > 0) this.showStatus('ข้ามไฟล์ที่ไม่ใช่ PDF ' + rejected + ' ไฟล์', 'error');
                    event.target.value = '';
                },

                removeFile(i) {
                    this.form.files.splice(i, 1);
                },

                get totalUploadSize() {
                    return this.form.files.reduce((s, f) => s + f.size, 0);
                },

                async uploadDocument() {
                    if (!this.form.doc_type || !this.form.brand || !this.form.model || !this.form.kind || !this.form.files.length) return;

                    this.uploading = true;
                    this.statusMessage = '';
                    this.uploadTotal = this.form.files.length;
                    this.uploadDone = 0;
                    const ok = [], failed = [];

                    for (const file of [...this.form.files]) {
                        try {
                            const formData = new FormData();
                            formData.append('file', file);
                            formData.append('doc_type', this.form.doc_type);
                            formData.append('brand', this.form.brand);
                            formData.append('model', this.form.model);
                            formData.append('kind', this.form.kind);
                            formData.append('category', this.form.category || '');
                            formData.append('tag', this.form.tag || '');

                            const res = await fetch(ROOT + '/api/documents/upload', { method: 'POST', body: formData });
                            const data = await res.json();
                            if (res.ok) ok.push(file.name);
                            else failed.push(`${file.name}: ${data.detail || 'ผิดพลาด'}`);
                        } catch (e) {
                            failed.push(`${file.name}: การเชื่อมต่อล้มเหลว`);
                        }
                        this.uploadDone++;
                    }

                    if (failed.length === 0) {
                        this.showStatus(`อัปโหลดสำเร็จ ${ok.length} ไฟล์ (รอประมวลผล)`, 'success');
                        this.form.files = [];
                        if (this.$refs.fileInput) this.$refs.fileInput.value = '';
                        this.showUpload = false;
                    } else {
                        this.showStatus(`สำเร็จ ${ok.length}/${this.uploadTotal} — ล้มเหลว: ${failed.join(' · ')}`, 'error');
                        const failedNames = new Set(failed.map(s => s.split(':')[0]));
                        this.form.files = this.form.files.filter(f => failedNames.has(f.name));
                    }
                    await this.loadDocuments();
                    this.uploading = false;
                    if (ok.length) this.scrollToList();
                },

                async deleteDoc(docId, filename) {
                    if (!await window.confirmUI(`ลบเอกสาร "${filename}" หรือไม่?\nจะลบทั้งไฟล์และข้อมูลใน vector database`)) return;

                    try {
                        const res = await fetch(`${ROOT}/api/documents/${docId}`, { method: 'DELETE' });
                        if (res.ok) {
                            this.showStatus(`ลบ ${filename} เรียบร้อย`, 'success');
                            await this.loadDocuments();
                        } else {
                            const data = await res.json();
                            this.showStatus(data.detail || 'ลบไม่สำเร็จ', 'error');
                        }
                    } catch (e) {
                        this.showStatus('การเชื่อมต่อล้มเหลว', 'error');
                    }
                },

                async rebuildDatabase() {
                    if (!await window.confirmUI('สร้างฐานข้อมูลใหม่ทั้งหมด?\nจะลบ vector database เดิมและสร้างใหม่จากเอกสารทั้งหมด (แยก collection ต่อ manual)')) return;

                    this.rebuilding = true; this.rebuildPct = 0; this.rebuildStage = 'เริ่ม...';
                    const base = ROOT + '';
                    const stageLabel = { scanning: 'กำลังสแกนไฟล์', loading: 'กำลังโหลด PDF', embedding: 'กำลังฝังข้อมูล (embedding)', done: 'เสร็จสิ้น' };
                    try {
                        const res = await fetch(base + '/api/documents/rebuild', { method: 'POST' });
                        const data = await res.json();
                        if (!res.ok) { this.showStatus(data.detail || 'Rebuild ล้มเหลว', 'error'); this.rebuilding = false; return; }
                        await new Promise((resolve) => {
                            const timer = setInterval(async () => {
                                try {
                                    const p = await (await fetch(base + '/api/documents/rebuild/progress')).json();
                                    this.rebuildPct = p.percent || 0;
                                    this.rebuildStage = stageLabel[p.stage] || p.stage || '';
                                    if (p.done || !p.running) {
                                        clearInterval(timer);
                                        if (p.error) this.showStatus('Rebuild ล้มเหลว: ' + p.error, 'error');
                                        else { this.showStatus('Rebuild เรียบร้อย ✓', 'success'); await this.loadDocuments(); }
                                        resolve();
                                    }
                                } catch (e) { /* keep polling */ }
                            }, 1000);
                        });
                    } catch (e) {
                        this.showStatus('การเชื่อมต่อล้มเหลว', 'error');
                    } finally {
                        this.rebuilding = false;
                    }
                },

                toggleExpand(key) {
                    this.expanded[key] = !this.expanded[key];
                },
                isOpen(key) {
                    return this.search ? true : !!this.expanded[key];
                },
                treeExpanded: true,
                toggleExpandAll() {
                    this.treeExpanded = !this.treeExpanded;
                    this.expandAll(this.treeExpanded);
                },
                // กาง/ยุบทุกโหนด (brand/model/kind/category) ในต้นไม้ที่กรองแล้วทีเดียว.
                expandAll(open) {
                    const t = this.filteredTree;
                    for (const ty in t) {
                        this.expanded['ty-' + ty] = open;
                        for (const br in t[ty]) {
                            const kb = ty + '-' + br;
                            this.expanded['br-' + kb] = open;
                            for (const mo in t[ty][br]) {
                                const km = kb + '-' + mo;
                                this.expanded['mo-' + km] = open;
                                for (const ki in t[ty][br][mo]) {
                                    const kk = km + '-' + ki;
                                    this.expanded['ki-' + kk] = open;
                                    this.groupByCategory(t[ty][br][mo][ki]).forEach(g => {
                                        this.expanded['cat-' + kk + '-' + g.category] = open;
                                    });
                                }
                            }
                        }
                    }
                },

                showStatus(msg, type) {
                    this.statusMessage = msg;
                    this.statusType = type;
                    setTimeout(() => { this.statusMessage = ''; }, 5000);
                },

                formatFileSize(bytes) {
                    if (bytes < 1024) return bytes + ' B';
                    if (bytes < 1048576) return (bytes / 1024).toFixed(1) + ' KB';
                    return (bytes / 1048576).toFixed(1) + ' MB';
                },

                formatDate(isoStr) {
                    if (!isoStr) return '';
                    const d = new Date(isoStr);
                    return d.toLocaleDateString('th-TH', { day: 'numeric', month: 'short', year: '2-digit' })
                        + ' ' + d.toLocaleTimeString('th-TH', { hour: '2-digit', minute: '2-digit' });
                },

                // จัดกลุ่มไฟล์ของ kind หนึ่งตามหมวด (category) เรียงตาม catOrder.
                groupByCategory(files) {
                    const order = this.catOrder;
                    const groups = {};
                    (files || []).forEach(f => {
                        const c = f.category || '(ไม่มีหมวด)';
                        (groups[c] = groups[c] || []).push(f);
                    });
                    return Object.keys(groups)
                        .sort((a, b) => {
                            const ia = order.indexOf(a), ib = order.indexOf(b);
                            return (ia < 0 ? 99 : ia) - (ib < 0 ? 99 : ib);
                        })
                        .map(c => ({ category: c, items: groups[c] }));
                },

                // สีประจำ Tag แต่ละชนิด (badge). ใช้สตริงคลาสเต็ม เพราะ Tailwind purge สแกนไฟล์ .js นี้.
                tagBadgeClass(tag) {
                    const map = {
                        'Flow Chart':     'bg-sky-100 text-sky-700',
                        'Matrix':         'bg-amber-100 text-amber-700',
                        'Wiring Diagram': 'bg-emerald-100 text-emerald-700',
                        'Mechanism':      'bg-fuchsia-100 text-fuchsia-700',
                        'Exploded View':  'bg-orange-100 text-orange-700',
                    };
                    return map[tag] || 'bg-gray-100 text-gray-600';
                },
            }
        }
