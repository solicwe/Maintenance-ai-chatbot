/* ─────────────────────────────────────────────────────────────────────────────
 * Static demo shim — GitHub Pages build only.
 *
 * The real app is a FastAPI server. This file makes the SAME frontend run with
 * no backend by intercepting window.fetch and answering every /api/* call from
 * the in-memory fixtures below (including a simulated SSE chat stream).
 *
 * It is injected ONLY into the docs/ demo build by tools/build_demo.py and is
 * never loaded by the real application.
 * ────────────────────────────────────────────────────────────────────────── */
(function () {
    'use strict';

    // ── Demo fixtures ────────────────────────────────────────────────────────
    var DOCS = [
        { id: 'd1', filename: 'RC-2000 Troubleshooting Manual.pdf', doc_type: 'Robot Controller',
          brand: 'Kawasaki', model: 'T Controller', kind: 'Manual', category: 'Troubleshooting',
          tag: 'Flow Chart', status: 'processed', chunks: 812, uploaded_at: '2026-05-12T09:14:00',
          file_path: 'Documents/Robot Controller/Kawasaki/T Controller/Manual/Troubleshooting/RC-2000.pdf' },
        { id: 'd2', filename: 'RC-2000 Maintenance & Inspection.pdf', doc_type: 'Robot Controller',
          brand: 'Kawasaki', model: 'T Controller', kind: 'Manual', category: 'Maintenance',
          tag: 'Exploded View', status: 'processed', chunks: 431, uploaded_at: '2026-05-12T09:31:00',
          file_path: 'Documents/Robot Controller/Kawasaki/T Controller/Manual/Maintenance/RC-2000-MT.pdf' },
        { id: 'd3', filename: 'FR-A800 Instruction Manual.pdf', doc_type: 'Inverter',
          brand: 'Mitsubishi', model: 'FR-A800 Series', kind: 'Manual', category: 'Troubleshooting',
          tag: 'Matrix', status: 'processed', chunks: 1204, uploaded_at: '2026-05-18T13:02:00',
          file_path: 'Documents/Inverter/Mitsubishi/FR-A800 Series/Manual/Troubleshooting/FR-A800.pdf' },
        { id: 'd4', filename: 'Q Series Hardware Manual.pdf', doc_type: 'PLC',
          brand: 'Mitsubishi', model: 'Q Series', kind: 'Manual', category: 'Troubleshooting',
          tag: 'Wiring Diagram', status: 'processed', chunks: 655, uploaded_at: '2026-06-02T10:47:00',
          file_path: 'Documents/PLC/Mitsubishi/Q Series/Manual/Troubleshooting/Q-Series.pdf' },
        { id: 'd5', filename: 'Servo Amp Replacement — Best Practice.pdf', doc_type: 'Robot Controller',
          brand: 'Kawasaki', model: 'T Controller', kind: 'Knowledge', category: 'Best Practice',
          tag: 'Mechanism', status: 'processed', chunks: 96, uploaded_at: '2026-06-20T15:20:00',
          file_path: 'Documents/Robot Controller/Kawasaki/T Controller/Knowledge/Best Practice/servo.pdf' },
        { id: 'd6', filename: 'AX20 Controller Maintenance.pdf', doc_type: 'Robot Controller',
          brand: 'Nachi', model: 'AT Controller', kind: 'Manual', category: 'Maintenance',
          tag: '', status: 'uploaded', chunks: 0, uploaded_at: '2026-07-04T08:05:00',
          file_path: 'Documents/Robot Controller/Nachi/AT Controller/Manual/Maintenance/AX20.pdf' }
    ];

    var MACHINES = [
        { mc_code: 'A - 0001', name: 'TRIM SLAT CONVEYOR', shop: 'Assembly', line: 'A1', process: 'Trim',
          family: 'CONVEYOR', controllers: [{ doc_type: 'Robot Controller', brand: 'Kawasaki', model: 'T Controller' }] },
        { mc_code: 'A - 0002', name: 'DOOR HANDLING ROBOT', shop: 'Assembly', line: 'A1', process: 'Door',
          family: 'ROBOT', controllers: [{ doc_type: 'Robot Controller', brand: 'Kawasaki', model: 'T Controller' },
                                          { doc_type: 'PLC', brand: 'Mitsubishi', model: 'Q Series' }] },
        { mc_code: 'B - 0104', name: 'SEALER APPLICATION ROBOT', shop: 'Paint', line: 'P2', process: 'Sealer',
          family: 'ROBOT', controllers: [{ doc_type: 'Robot Controller', brand: 'Nachi', model: 'AT Controller' }] },
        { mc_code: 'B - 0210', name: 'TOP COAT BOOTH FAN', shop: 'Paint', line: 'P2', process: 'Booth',
          family: 'FAN', controllers: [{ doc_type: 'Inverter', brand: 'Mitsubishi', model: 'FR-A800 Series' }] },
        { mc_code: 'W - 1880', name: 'SPOT WELDING GUN #12', shop: 'Body', line: 'W3', process: 'Weld',
          family: 'WELD GUN', controllers: [{ doc_type: 'Robot Controller', brand: 'Kawasaki', model: 'T Controller' }] },
        { mc_code: 'W - 1902', name: 'BODY TRANSFER SHUTTLE', shop: 'Body', line: 'W3', process: 'Transfer',
          family: 'SHUTTLE', controllers: [{ doc_type: 'PLC', brand: 'Mitsubishi', model: 'Q Series' }] },
        { mc_code: 'P - 0006', name: 'PRESS LINE DESTACKER', shop: 'Press', line: 'PR1', process: 'Destack',
          family: 'PRESS', controllers: [] },
        { mc_code: 'P - 0031', name: 'BLANK WASHER PUMP', shop: 'Press', line: 'PR1', process: 'Wash',
          family: 'PUMP', controllers: [{ doc_type: 'Inverter', brand: 'Mitsubishi', model: 'FR-A800 Series' }] }
    ];

    var FEEDBACK = [
        { id: 'f1', rating: 'up', question: 'D0001 แก้ยังไง', comment: 'ตรงประเด็นดี ใช้ได้เลย',
          answer: 'D0001 : CPU communication error\n**สิ่งที่ต้องทำ**\n1. ปิดเครื่องแล้วรอ 30 วินาที ก่อนเปิดใหม่…',
          time: '2026-07-18 09:24' },
        { id: 'f2', rating: 'down', question: 'E.OC1 คืออะไร', comment: 'อยากให้บอกค่ากระแสที่ควรวัดด้วย',
          answer: 'E.OC1 : Overcurrent trip during acceleration…', time: '2026-07-19 14:02' },
        { id: 'f3', rating: 'up', question: 'อะไหล่ของ W - 1880', comment: '',
          answer: 'ตาราง | YA | อะไหล่ | คงเหลือ | ที่เก็บ | สถานะ |…', time: '2026-07-22 11:35' }
    ];

    var SOURCE_ROWS = {
        machines: {
            columns: ['MC_Code', 'MC_Name', 'MC_Shop', 'MC_Line', 'MC_Maker'],
            rows: MACHINES.map(function (m) {
                return { MC_Code: m.mc_code, MC_Name: m.name, MC_Shop: m.shop, MC_Line: m.line, MC_Maker: 'DEMO' };
            })
        },
        parts: {
            columns: ['PART_NO', 'PART_NAME', 'MODEL', 'STOCK_LOCATION', 'LOGICAL_STOCK_QUANTITY'],
            rows: [
                { PART_NO: 'YA72202832', PART_NAME: 'SERVO AMPLIFIER UNIT', MODEL: 'MDS-D-V2', STOCK_LOCATION: 'G1WA20C502', LOGICAL_STOCK_QUANTITY: 2 },
                { PART_NO: 'YA76506905', PART_NAME: 'ENCODER', MODEL: 'OSA105', STOCK_LOCATION: 'G2WQC5C302', LOGICAL_STOCK_QUANTITY: 1 },
                { PART_NO: 'YA51120074', PART_NAME: 'CPU BOARD', MODEL: 'Q06UDEH', STOCK_LOCATION: 'G1CA01C106', LOGICAL_STOCK_QUANTITY: 0 },
                { PART_NO: 'YA88301220', PART_NAME: 'COOLING FAN', MODEL: 'MMF-09D24DS', STOCK_LOCATION: 'G1WA20C511', LOGICAL_STOCK_QUANTITY: 6 }
            ]
        },
        repairs: {
            columns: ['Log_MC_Code', 'Log_PM_Working_Date', 'Log_PM_Record_Problem', 'Log_PM_Rootcause', 'Log_PM_Countmeasure'],
            rows: [
                { Log_MC_Code: 'W - 1880', Log_PM_Working_Date: '2026-07-14', Log_PM_Record_Problem: 'Robot alarm D0001 ขึ้นซ้ำ', Log_PM_Rootcause: 'CPU board สัญญาณไม่นิ่ง', Log_PM_Countmeasure: 'เปลี่ยน CPU board + โหลด teach ใหม่' },
                { Log_MC_Code: 'B - 0210', Log_PM_Working_Date: '2026-07-09', Log_PM_Record_Problem: 'Inverter trip E.OC1', Log_PM_Rootcause: 'Accel time สั้นเกินไป', Log_PM_Countmeasure: 'ปรับ Pr.7 จาก 3s เป็น 8s' },
                { Log_MC_Code: 'A - 0002', Log_PM_Working_Date: '2026-06-28', Log_PM_Record_Problem: 'Servo error ตอนเริ่มงาน', Log_PM_Rootcause: 'Encoder cable หลวม', Log_PM_Countmeasure: 'ขันคอนเน็กเตอร์ + เปลี่ยนสายรัด' }
            ]
        }
    };

    var STATE = { style: 'concise' };

    // ── Helpers ──────────────────────────────────────────────────────────────
    function json(obj, status) {
        return new Response(JSON.stringify(obj), {
            status: status || 200,
            headers: { 'Content-Type': 'application/json' }
        });
    }
    function demoWrite(msg) {
        return json({ status: 'success', message: msg || 'โหมดสาธิต — การเปลี่ยนแปลงไม่ถูกบันทึกจริง' });
    }
    function qs(url) {
        var i = url.indexOf('?');
        return new URLSearchParams(i >= 0 ? url.slice(i + 1) : '');
    }
    function apiPath(url) {
        var i = url.indexOf('/api/');
        if (i < 0) return null;
        var p = url.slice(i);
        var q = p.indexOf('?');
        return q >= 0 ? p.slice(0, q) : p;
    }

    // doc_type > brand > model > kind > [files] — the shape the catalog API returns
    // and what home.html counts Manual/Knowledge documents from.
    function buildTree() {
        var tree = {};
        DOCS.forEach(function (d) {
            var t = d.doc_type, b = d.brand, m = d.model, k = d.kind || 'Manual';
            tree[t] = tree[t] || {};
            tree[t][b] = tree[t][b] || {};
            tree[t][b][m] = tree[t][b][m] || {};
            tree[t][b][m][k] = tree[t][b][m][k] || [];
            tree[t][b][m][k].push({
                id: d.id, filename: d.filename, uploaded_at: d.uploaded_at,
                chunks: d.chunks, status: d.status, category: d.category, tag: d.tag
            });
        });
        return tree;
    }

    // ── Simulated SSE chat stream ────────────────────────────────────────────
    var ANSWERS = {
        d0001: 'D0001 : CPU communication error (การสื่อสารกับบอร์ด CPU ผิดพลาด)\n\n' +
            '**สิ่งที่ต้องทำ**\n' +
            '1. ปิดคอนโทรลเลอร์ รอประมาณ 30 วินาที แล้วเปิดใหม่ — ถ้าเป็นสัญญาณรบกวนชั่วคราว มักหายตั้งแต่ขั้นนี้ครับ\n' +
            '2. เช็คคอนเน็กเตอร์ระหว่างบอร์ด CPU กับ backplane ว่าแน่นดีไหม ถอดเสียบใหม่ให้แน่ใจ\n' +
            '3. ดูไฟ LED สถานะบนบอร์ด CPU ถ้าไฟ ERR ค้างแดง แสดงว่าบอร์ดเองมีปัญหา\n' +
            '4. ถ้ายังไม่หาย ให้ Initialize คอนโทรลเลอร์ แล้วโหลดไฟล์ teach กลับเข้าไปใหม่\n' +
            '5. ขั้นสุดท้ายคือเปลี่ยนบอร์ด CPU ครับ (ประวัติเครื่องนี้เคยเปลี่ยนแล้วหายจริง)\n\n' +
            '⚠️ ก่อนถอดบอร์ดทุกครั้ง ปลด main breaker และใส่สายรัดข้อมือกันไฟสถิตด้วยนะครับ\n\n' +
            '**ถามต่อได้:** สาเหตุ · ประวัติ · อะไหล่ · PM',
        parts: 'อะไหล่ที่เกี่ยวกับ D0001 ของเครื่องนี้ครับ\n\n' +
            '| YA | อะไหล่ | คงเหลือ | ที่เก็บ | สถานะ |\n' +
            '|---|---|---|---|---|\n' +
            '| YA51120074 | CPU BOARD (Q06UDEH) | **0** | G1CA01C106 | ❌ หมด |\n' +
            '| YA72202832 | SERVO AMPLIFIER UNIT | 2 | G1WA20C502 | ✅ มีของ |\n' +
            '| YA88301220 | COOLING FAN | 6 | G1WA20C511 | ✅ มีของ |\n\n' +
            'CPU board หมดสต็อกครับ ถ้าจำเป็นต้องเปลี่ยนวันนี้ แนะนำให้เปิด PR ด่วนไว้ก่อนเลย',
        history: 'ประวัติซ่อมของ W - 1880 ครับ\n\n' +
            '| วันที่ | อาการ | สาเหตุ | วิธีแก้ |\n' +
            '|---|---|---|---|\n' +
            '| 2026-07-14 | Robot alarm D0001 ขึ้นซ้ำ | CPU board สัญญาณไม่นิ่ง | เปลี่ยน CPU board + โหลด teach ใหม่ |\n' +
            '| 2026-05-30 | D0001 ขึ้นตอนเช้า | คอนเน็กเตอร์หลวม | ขันคอนเน็กเตอร์ใหม่ |\n' +
            '| 2026-03-11 | Robot ไม่ขยับ | Servo amp เสีย | เปลี่ยน servo amplifier |\n\n' +
            'รวม 3 ครั้งใน 6 เดือน — สังเกตว่า D0001 กลับมาซ้ำ 2 ครั้ง หลังเปลี่ยน CPU board แล้วยังไม่พบซ้ำอีกครับ',
        greet: 'สวัสดีครับ ผมคือ Hozenjung AI ผู้ช่วยช่างซ่อมบำรุงครับ\n\n' +
            'พิมพ์รหัส error (เช่น D0001) หรือถามเรื่องเครื่องจักร อะไหล่ ประวัติซ่อม PM ได้เลยครับ\n\n' +
            '_(นี่เป็นเดโมแบบ static — คำตอบเป็นตัวอย่างที่เตรียมไว้ ไม่ได้เรียก AI จริง)_',
        fallback: 'ตอนนี้คุณกำลังดู **เดโมแบบ static** อยู่ครับ — ไม่มีเซิร์ฟเวอร์ AI ต่ออยู่จริง\n\n' +
            'ลองพิมพ์คำเหล่านี้เพื่อดูตัวอย่างคำตอบจริงของระบบ:\n' +
            '• `D0001` — วิธีแก้รหัส error\n' +
            '• `D0001 อะไหล่` — ตารางอะไหล่ + สต็อก\n' +
            '• `D0001 ประวัติ` — ประวัติซ่อมของเครื่อง\n\n' +
            'ถ้าติดตั้งจริงพร้อม API key ระบบจะค้นคู่มือ PDF แล้วตอบจากเนื้อหาจริงครับ'
    };

    function pickAnswer(q) {
        var s = (q || '').toLowerCase();
        if (/สวัสดี|hello|hi\b|ทัก/.test(s)) return ANSWERS.greet;
        if (/อะไหล่|อะไหร่|พาร์ท|spare|part/.test(s)) return ANSWERS.parts;
        if (/ประวัติ|history|เคยซ่อม/.test(s)) return ANSWERS.history;
        if (/d0001|d 0001|ดี0001/.test(s)) return ANSWERS.d0001;
        return ANSWERS.fallback;
    }

    function sseStream(query) {
        var text = pickAnswer(query);
        var enc = new TextEncoder();
        return new ReadableStream({
            start: function (ctrl) {
                var i = 0;
                // Chunk by a few characters at a time so the typing animation reads naturally.
                function step() {
                    if (i >= text.length) {
                        ctrl.enqueue(enc.encode('data: [DONE]\n\n'));
                        ctrl.close();
                        return;
                    }
                    var n = 3 + Math.floor(Math.random() * 5);
                    var piece = text.slice(i, i + n);
                    i += n;
                    ctrl.enqueue(enc.encode('data: ' + JSON.stringify({ type: 'token', content: piece }) + '\n\n'));
                    setTimeout(step, 18);
                }
                setTimeout(step, 420);   // brief "thinking" pause so the dots show
            }
        });
    }

    // ── Route table ──────────────────────────────────────────────────────────
    function handle(path, url, init) {
        var method = ((init && init.method) || 'GET').toUpperCase();
        var p = qs(url);

        if (path === '/api/chat/stream') {
            var body = {};
            try { body = JSON.parse((init && init.body) || '{}'); } catch (e) {}
            return new Response(sseStream(body.query || ''), {
                status: 200, headers: { 'Content-Type': 'text/event-stream' }
            });
        }

        if (method !== 'GET') {
            if (path === '/api/auth/logout') return json({ status: 'success' });
            if (path === '/api/clear-history') return json({ status: 'success' });
            if (path === '/api/feedback') return json({ status: 'success', message: 'ขอบคุณสำหรับความคิดเห็นครับ' });
            if (path === '/api/settings/test-connection')
                return json({ status: 'error', ok: false, message: 'โหมดสาธิต — ไม่มีเซิร์ฟเวอร์ AI ต่ออยู่จริง' });
            return demoWrite();
        }

        switch (path) {
            case '/api/auth/me':
                return json({ role: 'admin', username: 'demo-admin', emp_id: '', emp_name: '' });

            case '/api/health':
                return json({ status: 'ok', llm_online: true, version: 'demo',
                              images_refs_mode: 'auto', images_max_refs: 1 });

            case '/api/health/detail':
                return json({
                    provider: 'local', chat_model: 'gpt-4o-mini', vision_model: '(not set)',
                    base_url_set: true, llm_healthy: true, vector_db_path: 'db_local',
                    db_local_exists: true, data_source: 'mssql', web_search_enabled: false,
                    metrics: { uptime_s: 86400, chat_total: 1284, ok: 1203, refusal: 41, degraded: 22,
                               llm_down: 0, error: 18, error_rate: 0.014,
                               latency_ms: { p50: 1820, p95: 4310, p99: 7050, n: 1284 },
                               last_error_s_ago: 5400, last_error: 'timeout' }
                });

            case '/api/documents':
                return json({
                    documents: DOCS, tree: buildTree(),
                    collections: [
                        { name: 'robot_controller__kawasaki__t_controller', doc_type: 'Robot Controller', brand: 'Kawasaki', model: 'T Controller' },
                        { name: 'inverter__mitsubishi__fr_a800_series', doc_type: 'Inverter', brand: 'Mitsubishi', model: 'FR-A800 Series' },
                        { name: 'plc__mitsubishi__q_series', doc_type: 'PLC', brand: 'Mitsubishi', model: 'Q Series' }
                    ]
                });

            case '/api/documents/meta':
                return json({
                    kinds: ['Manual', 'Knowledge'],
                    categories: {
                        Manual: ['Troubleshooting', 'Electrical', 'Mechanical', 'Maintenance', 'Parameter'],
                        Knowledge: ['EIS', 'Best Practice']
                    },
                    tags: ['Flow Chart', 'Matrix', 'Wiring Diagram', 'Mechanism', 'Exploded View']
                });

            case '/api/documents/health':
                return json({
                    scopes: [
                        { scope: 'Robot Controller / Kawasaki / T Controller', files: 3, codes: 612, problems: 0 },
                        { scope: 'Inverter / Mitsubishi / FR-A800 Series', files: 1, codes: 288, problems: 0 },
                        { scope: 'PLC / Mitsubishi / Q Series', files: 1, codes: 147, problems: 1 }
                    ],
                    issues: {
                        needs_reprocess: [], orphan_error_sources: [], zero_code_files: [],
                        pending: [{ id: 'd6', filename: 'AX20 Controller Maintenance.pdf' }],
                        missing_files: [], duplicate_entries: [], page_number_codes: [],
                        collection_collisions: []
                    },
                    summary: { scopes: 3, files: 6, codes: 1047, problems: 1 }
                });

            case '/api/documents/rebuild/progress':
                return json({ running: false, done: 0, total: 0, current: '' });

            case '/api/knowledge/stats':
                return json({
                    error_codes: 1047, error_prefixes: { D: 612, 'E.': 288, SP: 147 },
                    knowledge_graph_entries: 38, troubleshooting_rules: 6,
                    error_table_rows: 1047, part_ya_unmapped: 12
                });

            case '/api/knowledge/errors/sources':
                return json([
                    { doc_type: 'Robot Controller', brand: 'Kawasaki', model: 'T Controller', codes: 612 },
                    { doc_type: 'Inverter', brand: 'Mitsubishi', model: 'FR-A800 Series', codes: 288 },
                    { doc_type: 'PLC', brand: 'Mitsubishi', model: 'Q Series', codes: 147 }
                ]);

            case '/api/knowledge/controllers':
                return json({ controllers: ['Robot Controller / Kawasaki / T Controller',
                                            'Inverter / Mitsubishi / FR-A800 Series',
                                            'PLC / Mitsubishi / Q Series'] });

            case '/api/machines': {
                var off = parseInt(p.get('offset') || '0', 10);
                var lim = parseInt(p.get('limit') || '24', 10);
                var q = (p.get('q') || '').toLowerCase();
                var shop = p.get('shop') || '';
                var list = MACHINES.filter(function (m) {
                    if (shop && m.shop !== shop) return false;
                    if (!q) return true;
                    return (m.mc_code + ' ' + m.name).toLowerCase().indexOf(q) >= 0;
                });
                return json({ items: list.slice(off, off + lim), total: list.length, offset: off, limit: lim });
            }

            case '/api/machines/facets':
                return json({
                    shop: [{ v: 'Assembly', n: 2 }, { v: 'Paint', n: 2 }, { v: 'Body', n: 2 }, { v: 'Press', n: 2 }],
                    line: [{ v: 'A1', n: 2 }, { v: 'P2', n: 2 }, { v: 'W3', n: 2 }, { v: 'PR1', n: 2 }],
                    process: [], family: [], doc_code: [], rank: []
                });

            case '/api/machines/shops':
                return json({ shops: ['Assembly', 'Body', 'Paint', 'Press'] });

            case '/api/machines/codes':
                return json({ codes: MACHINES.map(function (m) { return m.mc_code; }), count: MACHINES.length });

            case '/api/settings':
                return json({
                    ai: { chat_model: 'gpt-4o-mini', embed_model: 'text-embedding-3-small', vision_model: '',
                          base_url_from_env: true, api_key_set: true, searxng_url: '',
                          temperature: 0.0, max_tokens: 4000, repetition_penalty: 1.05, db_local_exists: true },
                    search: { web_enabled: false, web_mode: 'fallback' },
                    images: { refs_mode: 'auto', max_refs: 1, vision_verify: false }
                });

            case '/api/settings/local-models':
                return json({ models: ['gpt-4o-mini', 'gpt-4o', 'text-embedding-3-small'] });

            case '/api/settings/prompts':
                return json({
                    detailed: 'You are "Hozenjung AI" — a senior industrial-maintenance engineer.\n' +
                        'ตอบอย่างมั่นใจ ลงลึกมีเหตุผล เล่าให้เข้าใจง่าย…\n\n' +
                        '(ตัวอย่างย่อสำหรับเดโม — พรอมต์จริงยาวกว่านี้มาก แก้ไขได้จากหน้านี้)',
                    concise: 'You are "Hozenjung AI" — a senior industrial-maintenance engineer.\n' +
                        'ตอบ "ตรงตัว สั้น มั่นใจ" — ถามอะไรตอบสิ่งนั้นตรง ๆ…\n\n' +
                        '(ตัวอย่างย่อสำหรับเดโม — พรอมต์จริงยาวกว่านี้มาก แก้ไขได้จากหน้านี้)',
                    default_style: STATE.style
                });

            case '/api/feedback/list':
                return json({ items: FEEDBACK });

            case '/api/master-data':
                return json({
                    types: ['Burner & Booth Controller', 'Inverter', 'PLC', 'Robot Controller', 'SDC Controller'],
                    brands: ['ABB', 'Allen Bradley', 'Azbil', 'Fanuc', 'Kawasaki', 'Mitsubishi', 'Nachi', 'Siemens', 'Yaskawa'],
                    models: ['AT Controller', 'FR-A800 Series', 'Q Series', 'T Controller'],
                    categories: ['Diagram', 'Knowledge', 'Maintenance', 'Manual', 'Parameter', 'Troubleshooting']
                });

            case '/api/faq':
                return json({ faq: ['D0001 แก้ยังไง', 'E.OC1 คืออะไร', 'อะไหล่ของ W - 1880', 'PM ของ B - 0210'] });

            case '/api/sources': {
                var src = p.get('source') || '';
                if (!src) {
                    return json({
                        provider: 'mssql', synced_at: '2026-07-30T04:00:12',
                        counts: { machines: 8, bom: 142, parts: 4, parts_mc: 61,
                                  jyobihin: 33, pm_std: 27, repairs: 3, breakdowns: 19 }
                    });
                }
                var tbl = SOURCE_ROWS[src] || { columns: [], rows: [] };
                return json({ source: src, total: tbl.rows.length, columns: tbl.columns, rows: tbl.rows });
            }

            case '/api/sources/custom':
                return json({ sources: [] });
        }

        // Unknown read → empty-but-valid envelope so no page hard-crashes.
        return json({ items: [], rows: [], total: 0, demo: true });
    }

    // ── Install the interceptor ──────────────────────────────────────────────
    var realFetch = window.fetch ? window.fetch.bind(window) : null;
    window.fetch = function (input, init) {
        var url = (typeof input === 'string') ? input : (input && input.url) || '';
        var path = apiPath(url);
        if (!path) return realFetch ? realFetch(input, init) : Promise.reject(new Error('no fetch'));
        try {
            return Promise.resolve(handle(path, url, init || (input && input.method ? input : null)));
        } catch (e) {
            return Promise.resolve(json({ detail: 'demo error: ' + e.message }, 500));
        }
    };

    // Images/PDFs served by the backend don't exist here — hide them rather than
    // showing broken-image icons.
    document.addEventListener('error', function (ev) {
        var t = ev.target;
        if (t && t.tagName === 'IMG' && /\/api\//.test(t.src || '')) t.style.display = 'none';
    }, true);
})();
