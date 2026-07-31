# Hozenjung AI (MtnBot)

แชตบอตช่วยช่างซ่อมบำรุงในโรงงาน — ตอบภาษาไทย ค้นจากคู่มือ PDF + ฐานข้อมูล error
+ ข้อมูลเครื่อง/อะไหล่/ประวัติซ่อม (SQL mirror)

> **ลองดูหน้าตาระบบก่อนได้** — เดโมแบบ static อยู่ในโฟลเดอร์ [`docs/`](docs/)
> เปิดผ่าน GitHub Pages ได้เลย (Settings → Pages → Deploy from a branch → `main` / `/docs`)
> เดโมใช้ข้อมูลตัวอย่าง ไม่ต้องมีเซิร์ฟเวอร์/API key · สร้างใหม่ด้วย `python tools/build_demo.py`

## วิธีรัน (ของจริง)

```bash
pip install -r requirements.txt
cp .env.example .env        # แล้วใส่ API key + รหัสผ่านของคุณ
python run_web.py
```

หรือบน Windows ดับเบิลคลิก **`run_web.bat`** (ครั้งแรกจะสร้าง `.venv` + ติดตั้ง dependency ให้เอง)

เปิดเบราว์เซอร์ที่ **http://localhost:8777** แล้วล็อกอินด้วยรหัสที่ตั้งใน `.env`
(เปลี่ยนพอร์ตด้วย `MTNBOT_PORT`)

## ตั้งค่า (`.env`)

สร้างไฟล์ `.env` (คัดลอกจาก `.env.example` แล้วเติมค่าของคุณ) อย่างน้อย:

```
MTNBOT_LOCAL_BASE_URL=https://api.openai.com/v1   # endpoint แบบ OpenAI-compatible — จำเป็น
MTNBOT_LOCAL_API_KEY=sk-...   # API key ของคุณ — จำเป็น (ห้าม commit ขึ้น git)
MTNBOT_ADMIN_PASSWORD=...     # รหัสแอดมิน (จำเป็น — ถ้าไม่ตั้ง บัญชี admin จะล็อกอินไม่ได้)
MTNBOT_USER_PASSWORD=...      # รหัสผู้ใช้ทั่วไป (จำเป็น — ถ้าไม่ตั้ง บัญชี user จะล็อกอินไม่ได้)
MTNBOT_MSSQL_PASSWORD=...     # รหัส SQL read-only (ถ้าดึงข้อมูลจริงจาก mssql)
```
> คุยกับ AI ผ่าน **OpenAI-compatible API** — ใช้ได้ทั้ง cloud (OpenAI / OpenRouter / Groq)
> และเซิร์ฟเวอร์ของตัวเอง (vLLM / Ollama / LM Studio) · ชื่อโมเดล (chat/embed/vision)
> อยู่ใน `config.json` → `ai.local.*`

ตั้งค่าโมเดล: คัดลอก `config.example.json` เป็น `config.json` แล้วแก้ชื่อโมเดลตามต้องการ
(ไม่บังคับ — ถ้าไม่มีไฟล์ แอปจะสร้างค่าเริ่มต้นให้เอง)

ขึ้นใช้งานจริง (หลัง reverse proxy + HTTPS) เพิ่มอีกบรรทัด:

```
MTNBOT_ENV=production         # บังคับ fail-closed: ห้ามรหัส default, Secure cookie, เตือนถ้า CSRF origins ยังไม่ตั้ง
ROOT_PATH=/AI_CHATBOT         # ตั้งให้ตรง path ที่ IIS rewrite (ถ้ามี)
MTNBOT_ALLOWED_ORIGINS=https://<โดเมน>,https://<โดเมน>/AI_CHATBOT   # เปิด CSRF origin check
```

## เอกสาร

- **[DEVELOPER.md](DEVELOPER.md)** — สำหรับนักพัฒนาคนต่อไป: รันยังไง, เพิ่ม manual/error/หน้า/API ยังไง, gotchas
- **[DEPLOY.md](DEPLOY.md)** — ขึ้น production (IIS), go-live checklist, backup/restore
- **[ARCHITECTURE.md](ARCHITECTURE.md)** — สถาปัตยกรรม + data-flow แบบละเอียด

## สิ่งที่ควรรู้

- **หน้า Settings** แก้ค่า temperature/max_tokens/web search/รูป/prompt แล้วบันทึกลง `config.json` —
  **Endpoint + API key ของ local server** อยู่ใน `.env` เท่านั้น (ไม่รับจาก UI เพื่อความปลอดภัย)
- ข้อมูลทั้งหมดอยู่ใน `data/` (error_db, custom_prompts, feedback, mirror, machines) และ `db_local/` (เวกเตอร์ ChromaDB)
- **หน้า จัดการเอกสาร** รวมทุกอย่างไว้หน้าเดียว 2 แท็บ — **เอกสาร (PDF)**: มุมมองตาราง + ต้นไม้ (Type→Brand→Model→Kind(Manual/Knowledge)→หมวด) + Tag ต่อไฟล์ (Flow Chart/Matrix/Wiring Diagram/Mechanism/Exploded View) · ใช้ store เดียว (`db_local`)
- **หน้า จัดการเอกสาร → แท็บ ข้อมูล (Data)** (เดิมคือหน้า Knowledge ที่ถูกยุบรวมเข้ามา) มีการ์ดสรุป 3 ใบ (Error Codes · จำนวนแถว Error Table · YA ที่ยังไม่ใส่) + ปุ่มดาวน์โหลด Excel ต้นฉบับ
- **หน้า เครื่องจักร (Machine Hub)** `/machines` — จับคู่เครื่อง→ตัวควบคุม, สร้าง/แก้ไข/ลบเอง (admin), สร้าง QR ให้ช่างสแกนเข้าแชตของเครื่องนั้นได้ (เก็บใน `data/machines.json`)
- ซิงค์ข้อมูลจาก SQL ครั้งเดียว: `python sync_sources.py` (หรือปุ่ม Sync ในหน้า Data Sources) — อ่านอย่างเดียว ไม่แก้ DB
- รันเทสต์: `.venv\Scripts\python.exe -m pytest`
- วัดคุณภาพ: `python rag_eval.py` (recall การค้น) · `python answer_eval.py` (ความซื่อสัตย์ของคำตอบ)
- ตรวจ embedding backend (โดยเฉพาะโหมด local): `python verify_embeddings.py` — เช็คว่าเซิร์ฟเวอร์ embedding รันอยู่ + มิติ vector ตรงกับ store ที่ใช้ค้น
- ดูสุขภาพ/สถิติใช้งานสด (แอดมิน): `GET /api/health/detail` — provider, ปริมาณแชต, error rate, latency p50/95/99
