// Knowledge (Error DB / Error Table Excel / Part↔YA) Alpine component.
// ย้ายมาจาก templates/knowledge.html (หน้า /knowledge เดิมถูกยุบรวมเข้า /documents).
// โหลดผ่าน <script defer> ก่อน alpine.min.js; ROOT มาจาก window.MTNBOT_ROOT.
// ใช้ global helper จาก _nav.html: window.showToast / confirmUI / manageTrap.
function knowledgeApp() {
    return {
        activeTab: 'errors',
        stats: {},
        modal: { show: false, type: '', editing: false, data: {} },

        // Error tab
        errorSearch: '', errorOffset: 0,
        errorFilter: { doc_type: '', brand: '', model: '' },
        errorSources: [],
        errorData: { total: 0, offset: 0, limit: 50, items: [] },

        // Part ↔ YA tab
        partyaSearch: '', partyaMissingOnly: false,
        partyaController: '',   // scope_key for the Part-YA tab ('' = global/T)
        partyaData: { total: 0, items: [] },
        yaQuery: '', yaResults: [],

        // Error Table (Excel) tab
        errorTable: { headers: [], rows: [], count: 0, sheet: '' },
        errorTableSearch: '', errorTableLoaded: false,

        // คลัง Controller (explorer)
        storeControllers: [], storeOpen: {}, storeAllOpen: false, storeCtrl: null,

        ROOT: (window.MTNBOT_ROOT || ''),

        async init() {
            this.loadCatalog();
            await Promise.all([this.loadStats(), this.loadErrorSources()]);
            await this.loadErrors();
        },

        async loadErrorSources() {
            try {
                const r = await fetch(this.ROOT + '/api/knowledge/errors/sources');
                this.errorSources = await r.json();
            } catch (e) { console.error(e); }
        },

        async loadStats() {
            try {
                const r = await fetch(this.ROOT + '/api/knowledge/stats');
                this.stats = await r.json();
            } catch (e) { console.error(e); }
        },

        // ─── Error Table (source Excel preview) ────────
        async loadErrorTable() {
            if (this.errorTableLoaded) return;
            if (!this.etSources.length) this.loadControllers();
            try {
                const u = `${this.ROOT}/api/knowledge/error-table`
                    + (this.etSource ? ('?controller=' + encodeURIComponent(this.etSource)) : '');
                const r = await fetch(u);
                if (r.ok) { this.errorTable = await r.json(); this.errorTableLoaded = true; }
            } catch (e) { console.error(e); }
        },
        etSource: '',
        etSources: [],
        uploading: false,
        uploadModal: { show: false, doc_type: '', brand: '', model: '', source_pdf: '', file: null, kind: 'error', mode: 'replace' },
        fileUrl(c, kind) { return this.ROOT + '/api/knowledge/error-table/file?controller=' + encodeURIComponent(c.scope_key) + '&kind=' + (kind || 'error'); },
        async loadControllers() {
            try {
                const r = await fetch(`${this.ROOT}/api/knowledge/controllers`);
                if (r.ok) this.etSources = (await r.json()).controllers || [];
            } catch (e) { console.error(e); }
        },
        switchSource() { this.errorTableLoaded = false; this.etController = ''; this.loadErrorTable(); },

        // ─── Controller helpers ───
        ctrlLabel(c) { return c ? [c.doc_type, c.brand, c.model].filter(Boolean).join(' / ') : ''; },
        ctrlOf(scope) { return (this.etSources || []).find(c => c.scope_key === scope) || null; },
        curErrorCtrl() { return this.ctrlOf(this.etSource); },
        curYaCtrl() { return this.ctrlOf(this.partyaController); },
        isLegacy(scope) { const c = this.ctrlOf(scope); return !!(c && c.legacy); },
        _defaultCtrl() {
            const list = this.etSources || [];
            return ((list.find(c => c.legacy)) || list[0] || {}).scope_key || '';
        },
        async openErrorPage() {
            this.activeTab = 'errortable';
            await this.loadControllers();
            if (!this.ctrlOf(this.etSource)) this.etSource = this._defaultCtrl();
            this.errorTableLoaded = false; await this.loadErrorTable();
        },
        switchErrorCtrl() { this.etController = ''; this.errorTableLoaded = false; this.loadErrorTable(); },
        async openYaPage() {
            this.activeTab = 'partya';
            await this.loadControllers();
            if (!this.ctrlOf(this.partyaController)) this.partyaController = this._defaultCtrl();
            this.partyaSearch = ''; await this.loadPartya();
        },
        async deleteCtrl(scope) {
            const c = this.ctrlOf(scope); if (!scope || !c) return;
            if (!await window.confirmUI(`ลบ Controller "${this.ctrlLabel(c)}" ?\nจะลบไฟล์ Error + YA และข้อมูล error_db ของ Controller นี้ (มีสำรอง .bak ไว้)`)) return;
            try {
                const r = await fetch(`${this.ROOT}/api/knowledge/controllers?controller=${encodeURIComponent(scope)}`, { method: 'DELETE' });
                const d = await r.json();
                if (!r.ok) throw new Error(d.detail || 'ลบไม่สำเร็จ');
                window.showToast('ลบ Controller เรียบร้อย', 'success');
                await this.loadControllers();
                if (this.etSource === scope) { this.etSource = this._defaultCtrl(); this.errorTableLoaded = false; }
                if (this.partyaController === scope) this.partyaController = this._defaultCtrl();
                if (this.activeTab === 'errortable') await this.loadErrorTable();
                if (this.activeTab === 'partya') await this.loadPartya();
                this.loadStats();
            } catch (e) { window.showToast(e.message || 'ลบไม่สำเร็จ', 'error'); }
        },
        openUploadFor(c, kind) { this.uploadModal = { show: true, doc_type: c.doc_type || '', brand: c.brand || '', model: c.model || '', source_pdf: '', file: null, kind: kind || 'error', mode: 'replace' }; },
        openUploadNew(kind) { this.uploadModal = { show: true, doc_type: '', brand: '', model: '', source_pdf: '', file: null, kind: kind || 'error', mode: 'replace' }; },
        openUpload() {
            const cur = this.etSources.find(c => c.scope_key === this.etSource);
            this.uploadModal = { show: true, doc_type: cur ? cur.doc_type : '', brand: cur ? cur.brand : '',
                model: cur ? cur.model : '', source_pdf: '', file: null };
        },
        async doUpload() {
            const m = this.uploadModal;
            if (!m.doc_type || !m.brand || !m.model || !m.file) {
                window.showToast('กรอก ประเภท/ยี่ห้อ/รุ่น และเลือกไฟล์', 'warn'); return;
            }
            this.uploading = true;
            try {
                const fd = new FormData();
                fd.append('file', m.file);
                fd.append('doc_type', m.doc_type); fd.append('brand', m.brand); fd.append('model', m.model);
                fd.append('kind', m.kind || 'error'); fd.append('mode', m.mode || 'replace');
                fd.append('source_pdf', m.source_pdf || '');
                const r = await fetch(`${this.ROOT}/api/knowledge/error-table/upload`, { method: 'POST', body: fd });
                const d = await r.json();
                if (!r.ok) throw new Error(d.detail || 'อัปโหลดไม่สำเร็จ');
                window.showToast(d.message || 'อัปโหลดเรียบร้อย', 'success');
                this.uploadModal.show = false;
                await this.loadControllers();
                if (d.scope_key) {
                    if ((m.kind || 'error') === 'ya') {
                        this.partyaController = d.scope_key; this.activeTab = 'partya'; await this.loadPartya();
                    } else {
                        this.etSource = d.scope_key; this.errorTableLoaded = false; this.activeTab = 'errortable'; await this.loadErrorTable();
                    }
                }
                this.loadStats();
            } catch (e) { window.showToast(e.message || 'อัปโหลดไม่สำเร็จ', 'error'); }
            this.uploading = false;
        },
        // PDF catalog → cascading dropdown เลือก controller (type → brand → model) ในโมดัล
        // อัปโหลด Excel. error table ระบุ controller ด้วย doc_type/brand/model (kind ของ PDF
        // ไม่เกี่ยวกับ error table).
        catalogTree: [],   // [{type, brands:[{brand, models:[...]}]}]
        async loadCatalog() {
            try {
                const r = await fetch(`${this.ROOT}/api/documents`);
                const tree = (await r.json()).tree || {};   // doc_type → brand → model → kind → files
                this.catalogTree = Object.keys(tree).sort().map(type => ({
                    type, brands: Object.keys(tree[type]).sort().map(brand => ({
                        brand, models: Object.keys(tree[type][brand]).sort()
                    }))
                }));
            } catch (e) { console.error(e); }
        },
        get upBrands() {
            const t = this.catalogTree.find(x => x.type === this.uploadModal.doc_type);
            return t ? t.brands : [];
        },
        get upModels() {
            const b = this.upBrands.find(x => x.brand === this.uploadModal.brand);
            return b ? b.models : [];
        },
        showAllCols: false,
        etController: '',
        etModal: { show: false, code: '', data: {}, saving: false },
        get etCols() {
            const h = this.errorTable.headers || [];
            if (this.showAllCols) return h;
            const key = ['Code', 'Category', 'Error_Message', 'Main_Cause', 'Countermeasure', 'Replacement_Parts_Candidate', 'Detail_PDF_Page'];
            const k = key.filter(c => h.includes(c));
            return k.length ? k : h;
        },
        get etControllers() {
            const s = new Set();
            (this.errorTable.rows || []).forEach(r => { if (r.Controller) s.add(String(r.Controller)); });
            return [...s];
        },
        get filteredErrorTable() {
            const q = (this.errorTableSearch || '').toLowerCase().trim();
            let rows = this.errorTable.rows || [];
            if (this.etController) rows = rows.filter(r => String(r.Controller || '') === this.etController);
            if (q) rows = rows.filter(row => Object.values(row).some(v => String(v == null ? '' : v).toLowerCase().includes(q)));
            return rows;
        },
        openEtRow(row) {
            this.etModal = { show: true, code: row.Code, data: { ...row }, saving: false, isNew: false };
        },
        openEtAdd() {
            const blank = {};
            (this.errorTable.headers || []).forEach(h => blank[h] = '');
            this.etModal = { show: true, code: '', data: blank, saving: false, isNew: true };
        },
        async saveEtRow() {
            const d = this.etModal.data, updates = {};
            Object.keys(d).forEach(k => { if (k !== 'Code') updates[k] = d[k]; });
            const code = this.etModal.isNew ? String(d.Code || '').trim() : this.etModal.code;
            if (this.etModal.isNew && !code) { this.showToast('ต้องใส่ Code', 'error'); return; }
            this.etModal.saving = true;
            try {
                const r = await fetch(`${this.ROOT}/api/knowledge/error-table/row`, {
                    method: this.etModal.isNew ? 'POST' : 'PUT', headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ code, updates, controller: this.etSource || '' })
                });
                if (!r.ok) { const e = await r.json(); throw new Error(e.detail); }
                this.etModal.show = false;
                this.showToast(this.etModal.isNew ? `เพิ่ม ${code} แล้ว — เขียนลง Excel + อัปเดต error_db` : 'บันทึกแล้ว — อัปเดต error_db ให้แชตใช้ด้วย', 'success');
                this.errorTableLoaded = false; await this.loadErrorTable();
            } catch (e) { this.showToast(e.message || 'บันทึกไม่สำเร็จ', 'error'); }
            this.etModal.saving = false;
        },

        // ─── Error CRUD ────────────────────────────────
        async loadErrors() {
            try {
                let url = `${this.ROOT}/api/knowledge/errors?search=${encodeURIComponent(this.errorSearch)}&offset=${this.errorOffset}&limit=50`;
                if (this.errorFilter.doc_type) url += `&doc_type=${encodeURIComponent(this.errorFilter.doc_type)}`;
                if (this.errorFilter.brand) url += `&brand=${encodeURIComponent(this.errorFilter.brand)}`;
                if (this.errorFilter.model) url += `&model=${encodeURIComponent(this.errorFilter.model)}`;
                const r = await fetch(url);
                this.errorData = await r.json();
            } catch (e) { console.error(e); }
        },

        openErrorModal(item = null) {
            this.modal = {
                show: true, type: 'error', editing: !!item,
                data: item ? { ...item } : { code: '', source: '', page: 0, context: '' }
            };
        },

        async saveError() {
            const d = this.modal.data;
            try {
                const url = this.modal.editing ? `${this.ROOT}/api/knowledge/errors/${d.code}` : `${this.ROOT}/api/knowledge/errors`;
                const method = this.modal.editing ? 'PUT' : 'POST';
                const r = await fetch(url, { method, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(d) });
                if (!r.ok) { const e = await r.json(); throw new Error(e.detail); }
                this.modal.show = false;
                this.showToast(this.modal.editing ? 'แก้ไขเรียบร้อย' : 'เพิ่มเรียบร้อย', 'success');
                await this.loadErrors();
                await this.loadStats();
            } catch (e) { this.showToast(e.message, 'error'); }
        },

        async deleteError(item) {
            const code = item.code;
            if (!await window.confirmUI(`ลบ Error Code "${code}" หรือไม่?`)) return;
            try {
                let url = `${this.ROOT}/api/knowledge/errors/${encodeURIComponent(code)}`;
                const q = [];
                if (item.doc_type) q.push('doc_type=' + encodeURIComponent(item.doc_type));
                if (item.brand) q.push('brand=' + encodeURIComponent(item.brand));
                if (item.model) q.push('model=' + encodeURIComponent(item.model));
                if (q.length) url += '?' + q.join('&');
                const r = await fetch(url, { method: 'DELETE' });
                if (!r.ok) throw new Error('Delete failed');
                this.showToast(`ลบ ${code} เรียบร้อย`, 'success');
                await this.loadErrors();
                await this.loadStats();
            } catch (e) { this.showToast(e.message, 'error'); }
        },

        // ─── Part ↔ YA ─────────────────────────────────
        async loadPartya() {
            if (!this.etSources.length) this.loadControllers();
            try {
                const ctl = this.partyaController ? ('&controller=' + encodeURIComponent(this.partyaController)) : '';
                const r = await fetch(`${this.ROOT}/api/knowledge/part-ya?search=${encodeURIComponent(this.partyaSearch)}${ctl}`);
                const d = await r.json();
                if (this.partyaMissingOnly) d.items = d.items.filter(it => !it.ya);
                this.partyaData = d;
            } catch (e) { console.error(e); }
        },
        openPartyaModal(item = null) {
            this.yaQuery = ''; this.yaResults = [];
            this.modal = { show: true, type: 'partya', editing: !!item,
                data: item ? { ...item } : { candidate: '', ya: '', note: '' } };
        },
        async searchYa() {
            if ((this.yaQuery || '').trim().length < 2) { this.yaResults = []; return; }
            try {
                const r = await fetch(`${this.ROOT}/api/knowledge/part-ya/search-ya?q=${encodeURIComponent(this.yaQuery)}`);
                this.yaResults = await r.json();
            } catch (e) { this.yaResults = []; }
        },
        pickYa(r) { this.modal.data.ya = r.ya; this.yaResults = []; this.yaQuery = ''; },
        async savePartya() {
            const d = this.modal.data;
            if (!d.candidate) { this.showToast('ต้องมีชื่ออะไหล่', 'error'); return; }
            try {
                const r = await fetch(`${this.ROOT}/api/knowledge/part-ya`, {
                    method: 'POST', headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ candidate: d.candidate, ya: d.ya || '', note: d.note || '', controller: this.partyaController || '' })
                });
                if (!r.ok) { const e = await r.json(); throw new Error(e.detail); }
                this.modal.show = false;
                this.showToast('บันทึกเรียบร้อย', 'success');
                await this.loadPartya();
            } catch (e) { this.showToast(e.message, 'error'); }
        },
        async importErrorTable() {
            if (!await window.confirmUI('รีเฟรชข้อมูล Error + Part↔YA จากแหล่งข้อมูลในระบบ?\n(อ่านจากไฟล์ที่อยู่ในเครื่องแล้ว — ไม่ต้องอัปโหลด · YA ที่กรอกไว้จะไม่หาย)')) return;
            try {
                const r = await fetch(`${this.ROOT}/api/knowledge/import-error-table`, { method: 'POST' });
                if (!r.ok) { const e = await r.json(); throw new Error(e.detail || 'refresh failed'); }
                const d = await r.json();
                this.showToast(`รีเฟรชแล้ว: ${d.updated || 0} error · ${d.part_candidates || 0} อะไหล่`, 'success');
                await this.loadPartya(); await this.loadStats(); await this.loadErrors();
            } catch (e) { this.showToast(e.message, 'error'); }
        },

        // ─── Helpers ───────────────────────────────────
        showToast(msg, type = 'success') { window.showToast(msg, type); },
    };
}
