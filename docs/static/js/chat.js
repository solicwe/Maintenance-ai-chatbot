// Chat page Alpine component — extracted from templates/index.html (maintainability).
// Loaded via <script defer> placed BEFORE alpine.min.js so maintenanceAI() exists
// when Alpine initialises the page (x-data="maintenanceAI()" on <body>).
// Server-injected values arrive via window.MTNBOT_* set by a small inline bootstrap
// in index.html — static JS files are NOT processed by Jinja.
const ROOT = (window.MTNBOT_ROOT || '');

        let _msgSeq = 0;
        const _nextMsgId = () => ++_msgSeq;  // monotonic unique ids (Date.now() can collide within 1ms)
        function maintenanceAI() {
            return {
                messages: [],
                input: '',
                answerStyle: 'detailed',   // 'concise' | 'detailed' — actual default set in init() from localStorage / server setting
                imagesMode: 'auto',    // 'auto' | 'all' | 'off' (manual page refs)
                imagesMaxRefs: 10,     // max page images to show; 0 = ไม่จำกัด (from /settings)
                failedImg: {},         // url -> true; broken images, hidden from thumbnails AND lightbox
                loading: false,
                streaming: false,
                stickToBottom: true,   // auto-scroll only while the user is parked near the bottom (lets them scroll up to read mid-stream)
                status: { online: true },
                lightbox: { open: false, images: [], index: 0 },
                _touchX: 0,

                // Image attach (vision): staged image is sent to the chat so the
                // AI can see it and answer follow-up questions about it.
                imagePreview: '',
                pendingImage: '',
                ocrMessage: '',
                ocrError: false,

                // Manual filter
                manuals: [],
                processedDocs: [],
                allDocs: [],
                manualFilter: '',
                equipment: new URLSearchParams(window.location.search).get('equipment') || '',
                urlDocType: new URLSearchParams(window.location.search).get('doc_type') || '',
                urlBrand: new URLSearchParams(window.location.search).get('brand') || '',
                urlModel: new URLSearchParams(window.location.search).get('model') || '',
                faqHidden: false,
                folderAskOpen: false,
                folderCtrl: null,   // controller picked in รวม (all-manual) mode
                commonAsks: [
                    { label: 'คืออะไร', q: 'error code นี้คืออะไร' },
                    { label: 'วิธีซ่อม', q: 'วิธีการซ่อม/แก้ไข' },
                    { label: 'ประวัติการซ่อม', q: 'ประวัติการซ่อม' },
                    { label: 'ตรวจสอบเบื้องต้น', q: 'ขั้นตอนการตรวจสอบเบื้องต้น' },
                ],

                // Back URL when in equipment-scoped chat (MC pages were removed →
                // fall back to home).
                get mcBackUrl() {
                    return ROOT + '/';
                },

                // FAQ — dynamic from API, random per manual scope
                faqItems: [],
                faqDefaultItems: [
                    { label: 'Error Code', q: 'ช่วยอธิบาย error code ที่ขึ้นหน้าจอ' },
                    { label: 'ตรวจสอบเบื้องต้น', q: 'ขั้นตอนการตรวจสอบเบื้องต้น' },
                    { label: 'เครื่องไม่ทำงาน', q: 'เครื่องไม่ทำงาน ไม่มี response สาเหตุอะไรได้บ้าง' },
                    { label: 'Alarm Reset', q: 'วิธี reset alarm' },
                    { label: 'PM Checklist', q: 'PM checklist รายการตรวจสอบประจำ' },
                ],

                get faqList() {
                    return this.faqItems.length > 0 ? this.faqItems : this.faqDefaultItems;
                },

                async loadFaq() {
                    try {
                        const m = this.selectedManual;
                        const params = new URLSearchParams();
                        if (m) {
                            params.set('doc_type', m.doc_type);
                            params.set('brand', m.brand);
                            params.set('model', m.model);
                        } else if (this.urlDocType) {
                            params.set('doc_type', this.urlDocType);
                            if (this.urlBrand) params.set('brand', this.urlBrand);
                            if (this.urlModel) params.set('model', this.urlModel);
                        }
                        params.set('count', '6');
                        const res = await fetch(ROOT + '/api/faq?' + params.toString());
                        const data = await res.json();
                        if (data.faq && data.faq.length > 0) {
                            this.faqItems = data.faq;
                        } else {
                            this.faqItems = [];
                        }
                    } catch (e) {
                        console.warn('FAQ load error:', e);
                        this.faqItems = [];
                    }
                },

                get selectedManual() {
                    if (!this.manualFilter) return null;
                    return this.manuals.find(m => m.value === this.manualFilter) || null;
                },

                // Category folders for the "ขอคู่มือ" picker — derived LIVE from the
                // catalog, scoped to the chosen controller. So any newly-uploaded
                // folder (Manual / Knowledge / a custom category) shows up here too,
                // instead of a fixed hard-coded list.
                get folderCats() {
                    const m = this.folderCtrl || this.selectedManual;
                    const docs = m
                        ? this.allDocs.filter(d => d.doc_type === m.doc_type && d.brand === m.brand && d.model === m.model)
                        : this.allDocs;
                    const cats = [...new Set(docs.map(d => d.category).filter(Boolean))].sort();
                    return [{ cat: '', label: 'ทั้งหมด' }, ...cats.map(c => ({ cat: c, label: c }))];
                },

                // Number of processed manual PDFs in scope: the selected controller's
                // docs (e.g. T Controller → 7), or all of them when searching รวม.
                get retrievedCount() {
                    const m = this.selectedManual;
                    if (!m) return this.processedDocs.length;
                    return this.processedDocs.filter(d =>
                        d.doc_type === m.doc_type && d.brand === m.brand && d.model === m.model).length;
                },

                // Greeting shown on first load AND after clearing history (so a cleared
                // chat looks exactly like a fresh one, not a "ล้างประวัติ" notice).
                greetMessage() {
                    const base = 'สวัสดีครับ! ผมเป็นผู้เชี่ยวชาญด้านการซ่อมบำรุงครับ';
                    const tail = 'กรุณากรอกรหัสข้อผิดพลาดหรืออธิบายปัญหาที่เกิดขึ้นครับ';
                    const m = this.selectedManual;
                    if (this.equipment && m) return `${base}\n\nเครื่องจักร: **${this.equipment}**\nManual: **${m.label}**\n\n${tail}`;
                    if (this.equipment) return `${base}\n\nกำลังดูข้อมูลเฉพาะ: **${this.equipment}**\n\n${tail}`;
                    if (m) return `${base}\n\nกำลังค้นหาจาก: **${m.label}**\n\n${tail}`;
                    return `${base}\n\nกำลังค้นหาจาก: **ทุกแหล่งข้อมูลของแชตรวม**\n\n${tail}`;
                },

                async init() {
                    // Default answer style: the user's own last choice (localStorage)
                    // wins; otherwise the server-configured default; otherwise 'detailed'.
                    try {
                        const saved = localStorage.getItem('mtnbot_answer_style');
                        this.answerStyle = (saved === 'concise' || saved === 'detailed')
                            ? saved : (window.MTNBOT_DEFAULT_STYLE || 'detailed');
                    } catch (e) { /* private mode / no storage → keep field default */ }
                    // Remember the user's style choice for next time.
                    this.$watch('answerStyle', v => {
                        try { localStorage.setItem('mtnbot_answer_style', v); } catch (e) {}
                    });
                    // Track whether the user is parked near the bottom of the chat.
                    // While they are, streaming auto-scrolls; once they scroll up to
                    // read, it stops fighting them until they return to the bottom.
                    const _mc = document.getElementById('messages');
                    if (_mc) _mc.addEventListener('scroll', () => {
                        this.stickToBottom = (_mc.scrollHeight - _mc.scrollTop - _mc.clientHeight) < 80;
                    }, { passive: true });

                    try {
                        await this.loadManuals();
                        if (this.urlDocType && this.urlBrand && this.urlModel) {
                            const key = `${this.urlDocType}|${this.urlBrand}|${this.urlModel}`;
                            if (this.manuals.find(m => m.value === key)) {
                                this.manualFilter = key;
                            }
                        }
                        await fetch(ROOT + '/api/clear-history', { method: 'POST' }).catch(() => {});
                        await this.loadFaq();
                        this.addMessage('bot', this.greetMessage());
                        this.checkHealth();
                        // Re-check health periodically so the Online/Offline badge
                        // updates without a page reload.
                        setInterval(() => this.checkHealth(), 20000);
                        // Prefill + auto-send a question handed over from the dashboard quick-ask (?q=).
                        const _q = new URLSearchParams(window.location.search).get('q');
                        if (_q && _q.trim()) { this.input = _q.trim(); this.$nextTick(() => this.sendMessage()); }
                    } catch (e) {
                        console.warn('Init error:', e);
                        this.addMessage('bot', 'สวัสดีครับ! กรุณากรอกรหัสข้อผิดพลาดหรืออธิบายปัญหาที่เกิดขึ้นครับ');
                    }
                },

                async loadManuals() {
                    try {
                        const res = await fetch(ROOT + '/api/documents');
                        const data = await res.json();
                        const docs = data.documents || [];
                        this.allDocs = docs;
                        this.processedDocs = docs.filter(d => d.status === 'processed');
                        // รายชื่อ controller สำหรับปุ่ม "ขอคู่มือ" = เอกสารทั้งหมดในแคตตาล็อก
                        // (ไม่ใช่เฉพาะ processed): การเปิดดูโฟลเดอร์/ไฟล์ PDF ไม่ต้องใช้ embedding
                        // ปุ่มจึงใช้ได้แม้ยังไม่ Process/Rebuild (retrievedCount ยังนับเฉพาะ processed)
                        const seen = new Set();
                        this.manuals = [];
                        for (const doc of docs) {
                            const key = `${doc.doc_type}|${doc.brand}|${doc.model}`;
                            if (seen.has(key)) continue;
                            seen.add(key);
                            this.manuals.push({
                                value: key,
                                label: `${doc.doc_type} / ${doc.brand} / ${doc.model}`,
                                doc_type: doc.doc_type,
                                brand: doc.brand,
                                model: doc.model,
                            });
                        }
                    } catch (e) {
                        console.error('Failed to load manuals:', e);
                    }
                },

                clearImage() {
                    this.imagePreview = '';
                    this.pendingImage = '';
                    this.ocrMessage = '';
                    this.ocrError = false;
                    if (this.$refs.imageInput) this.$refs.imageInput.value = '';
                },

                handleImageSelect(event) {
                    const file = event.target.files && event.target.files[0];
                    if (!file) return;
                    this.ocrMessage = '';
                    this.ocrError = false;

                    // Stage the image (as a data URL). It is sent to the chat with
                    // the next message so the AI can SEE it — and you can keep
                    // asking follow-up questions about the same image.
                    const reader = new FileReader();
                    reader.onload = () => {
                        const dataUrl = reader.result;
                        // Downscale very large phone photos: keeps enough detail to
                        // read error text accurately, but shrinks the upload + memory.
                        const img = new Image();
                        img.onload = () => {
                            try {
                                const MAX = 1600;
                                let w = img.width, h = img.height;
                                if (w > MAX || h > MAX) {
                                    const ratio = Math.min(MAX / w, MAX / h);
                                    w = Math.round(w * ratio);
                                    h = Math.round(h * ratio);
                                }
                                const canvas = document.createElement('canvas');
                                canvas.width = w;
                                canvas.height = h;
                                canvas.getContext('2d').drawImage(img, 0, 0, w, h);
                                const out = canvas.toDataURL('image/jpeg', 0.92);
                                this.pendingImage = out;
                                this.imagePreview = out;
                            } catch (e) {
                                this.pendingImage = dataUrl;
                                this.imagePreview = dataUrl;
                            }
                        };
                        img.onerror = () => {
                            this.pendingImage = dataUrl;
                            this.imagePreview = dataUrl;
                        };
                        img.src = dataUrl;
                    };
                    reader.onerror = () => {
                        this.ocrError = true;
                        this.ocrMessage = 'อ่านไฟล์รูปภาพไม่สำเร็จ';
                    };
                    reader.readAsDataURL(file);
                    if (this.$refs.imageInput) this.$refs.imageInput.value = '';
                },

                async sendMessage() {
                    if ((!this.input.trim() && !this.pendingImage) || this.loading) return;

                    const userMessage = this.input.trim();
                    const image = this.pendingImage || '';

                    // Show the user's message bubble (with the attached image, if any).
                    this.messages.push({
                        id: _nextMsgId(),
                        sender: 'user',
                        content: userMessage,
                        type: 'normal',
                        image: image || undefined,
                        time: new Date().toLocaleTimeString('th-TH', { hour: '2-digit', minute: '2-digit' })
                    });
                    // The user just sent → jump to the bottom and re-arm sticky
                    // auto-scroll for the incoming answer.
                    this.stickToBottom = true;
                    setTimeout(() => {
                        const c = document.getElementById('messages');
                        if (c) c.scrollTop = c.scrollHeight;
                    }, 50);

                    this.input = '';
                    this.pendingImage = '';
                    this.imagePreview = '';
                    this.loading = true;
                    this.faqHidden = true;

                    try {
                        const payload = { query: userMessage, style: this.answerStyle };
                        if (image) {
                            payload.image = image;
                        }
                        if (this.equipment) {
                            payload.equipment = this.equipment;
                        }
                        const m = this.selectedManual;
                        if (m) {
                            payload.doc_type = m.doc_type;
                            payload.brand = m.brand;
                            payload.model = m.model;
                        }

                        const response = await fetch(ROOT + '/api/chat/stream', {
                            method: 'POST',
                            headers: { 'Content-Type': 'application/json' },
                            body: JSON.stringify(payload)
                        });

                        // Surface server errors (429 rate-limit / 413 too-large / 401 expired /
                        // 5xx). The error body is JSON {detail}, NOT an SSE stream, so without this
                        // guard the parse loop below silently drops it and leaves an empty bubble.
                        if (!response.ok || !response.body) {
                            let detail = 'เกิดข้อผิดพลาดในการเชื่อมต่อ กรุณาลองใหม่ครับ';
                            if (response.status === 429) detail = 'ถามถี่เกินไป กรุณารอสักครู่แล้วลองใหม่ครับ';
                            else if (response.status === 413) detail = 'คำขอใหญ่เกินไป (รูปใหญ่เกินกำหนด)';
                            else if (response.status === 401) detail = 'เซสชันหมดอายุ กรุณาเข้าสู่ระบบใหม่ครับ';
                            try { const j = await response.json(); if (j && j.detail) detail = j.detail; } catch (e) {}
                            this.addMessage('bot', detail, 'error');
                            return;
                        }

                        // Create a placeholder bot message for streaming
                        this.messages.push({
                            id: _nextMsgId(),
                            sender: 'bot',
                            content: '',
                            type: 'ai_response',
                            time: new Date().toLocaleTimeString('th-TH', { hour: '2-digit', minute: '2-digit' })
                        });
                        const msgIdx = this.messages.length - 1;
                        let accumulated = '';

                        this.streaming = true;
                        const reader = response.body.getReader();
                        const decoder = new TextDecoder();
                        let buffer = '';
                        let streamDone = false;

                        while (true) {
                            const { done, value } = await reader.read();
                            if (done) break;

                            buffer += decoder.decode(value, { stream: true });
                            const lines = buffer.split('\n');
                            buffer = lines.pop();

                            for (const line of lines) {
                                if (!line.startsWith('data: ')) continue;
                                const raw = line.slice(6);
                                if (raw === '[DONE]') { streamDone = true; break; }

                                try {
                                    const evt = JSON.parse(raw);
                                    if (evt.type === 'token') {
                                        accumulated += evt.content;
                                        this.messages[msgIdx].content = accumulated;
                                    } else if (evt.type === 'troubleshooting') {
                                        this.messages[msgIdx].content = evt.content;
                                        this.messages[msgIdx].type = 'troubleshooting';
                                    } else if (evt.type === 'manual_search') {
                                        // Store raw context; formatMessage() escapes + formats it safely at render.
                                        this.messages[msgIdx].content = evt.content;
                                        this.messages[msgIdx].type = 'manual_search';
                                    } else if (evt.type === 'no_info' || evt.type === 'error') {
                                        this.messages[msgIdx].content = evt.content;
                                        this.messages[msgIdx].type = evt.type;
                                    } else if (evt.type === 'sources') {
                                        // Manual pages actually retrieved -> render their images reliably.
                                        this.messages[msgIdx].sources = evt.items || [];
                                    } else if (evt.type === 'manual_folder') {
                                        // A controller's manual folder: clickable PDF links.
                                        this.messages[msgIdx].content = evt.content;
                                        this.messages[msgIdx].type = 'manual_folder';
                                        this.messages[msgIdx].folder = evt.items || [];
                                    }
                                    // No "status" branch — backend no longer sends text statuses;
                                    // an empty bubble shows the typing-dots animation instead.
                                } catch (e) { /* skip parse errors */ }
                            }

                            // Auto-scroll while streaming — but ONLY if the user is
                            // still parked near the bottom. If they scrolled up to
                            // read earlier content, leave their position alone.
                            // Throttle via rAF so we scroll at most once per frame
                            // (setting scrollTop on every token caused the stutter).
                            if (this.stickToBottom && !this._scrollRAF) {
                                this._scrollRAF = requestAnimationFrame(() => {
                                    this._scrollRAF = null;
                                    const c = document.getElementById('messages');
                                    if (c && this.stickToBottom) c.scrollTop = c.scrollHeight;
                                });
                            }
                            if (streamDone) break;  // exit the read loop on [DONE]
                        }

                    } catch (error) {
                        console.error('Error:', error);
                        this.addMessage('bot', 'เกิดข้อผิดพลาดในการเชื่อมต่อ กรุณาลองใหม่ครับ', 'error');
                    } finally {
                        this.loading = false;
                        this.streaming = false;
                    }
                },

                async clearHistory() {
                    try {
                        await fetch(ROOT + '/api/clear-history', { method: 'POST' }).catch(() => {});
                        this.messages = [];
                        this.faqHidden = false;
                        // Show the same greeting as a fresh chat (not a "cleared" notice).
                        this.addMessage('bot', this.greetMessage());
                        // Refresh FAQ with new random set
                        this.loadFaq();
                    } catch (e) {
                        console.warn('Clear history error:', e);
                    }
                },

                // Escape HTML so model output can NEVER inject markup/script.
                // We add our own safe tags (tables/bold/img) AFTER this, so the
                // only "<"/">" left in the final string are the ones we control.
                _escapeHtml(s) {
                    return s.replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
                },

                // Clean Thai text glitches before rendering:
                //  - strip Private-Use-Area chars (garbage □ from PDF symbol-font extraction)
                //  - "เเ" (two SARA E) is always a broken "แ" (SARA AE)
                //  - collapse repeated identical tone/vowel marks the local model emits
                //    (e.g. "ข้้้อ" → "ข้อ"). Identical-mark repeats are never valid Thai.
                _sanitizeThai(s) {
                    if (typeof s !== 'string') return s;
                    var out = '', prev = -1;
                    for (var i = 0; i < s.length; i++) {
                        var c = s.charCodeAt(i);
                        if (c >= 0xE000 && c <= 0xF8FF) continue;        // strip PUA garbage glyphs
                        var isMark = (c === 0x0E31) || (c >= 0x0E34 && c <= 0x0E3A) || (c >= 0x0E47 && c <= 0x0E4E);
                        if (isMark && c === prev) continue;              // collapse repeated identical mark
                        out += s[i];
                        prev = isMark ? c : -1;
                    }
                    // SARA E + SARA E  ->  SARA AE (broken combining of the same vowel)
                    return out.split(String.fromCharCode(0x0E40, 0x0E40)).join(String.fromCharCode(0x0E41));
                },

                formatMessage(content) {
                    if (typeof content !== 'string') return content;
                    content = this._sanitizeThai(content);

                    // Diagram tokens are rendered as thumbnails below; hide the raw token.
                    content = content.replace(/\[Diagram:\s*[^\]]+\]/gi, '');

                    // SECURITY: neutralize any HTML in the model's answer first.
                    content = this._escapeHtml(content);

                    // Clean-up for weaker local models that ignore the prompt's format
                    // ban: drop horizontal-rule dividers (---, ___, ***) and demote
                    // Markdown headings (#, ##, ###) to bold — keeps answers tidy.
                    content = content.replace(/^[ \t]*([-_*])\1{2,}[ \t]*$/gm, '');
                    content = content.replace(/^[ \t]*#{1,6}[ \t]*(.+?)[ \t]*#*[ \t]*$/gm, '**$1**');
                    // Collapse the blank lines those removals can leave behind.
                    content = content.replace(/\n{3,}/g, '\n\n');

                    const lines = content.split('\n');
                    let result = [];
                    let inTable = false;
                    let tableRows = [];

                    for (let i = 0; i < lines.length; i++) {
                        const line = lines[i];
                        const trimmed = line.trim();

                        if (trimmed.startsWith('|') && trimmed.endsWith('|')) {
                            if (/^\|[\s\-:]+\|/.test(trimmed) && !trimmed.match(/[a-zA-Z0-9ก-๙]/)) {
                                if (!inTable) { inTable = true; }
                                continue;
                            }
                            if (!inTable) inTable = true;
                            tableRows.push(trimmed);
                            continue;
                        }

                        if (inTable && tableRows.length > 0) {
                            result.push(this._renderTable(tableRows));
                            tableRows = [];
                            inTable = false;
                        }

                        result.push(line);
                    }

                    if (tableRows.length > 0) {
                        result.push(this._renderTable(tableRows));
                    }

                    content = result.join('\n');

                    // SECURITY: only render SAME-ORIGIN ("/path", not "//host") images
                    // so a poisoned manual/web result can't beacon data to an external
                    // URL. Manual pages & diagrams render via their own same-origin path
                    // (pageRefs/diagramRefs), not here. External markdown images collapse
                    // to alt text; bare external image URLs are no longer auto-loaded.
                    content = content.replace(/!\[([^\]]*)\]\((\/(?!\/)[^\s)]+)\)/g,
                        '<img src="$2" alt="$1" class="my-2 max-w-full max-h-64 rounded border border-gray-200" loading="lazy">');
                    content = content.replace(/!\[([^\]]*)\]\([^)]*\)/g, '$1');

                    content = content.replace(/\n/g, '<br>');
                    content = content.replace(/\*\*(.*?)\*\*/g, '<strong>$1</strong>');
                    content = content.replace(/\*(.*?)\*/g, '<em>$1</em>');
                    content = content.replace(/\b([A-Z]\d{4})\b/g, '<span class="font-mono">$1</span>');
                    content = content.replace(/^•\s*(.+)$/gm, '<li class="ml-4">$1</li>');
                    content = content.replace(/^-\s*(.+)$/gm, '<li class="ml-4">$1</li>');
                    content = content.replace(/^(\d+)\.\s*(.+)$/gm, '<li class="ml-4 list-decimal">$1. $2</li>');

                    return content;
                },

                _renderTable(rows) {
                    if (rows.length === 0) return '';
                    const parseRow = (row) => row.split('|').filter((_, i, arr) => i > 0 && i < arr.length - 1).map(c => c.trim());
                    const headers = parseRow(rows[0]);
                    const dataRows = rows.slice(1).map(parseRow);

                    let html = '<div class="overflow-x-auto my-2 -mx-1"><table class="text-xs border border-gray-300 rounded-lg w-full">';
                    html += '<thead class="bg-orange-100"><tr>';
                    headers.forEach(h => { html += `<th class="px-2 sm:px-3 py-1.5 sm:py-2 text-left font-semibold text-gray-700 border-b border-gray-300 whitespace-nowrap">${h}</th>`; });
                    html += '</tr></thead><tbody>';
                    dataRows.forEach((cells, idx) => {
                        const bg = idx % 2 === 0 ? 'bg-white' : 'bg-gray-50';
                        html += `<tr class="${bg}">`;
                        cells.forEach(c => { html += `<td class="px-2 sm:px-3 py-1.5 sm:py-2 border-b border-gray-200 text-gray-700">${c}</td>`; });
                        html += '</tr>';
                    });
                    html += '</tbody></table></div>';
                    return html;
                },

                addMessage(sender, content, type = 'normal') {
                    this.messages.push({
                        id: _nextMsgId(),
                        sender,
                        content,
                        type,
                        time: new Date().toLocaleTimeString('th-TH', { hour: '2-digit', minute: '2-digit' })
                    });
                    setTimeout(() => {
                        const messagesContainer = document.getElementById('messages');
                        if (messagesContainer) messagesContainer.scrollTop = messagesContainer.scrollHeight;
                    }, 100);
                },

                // ── Response feedback (ADDED) ───────────────────────────────
                // Toggle a thumbs up/down rating on a bot message.
                pickRating(message, value) {
                    message.fbRating = (message.fbRating === value) ? '' : value;
                },

                // Find the user question that this bot message is answering.
                _priorQuestion(message) {
                    const idx = this.messages.findIndex(m => m.id === message.id);
                    for (let i = idx - 1; i >= 0; i--) {
                        if (this.messages[i].sender === 'user' && this.messages[i].content) {
                            return this.messages[i].content;
                        }
                    }
                    return '';
                },

                // Submit rating + optional comment to the backend, which logs it
                // and indexes it so the AI can learn from it on similar questions.
                async sendFeedback(message) {
                    const rating = message.fbRating || '';
                    const comment = (message.fbComment || '').trim();
                    if (!rating && !comment) return;
                    message.fbError = '';
                    try {
                        const res = await fetch(ROOT + '/api/feedback', {
                            method: 'POST',
                            headers: { 'Content-Type': 'application/json' },
                            body: JSON.stringify({
                                message_id: String(message.id),
                                rating,
                                comment,
                                question: this._priorQuestion(message),
                                answer: typeof message.content === 'string' ? message.content : ''
                            })
                        });
                        if (!res.ok) throw new Error(`HTTP ${res.status}`);
                        message.fbDone = true;
                    } catch (e) {
                        console.warn('Feedback error:', e);
                        message.fbError = 'ส่งความคิดเห็นไม่สำเร็จ กรุณาลองใหม่ครับ';
                    }
                },

                async checkHealth() {
                    try {
                        const response = await fetch(ROOT + '/api/health');
                        const data = await response.json();
                        this.status.online = data.status === 'healthy';
                        if (data.images_refs_mode) this.imagesMode = data.images_refs_mode;
                        if (typeof data.images_max_refs === 'number') this.imagesMaxRefs = data.images_max_refs;
                    } catch (error) {
                        this.status.online = false;
                    }
                },

                // Parse "[Source: file.pdf, Page N]" citations from an answer so the
                // chat can show the actual rendered manual pages as references.
                pageRefs(content) {
                    if (this.imagesMode === 'off' || typeof content !== 'string') return [];
                    // Lenient: matches "[Source: file.pdf, Page 205]" AND the
                    // error-DB style "Source: file.pdf, Page: 205" (optional
                    // brackets, optional colon after Page).
                    const re = /\[?\s*Source\s*:\s*([^,\]\n]+?\.pdf)\s*,\s*Page\s*:?\s*(\d+)\s*\]?/gi;
                    const seen = new Set(); const out = [];
                    let m;
                    while ((m = re.exec(content)) !== null) {
                        const file = m[1].trim();
                        const page = parseInt(m[2], 10);
                        const key = file + '|' + page;
                        if (!seen.has(key)) { seen.add(key); out.push({ file, page }); }
                    }
                    return this._capRefs(out);
                },

                // Apply the user's image-count cap: 'all' mode or max_refs=0 → no
                // limit; otherwise show up to imagesMaxRefs pages.
                _capRefs(out) {
                    if (this.imagesMode === 'all') return out;
                    const n = this.imagesMaxRefs;
                    return (n && n > 0) ? out.slice(0, n) : out;
                },

                // Page images to show: the pages the backend ACTUALLY retrieved
                // (message.sources — reliable) merged with any the model cited in text.
                pageImages(message) {
                    if (this.imagesMode === 'off') return [];
                    const out = [], seen = new Set();
                    const add = (file, page) => {
                        if (!file || !page) return;
                        const k = file + '|' + page;
                        if (seen.has(k)) return;
                        seen.add(k);
                        if (this.failedImg[this.pageImgUrl({ file, page })]) return;  // hide broken pages
                        out.push({ file, page });
                    };
                    // The backend sends an authoritative 'sources' event (always, even
                    // empty) with the verified reference pages. When it arrived, trust it
                    // ONLY — do not scrape the model's [Source:] text (page numbers there
                    // can be wrong/appendix). Fall back to scraping only if no event came
                    // at all (older/error paths leave message.sources undefined).
                    if (Array.isArray(message.sources)) {
                        message.sources.forEach(s => add(s.file, s.page));
                    } else if (typeof message.content === 'string') {
                        this.pageRefs(message.content).forEach(r => add(r.file, r.page));
                    }
                    return this._capRefs(out);
                },

                pageImgUrl(ref) {
                    return ROOT + '/api/manual/page-image?file=' + encodeURIComponent(ref.file) + '&page=' + ref.page;
                },
                manualFileUrl(file) {
                    return ROOT + '/api/manual/file?file=' + encodeURIComponent(file);
                },
                // Friendly short name for a manual file (drop ".pdf" + the trailing
                // "(doc-code)") so each page image shows WHICH manual it came from.
                manualLabel(file) {
                    if (!file) return '';
                    return String(file).replace(/\.pdf$/i, '').replace(/\s*\([^)]*\)\s*$/, '').trim() || String(file);
                },
                // Ask for a controller's manual folder (or one category). Fills the
                // input (does NOT auto-send). `manual` is the controller picked in รวม
                // (all-manual) mode; when a manual is selected its scope rides along in
                // sendMessage(). In รวม mode there is no scope, so we name the controller
                // in the text (m.model) so the backend can resolve it.
                askFolder(cat, manual) {
                    const m = manual || this.selectedManual;
                    const name = m ? (' ' + m.model) : '';
                    // Always lead with the "ขอคู่มือ" cue so the backend treats it as a
                    // folder browse for ANY category folder (incl. newly-added ones),
                    // then sends the literal category name for filtering.
                    this.fillInput(cat ? ('ขอคู่มือ ' + cat + name) : ('ขอคู่มือทั้งหมด' + name));
                    this.folderAskOpen = false;
                    this.folderCtrl = null;
                },
                // ขอไฟล์ที่ติด tag "Mechanism" ของ controller นี้ (คู่ขนานกับ askFolder;
                // ตอนนี้เปิดเฉพาะ Mechanism ก่อน). เติมข้อความให้ ไม่ auto-send.
                askMechanism(manual) {
                    const m = manual || this.selectedManual;
                    this.fillInput('ขอ Mechanism' + (m ? (' ' + m.model) : ''));
                    this.folderAskOpen = false;
                    this.folderCtrl = null;
                },
                // Group folder files by their sub-folder (category) for a tidy display.
                folderGroups(folder) {
                    const g = {};
                    (folder || []).forEach(f => { (g[f.category] = g[f.category] || []).push(f); });
                    return Object.keys(g).sort().map(c => ({ category: c, files: g[c] }));
                },
                imgBroke(url) { this.failedImg[url] = true; },  // hide a broken image from thumbnails AND lightbox
                errorCodeOf(message) {
                    // The error code from a bot answer (concise answers lead with it), for follow-up chips.
                    if (message.sender !== 'bot' || !message.content) return '';
                    const m = String(message.content).match(/\b[A-Z]\d{4}\b/);
                    return m ? m[0] : '';
                },
                followups(code) {
                    return [
                        { label: 'สาเหตุ', q: code + ' สาเหตุการเกิด' },
                        { label: 'วิธีซ่อม', q: code + ' วิธีซ่อม/แก้ไข' },
                        { label: 'ขออะไหล่', q: code + ' ขออะไหล่' },
                        { label: 'ประวัติ', q: code + ' ประวัติการซ่อม' },
                    ];
                },
                // Replace the input (used by the manual-folder ask, a complete request).
                fillInput(q) {
                    this.input = q;
                    this._focusInputEnd();
                },
                // Quick-ask chips: KEEP what the user already typed and append the chip
                // text (e.g. typed "d0974" + click ประวัติ → "d0974 ประวัติการซ่อม").
                // They do NOT auto-send — the user edits/sends when ready.
                appendInput(q) {
                    const cur = (this.input || '').trim();
                    this.input = cur ? (cur + ' ' + q) : q;
                    this._focusInputEnd();
                },
                _focusInputEnd() {
                    this.$nextTick(() => {
                        const el = this.$refs.chatInput;
                        if (el) { el.focus(); el.setSelectionRange(el.value.length, el.value.length); }
                    });
                },
                lastErrorCode() {
                    // The error code of the MOST RECENT bot answer (so chips track the
                    // current topic); '' when the latest answer isn't about an error.
                    for (let i = this.messages.length - 1; i >= 0; i--) {
                        const m = this.messages[i];
                        if (m.sender !== 'bot') continue;
                        if (!['ai_response', 'manual_search'].includes(m.type)) continue;
                        return this.errorCodeOf(m);
                    }
                    return '';
                },

                // ── Lightbox (in-app image viewer) ──────────────────────────
                // Collect every image shown under a message (manual pages + diagrams).
                imgUrls(message) {
                    const urls = [];
                    this.pageImages(message).forEach(r => urls.push(this.pageImgUrl(r)));
                    if (typeof message.content === 'string') this.diagramRefs(message.content).forEach(f => urls.push(this.diagramUrl(f)));
                    return urls;
                },
                openLightbox(images, index) {
                    if (!images || !images.length) return;
                    this.lightbox = { open: true, images: images, index: index || 0 };
                },
                closeLightbox() { this.lightbox.open = false; },
                lbNext() { const n = this.lightbox.images.length; if (n) this.lightbox.index = (this.lightbox.index + 1) % n; },
                lbPrev() { const n = this.lightbox.images.length; if (n) this.lightbox.index = (this.lightbox.index - 1 + n) % n; },
                lbTouchStart(e) { this._touchX = e.changedTouches[0].clientX; },
                lbTouchEnd(e) { const dx = e.changedTouches[0].clientX - this._touchX; if (Math.abs(dx) > 40) { if (dx < 0) this.lbNext(); else this.lbPrev(); } },

                // Parse "[Diagram: filename]" tokens → show the diagram images.
                diagramRefs(content) {
                    if (this.imagesMode === 'off' || typeof content !== 'string') return [];
                    const re = /\[Diagram:\s*([^\]]+?)\]/gi;
                    const seen = new Set(); const out = [];
                    let m;
                    while ((m = re.exec(content)) !== null) {
                        const file = m[1].trim();
                        if (file && !seen.has(file)) { seen.add(file); if (!this.failedImg[this.diagramUrl(file)]) out.push(file); }
                    }
                    return out;
                },

                diagramUrl(file) {
                    return ROOT + '/api/asset/diagram?file=' + encodeURIComponent(file);
                }
            }
        }
