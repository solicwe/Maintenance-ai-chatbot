// Settings page Alpine component — extracted from templates/settings.html.
// Loaded via <script defer> BEFORE alpine.min.js (x-data="settingsPage()" on <body>).
// window.MTNBOT_ROOT is set by a small inline bootstrap in settings.html.
// LOCAL-ONLY: chat / embed / vision all run on the self-hosted AI server.
const ROOT = (window.MTNBOT_ROOT || '');

        function settingsPage() {
            return {
                // Local AI status + params (models live in config; endpoint/key from env).
                ai: {
                    chat_model: '', embed_model: '', vision_model: '',
                    base_url: '', base_url_from_env: false, api_key_set: false,
                    searxng_url: '', temperature: 0, max_tokens: 4000, db_local_exists: false,
                },
                search: { web_enabled: false, web_mode: 'always' },
                images: { refs_mode: 'auto', max_refs: 10, vision_verify: false },

                saving: false,
                testing: false,
                rebuilding: false,
                rebuildPct: 0,
                rebuildStage: '',
                savingSearch: false,
                savingImages: false,
                // Inline messages (shown next to each section's buttons)
                msgLLM: { text: '', ok: true },
                msgTest: { text: '', ok: true },
                msgSearch: { text: '', ok: true },
                msgImages: { text: '', ok: true },
                msgPrompt: { text: '', ok: true },
                // Prompt editor
                promptTab: 'detailed',
                promptConcise: '',
                promptDetailed: '',
                savingPrompts: false,
                defaultStyle: 'detailed',

                async init() {
                    await this.loadSettings();
                    await this.loadPrompts();
                    // Re-attach to an in-flight rebuild started before navigation.
                    try {
                        const p = await (await fetch(ROOT + '/api/documents/rebuild/progress')).json();
                        if (p && p.running) { this.rebuildPct = p.percent || 0; this._pollRebuild(); }
                    } catch (e) { /* no job running */ }
                },

                async loadSettings() {
                    try {
                        const res = await fetch(ROOT + '/api/settings');
                        const data = await res.json();
                        if (data.ai) this.ai = { ...this.ai, ...data.ai };
                        if (data.search) this.search = data.search;
                        if (data.images) this.images = data.images;
                    } catch (e) {
                        this.msgLLM = { text: 'โหลดการตั้งค่าไม่สำเร็จ', ok: false };
                    }
                },

                // Save generation params (temperature / max_tokens).
                async saveLLM() {
                    this.saving = true; this.msgLLM = { text: '', ok: true };
                    try {
                        const res = await fetch(ROOT + '/api/settings/llm', {
                            method: 'PUT', headers: { 'Content-Type': 'application/json' },
                            body: JSON.stringify({ temperature: this.ai.temperature, max_tokens: this.ai.max_tokens })
                        });
                        const data = await res.json();
                        this.msgLLM = { text: data.message || (res.ok ? 'บันทึกแล้ว' : 'บันทึกไม่สำเร็จ'), ok: res.ok && data.status === 'success' };
                    } catch (e) { this.msgLLM = { text: 'บันทึกไม่สำเร็จ', ok: false }; }
                    this.saving = false;
                },

                async testConnection() {
                    this.testing = true; this.msgTest = { text: '', ok: true };
                    try {
                        const res = await fetch(ROOT + '/api/settings/test-connection', { method: 'POST' });
                        const data = await res.json();
                        this.msgTest = { text: data.message || (data.status === 'success' ? 'ทดสอบผ่าน' : 'ทดสอบไม่ผ่าน'), ok: data.status === 'success' };
                    } catch (e) { this.msgTest = { text: 'ทดสอบไม่ผ่าน', ok: false }; }
                    this.testing = false;
                },

                async saveImages() {
                    this.savingImages = true; this.msgImages = { text: '', ok: true };
                    try {
                        const res = await fetch(ROOT + '/api/settings/images', {
                            method: 'PUT', headers: { 'Content-Type': 'application/json' },
                            body: JSON.stringify({ refs_mode: this.images.refs_mode, max_refs: Number(this.images.max_refs), vision_verify: this.images.vision_verify })
                        });
                        const data = await res.json();
                        this.msgImages = { text: data.message || (res.ok ? 'บันทึกแล้ว' : 'บันทึกไม่สำเร็จ'), ok: res.ok && data.status === 'success' };
                    } catch (e) { this.msgImages = { text: 'บันทึกไม่สำเร็จ', ok: false }; }
                    this.savingImages = false;
                },

                async saveSearch() {
                    this.savingSearch = true; this.msgSearch = { text: '', ok: true };
                    try {
                        const res = await fetch(ROOT + '/api/settings/search', {
                            method: 'PUT', headers: { 'Content-Type': 'application/json' },
                            body: JSON.stringify({ web_enabled: this.search.web_enabled, web_mode: this.search.web_mode })
                        });
                        const data = await res.json();
                        this.msgSearch = { text: data.message || (res.ok ? 'บันทึกแล้ว' : 'บันทึกไม่สำเร็จ'), ok: res.ok && data.status === 'success' };
                    } catch (e) { this.msgSearch = { text: 'บันทึก Web Search ไม่สำเร็จ', ok: false }; }
                    this.savingSearch = false;
                },

                async _pollRebuild() {
                    const stageLabel = { scanning: 'กำลังสแกนไฟล์', loading: 'กำลังโหลด PDF', embedding: 'กำลังฝังข้อมูล (embedding)', done: 'เสร็จสิ้น' };
                    this.rebuilding = true;
                    await new Promise((resolve) => {
                        const timer = setInterval(async () => {
                            try {
                                const p = await (await fetch(ROOT + '/api/documents/rebuild/progress')).json();
                                this.rebuildPct = p.percent || 0;
                                this.rebuildStage = stageLabel[p.stage] || p.stage || '';
                                if (p.done || !p.running) {
                                    clearInterval(timer);
                                    this.msgLLM = p.error ? { text: 'Rebuild ไม่สำเร็จ: ' + p.error, ok: false } : { text: 'Rebuild เรียบร้อย ✓', ok: true };
                                    resolve();
                                }
                            } catch (e) { /* keep polling */ }
                        }, 1000);
                    });
                    this.rebuilding = false;
                },

                async rebuildVectorDB() {
                    if (!await window.confirmUI('Rebuild ดัชนีค้นหา (db_local) ใหม่ทั้งหมด?\nอาจใช้เวลาสักครู่')) return;
                    this.rebuilding = true; this.rebuildPct = 0; this.rebuildStage = 'เริ่ม...';
                    this.msgLLM = { text: '', ok: true };
                    try {
                        const res = await fetch(ROOT + '/api/documents/rebuild', { method: 'POST' });
                        const data = await res.json();
                        if (!res.ok) throw new Error(data.detail || 'rebuild failed');
                        await this._pollRebuild();
                    } catch (e) {
                        this.msgLLM = { text: 'Rebuild ไม่สำเร็จ: ' + e.message, ok: false };
                        this.rebuilding = false;
                    }
                },

                async loadPrompts() {
                    try {
                        const res = await fetch(ROOT + '/api/settings/prompts');
                        const data = await res.json();
                        this.promptDetailed = data.detailed || '';
                        this.promptConcise = data.concise || '';
                        this.defaultStyle = (data.default_style === 'concise') ? 'concise' : 'detailed';
                        this.promptTab = this.defaultStyle;
                    } catch (e) { console.warn('Failed to load prompts:', e); }
                },

                async savePrompts() {
                    this.savingPrompts = true; this.msgPrompt = { text: '', ok: true };
                    try {
                        const res = await fetch(ROOT + '/api/settings/prompts', {
                            method: 'PUT', headers: { 'Content-Type': 'application/json' },
                            body: JSON.stringify({ detailed: this.promptDetailed, concise: this.promptConcise })
                        });
                        const data = await res.json();
                        this.msgPrompt = { text: data.message || (res.ok ? 'บันทึกแล้ว' : 'บันทึกไม่สำเร็จ'), ok: res.ok && data.status === 'success' };
                    } catch (e) { this.msgPrompt = { text: 'บันทึก Prompt ไม่สำเร็จ', ok: false }; }
                    this.savingPrompts = false;
                },

                async resetPrompts() {
                    if (!await window.confirmUI('Reset Prompt กลับเป็นค่าเริ่มต้น?')) return;
                    try {
                        const res = await fetch(ROOT + '/api/settings/prompts/reset', { method: 'POST' });
                        const data = await res.json();
                        this.promptDetailed = data.detailed || '';
                        this.promptConcise = data.concise || '';
                        this.msgPrompt = { text: 'Reset Prompt เรียบร้อย', ok: true };
                    } catch (e) { this.msgPrompt = { text: 'Reset ไม่สำเร็จ', ok: false }; }
                }
            }
        }
