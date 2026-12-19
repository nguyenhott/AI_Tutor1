# Backend - Personal AI Tutoring Tool

Backend dùng FastAPI để cung cấp các chức năng chính cho Personal AI Tutoring Tool:

- Chat với AI Tutor qua Ollama.
- Upload tài liệu môn học từ web.
- Extract text từ PDF/TXT/MD.
- Chunk tài liệu.
- Tạo embedding bằng Ollama embedding model.
- Lưu vector vào ChromaDB.
- Retrieve tài liệu bằng Chroma vector search.
- Fallback về JSON/keyword retrieval nếu Chroma hoặc embedding chưa sẵn sàng.
- Xác thực Google credential ở backend hoặc dùng teacher demo session.
- Tách chat history, quiz attempts, topic mastery, learner profile và calendar theo từng người học.
- Quản lý course riêng, mỗi course có tài liệu, chat, quiz, progress và study plan riêng.
- Sinh adaptive practice theo tài liệu đã chọn, topic, độ khó, số câu, và loại câu.
- Chấm multiple choice và short answer dựa trên tài liệu upload/RAG.
- Theo dõi tiến độ học bằng Progress Monitor Agent dựa trên quiz history/topic mastery.
- Tạo in-app weak-topic alerts và Study Plan từ weak topics, lịch ôn, thời lượng và ngày học của từng người.
- Lưu lịch cá nhân của học sinh gồm exam/quiz/assignment/review để ưu tiên ôn tập môn sắp thi.
- Google Calendar OAuth có state, refresh token, incremental sync chống trùng, tạo/xóa event và disconnect.

## 1. Models Cần Pull

Chat model chính:

```powershell
ollama pull qwen2.5:1.5b
```

Model khuyên dùng cho Assessment Agent (quiz tiếng Việt ổn định hơn model 1.5B):

```powershell
ollama pull gemma2:2b
```

Embedding model cho RAG:

```powershell
ollama pull nomic-embed-text
```

## 2. Cài Dependency Backend

```powershell
cd D:\Project\Personal_AI_Tutoring_Tool\demo\backend
.\.venv\Scripts\python -m pip install -r requirements.txt
```

Dependency quan trọng:

- `fastapi`: backend API.
- `pypdf`: đọc PDF.
- `python-multipart`: nhận upload file.
- `httpx`: gọi Ollama.
- `chromadb`: vector database cho RAG.

## 3. Cấu Hình

`.env.example`:

```text
OLLAMA_BASE_URL=http://localhost:11434
OLLAMA_MODEL=qwen2.5:1.5b
OLLAMA_ASSESSMENT_MODEL=gemma2:2b
OLLAMA_EMBED_MODEL=nomic-embed-text
OLLAMA_NUM_PREDICT=700
OLLAMA_NUM_CTX=2048
OLLAMA_CHAT_TIMEOUT=180
OLLAMA_EMBED_BATCH_SIZE=16
CHROMA_DB_DIR=./data/chroma
CHROMA_COLLECTION=course_materials
GOOGLE_CLIENT_ID=
GOOGLE_CLIENT_SECRET=
GOOGLE_REDIRECT_URI=http://127.0.0.1:8000/api/auth/google/callback
ENABLE_DEMO_LOGIN=true
```

Với Google Sign-In ở frontend, tạo OAuth Client loại **Web application** trong Google Cloud và thêm JavaScript origin:

```text
http://localhost:3000
```

Có thể đổi chat model:

```powershell
$env:OLLAMA_MODEL="gemma2:2b"
```

Có thể dùng model riêng cho quiz để chat vẫn nhẹ và nhanh:

```powershell
$env:OLLAMA_ASSESSMENT_MODEL="gemma2:2b"
```

Nếu không khai báo `OLLAMA_ASSESSMENT_MODEL`, backend sẽ dùng chung `OLLAMA_MODEL`.

## 4. Chạy Backend

```powershell
cd D:\Project\Personal_AI_Tutoring_Tool\demo\backend
.\.venv\Scripts\python -m uvicorn app.main:app --reload --port 8000
```
Restart backend khi sửa code Python hoặc backend bị lỗi:

```powershell
Ctrl + C
cd D:\Project\Personal_AI_Tutoring_Tool\demo\backend
.\.venv\Scripts\python -m uvicorn app.main:app --reload --port 8000
```

Kiểm tra backend đã chạy:

```text
http://127.0.0.1:8000/health
```

Nếu thấy `{"status":"ok"}` là backend đã sẵn sàng.

Đo hiệu năng local từ 100 đến 2.000 người dùng ảo: xem [benchmark k6](../performance/README.md), có kịch bản riêng cho web/API, chat và sinh quiz.

Chạy unit tests cho learner isolation, adaptive mastery và calendar upsert:

```powershell
cd D:\Project\Personal_AI_Tutoring_Tool\demo\backend
.\.venv\Scripts\python -m unittest discover -s tests -v
```

Kiểm tra model/RAG:

```text
http://127.0.0.1:8000/api/model/health
http://127.0.0.1:8000/api/rag/status
```

Nếu Chroma đang có vector, status sẽ có:

```json
"retrievalMode": "chroma"
```

## 4.1. Demo Trên Google Colab

Để cô có thể vào test qua public URL tạm thời, dùng notebook:

```text
colab/host_tutorflow_colab.ipynb
```

Hướng dẫn chi tiết:

```text
docs/google_colab_hosting_vi.md
```

Notebook sẽ chạy FastAPI, serve luôn frontend, bật teacher demo login cho Colab, tạo public URL bằng Cloudflare Tunnel, và có cell đổi model để test Qwen/Gemma/Phi/Llama.

## 5. Chạy Frontend Và Upload Tài Liệu

Với textbook lớn, nên nhập keywords hẹp để giảm số trang cần index. Nếu dùng keyword quá rộng như circuit, hệ thống có thể giữ gần như cả cuốn sách và thời gian embedding sẽ rất lâu.

Embedding được xử lý theo batch nhỏ qua OLLAMA_EMBED_BATCH_SIZE để tránh request quá lớn sang Ollama.


### Cách 1: chạy toàn bộ qua FastAPI (khuyên dùng khi demo)

Sau khi backend ở mục 4 đã chạy, mở trực tiếp:

```text
http://127.0.0.1:8000
```

FastAPI serve cả giao diện và API nên không cần chạy thêm Node.js.

### Cách 2: chạy frontend riêng ở cổng 3000

Trong PowerShell, dùng `npm.cmd` để không bị lỗi Execution Policy chặn `npm.ps1`:

```powershell
cd D:\Project\Personal_AI_Tutoring_Tool\demo
npm.cmd start
```

Mở:

```text
http://localhost:3000
```

Khi chạy theo cách này, backend ở `http://127.0.0.1:8000` vẫn phải đang hoạt động.

Vào màn hình **Knowledge**, dùng form **Upload course material** để upload:

- `.pdf`
- `.txt`
- `.md`

Flow xử lý:

```text
upload file
-> save into backend/uploads
-> extract text
-> split into chunks
-> call Ollama embedding model
-> store vectors into ChromaDB
-> store readable backup into data/rag_index.json
```

Sau khi upload xong:

```text
Knowledge -> chọn Practice trên tài liệu
-> màn Practice tự chọn tài liệu đó
-> nhập/sửa Topic
-> chọn số câu, độ khó, loại câu
-> Generate practice
```

## 6. API Upload Tài Liệu

Endpoint:

```text
POST /api/documents/upload
```

Ví dụ PowerShell:

```powershell
$form = @{
  file = Get-Item "D:\Dai hoc\Calculus\Main textbook\Early_TranscEndEnTals_EighTh_EdiTion.pdf"
  title = "Calculus Early Transcendentals"
  keywords = "integration by parts,partial fractions,trigonometric substitution"
}
Invoke-RestMethod -Uri "http://127.0.0.1:8000/api/documents/upload" -Method Post -Form $form
```

`keywords` là optional. Nếu bỏ keywords, backend sẽ index rộng hơn toàn bộ tài liệu.

## 7. Build Index Bằng Script

Script vẫn tên `build_calculus_index.py` để giữ workflow cũ, nhưng hiện hỗ trợ PDF/TXT/MD bất kỳ và ghi vector vào Chroma.

Build index có embedding + Chroma:

```powershell
cd D:\Project\Personal_AI_Tutoring_Tool\demo\backend
.\.venv\Scripts\python .\scripts\build_calculus_index.py `
  --file "D:\Dai hoc\Calculus\Main textbook\Early_TranscEndEnTals_EighTh_EdiTion.pdf" `
  --title "Calculus: Early Transcendentals, 8th Edition"
```

Build theo keyword để nhanh hơn:

```powershell
.\.venv\Scripts\python .\scripts\build_calculus_index.py `
  --file "D:\Dai hoc\Calculus\Main textbook\Early_TranscEndEnTals_EighTh_EdiTion.pdf" `
  --title "Calculus: Early Transcendentals, 8th Edition" `
  --keywords "integration by parts,partial fractions"
```

Build không embedding, chỉ chunk text và dùng fallback keyword retrieval:

```powershell
.\.venv\Scripts\python .\scripts\build_calculus_index.py --no-embedding
```

## 8. Kiểm Tra Documents Và Chroma

List tài liệu đã index:

```text
http://127.0.0.1:8000/api/documents
```

RAG status:

```text
http://127.0.0.1:8000/api/rag/status
```

Ví dụ status tốt:

```json
{
  "retrievalMode": "chroma",
  "indexedChunks": 1200,
  "embeddedChunks": 1200,
  "vectorStore": {
    "path": ".../data/chroma",
    "collection": "course_materials",
    "vectors": 1200
  }
}
```

## 9. Chat API Có RAG Và History

```powershell
Invoke-RestMethod `
  -Uri "http://127.0.0.1:8000/api/chat" `
  -Method Post `
  -ContentType "application/json" `
  -Body '{"message":"Integration by parts la gi? Giai thich ngan gon.","course":"Calculus II","topic":"Integration by parts"}'
```

Response gồm:

```json
{
  "answer": "...",
  "citations": [...],
  "model": "qwen2.5:1.5b",
  "retrievedSources": [
    {
      "sourceId": "S1",
      "title": "Calculus: Early Transcendentals, 8th Edition",
      "page": 504,
      "score": 0.72
    }
  ]
  "sessionId": "..."
}
```

Chat được lưu vào SQLite:

```text
GET /api/chat/sessions
GET /api/chat/sessions/{session_id}/messages
```

## 10. RAG Architecture Hiện Tại

```text
Frontend upload
-> POST /api/documents/upload
-> document_indexer.py extracts text
-> chunks are created
-> ollama_client.py calls nomic-embed-text
-> vector_store.py writes vectors to ChromaDB

User asks question
-> POST /api/chat
-> sources.py embeds query
-> ChromaDB retrieves top-k chunks
-> main.py combines SOURCES with learner profile, mastery, attempts, goal, and misconceptions
-> ollama_client.py sends prompt to chat model
-> answer + citations returned to frontend
-> storage.py saves chat session/messages

User generates practice
-> choose Material + Topic + Count + Difficulty + Type
-> POST /api/practice/recommend with documentId
-> sources.py retrieves chunks from the selected document
-> assessment.py asks Ollama for JSON quiz questions
-> backend validates questions
-> if LLM JSON is invalid, backend creates fallback questions from retrieved source text

User submits quiz answer
-> POST /api/practice/submit
-> multiple_choice is graded by correctAnswer
-> short_answer is evaluated by LLM with source-grounded rubric
-> adaptive mastery update uses score, difficulty, attempts, hints, and response time
-> storage.py saves confidence, streak, misconceptions, and next review date per learner

Dashboard progress monitoring
-> GET /api/progress/monitor
-> progress.py reads quiz_attempts/topic_mastery
-> weak topics are detected below the mastery threshold
-> frontend shows in-app alert and recommended tutoring action

Dynamic study planning
-> GET /api/study-plan
-> progress.py combines weak topics, due reviews, learner availability, and real calendar deadlines
-> frontend renders the prioritized weekly plan

Personal calendar
-> POST /api/calendar/events
-> storage.py saves exam/quiz/assignment/review dates into SQLite
-> Progress Monitor uses upcoming exams/deadlines when creating alerts

Google Calendar
-> OAuth state maps the callback to the signed-in learner
-> access token is refreshed when needed
-> syncToken imports only changed events and upserts by Google event ID
-> POST /api/google/calendar/events creates a study event on Google
-> deleting an imported Google event deletes it on both sides
```

## 11. Files Quan Trọng

```text
backend/app/vector_store.py        # ChromaDB persistent vector store
backend/app/document_indexer.py    # ingest documents, chunk, embed, save index/vector
backend/app/sources.py             # Chroma retrieval and fallback retrieval
backend/app/main.py                # upload/chat/status APIs
backend/app/ollama_client.py       # chat model and embedding model calls
backend/app/assessment.py          # practice generation and answer evaluation
backend/app/storage.py             # per-user auth/profile/chat/quiz/mastery/calendar persistence
backend/app/progress.py            # progress monitor, weak-topic alerts, dynamic study plan
backend/scripts/build_calculus_index.py # CLI index builder
backend/data/chroma/               # Chroma persistent vector database
backend/data/rag_index.json        # readable backup index
backend/data/tutorflow.sqlite      # chat history, quiz attempts, mastery
backend/uploads/                   # uploaded source documents
```


## 12. Adaptive Practice / Assessment Agent

Backend hiện có Practice API để sinh câu hỏi luyện tập theo tài liệu và topic người dùng chọn.
Phiên bản hiện tại dùng hướng project hoàn thiện hơn: `document selection -> RAG retrieval -> LLM quiz generation -> backend validation/fallback -> grading`.

Luồng generate câu hỏi:

```text
documentId + topic + student prompt + mastery + count + difficulty + questionType
-> retrieve_sources() lấy đoạn tài liệu liên quan từ đúng document trong Chroma/RAG
-> generate_practice_with_llm() gửi context cho Ollama
-> LLM trả JSON questions
-> backend validate/normalize thành PracticeQuestion
-> nếu LLM trả JSON lỗi, backend tự tạo fallback questions từ source retrieved
```

Recommend adaptive questions:

```text
POST /api/practice/recommend
```

Ví dụ:

```powershell
Invoke-RestMethod `
  -Uri "http://127.0.0.1:8000/api/practice/recommend" `
  -Method Post `
  -ContentType "application/json" `
  -Body '{"course":"Electric Circuits","topic":"Ohm''s law","prompt":"Ohm law la gi?","documentId":"doc-book-electric-circuits-9th-ed-j-nilsson--f87354f721","mastery":45,"count":4,"difficulty":"easy","questionType":"mixed"}'
```

Submit answer:

```text
POST /api/practice/submit
```

Practice hiện hỗ trợ:

- `llm_rag`: sinh quiz động từ tài liệu đã upload/index.
- `fallback_rag`: tự sinh câu hỏi từ retrieved source text nếu LLM không trả JSON hợp lệ.
- `multiple_choice`: chấm bằng đáp án đúng.
- `short_answer`: gọi AI evaluate bằng prompt riêng, dựa trên source material + rubric keywords.
- `documentId`: giới hạn retrieval và assessment trong tài liệu được chọn.
- adaptive level dựa trên mastery score; mastery confidence tăng theo evidence:
  - dưới 50: Foundation
  - 50-74: Apply
  - từ 75: Transfer

Frontend flow:

```text
User uploads/selects a course material
-> user enters Topic in Practice
-> user chooses question count, difficulty, and type
-> frontend calls /api/practice/recommend with documentId
-> backend retrieves RAG sources from that document and asks LLM to generate adaptive questions
-> user answers
-> frontend calls /api/practice/submit
-> backend returns feedback and updated mastery
```

## 13. Database / Persistence

SQLite database:

```text
backend/data/tutorflow.sqlite
```

Tables:

```text
users           # learner identity
auth_sessions   # hashed browser session tokens
learner_profiles # goal, explanation style, session length, study days
chat_sessions   # topic/course/title per learner chat
chat_messages   # user/assistant messages + metadata
quiz_attempts   # question, answer, result, score per learner
topic_mastery   # mastery, confidence, streak, misconceptions, next review
calendar_events # local and synchronized Google events per learner
google_calendar_credentials # OAuth token set per learner
google_calendar_sync # incremental sync token per learner/calendar
```

APIs:

```text
GET /api/chat/sessions
GET /api/chat/sessions/{session_id}/messages
GET /api/courses
POST /api/courses
GET /api/practice/attempts
GET /api/progress/monitor
GET /api/study-plan
GET /api/integrations/mock-deadlines
GET /api/calendar/events
POST /api/calendar/events
GET /api/auth/google/login
POST /api/auth/google/verify
POST /api/auth/demo
GET /api/auth/me
POST /api/auth/logout
GET /api/learner/profile
PUT /api/learner/profile
GET /api/google/calendar/status
POST /api/google/calendar/connect
POST /api/google/calendar/sync
POST /api/google/calendar/events
DELETE /api/google/calendar/disconnect
```

## 14. Progress Monitor / Planner / Mock Integration

Progress Monitor Agent hiện đọc dữ liệu từ SQLite:

```text
quiz_attempts + topic_mastery
-> aggregate per course/topic
-> detect weak topics when mastery < 70 or recent trend drops
-> return weakTopics, alerts, summary, deadlines
```

Endpoint:

```text
GET /api/progress/monitor
```

Study Planner hiện tạo kế hoạch học động:

```text
weak topics + scheduled reviews + learner availability + real calendar deadlines
-> prioritize lowest mastery first
-> add upcoming assignments/quizzes
-> render weekly plan in frontend Study Plan tab
```

Endpoint:

```text
GET /api/study-plan
```

Personal calendar event dùng cho demo:

```text
POST /api/calendar/events
```

Ví dụ:

```json
{
  "course": "Electric Circuits",
  "topic": "Ohm's law",
  "title": "Midterm exam",
  "type": "exam",
  "dueDate": "2027-01-15",
  "source": "Personal calendar"
}
```

Mock LMS/calendar deadlines chỉ còn ở endpoint kiểm thử, không được trộn vào progress thật:

```text
GET /api/integrations/mock-deadlines
```

Trong bản demo, học sinh có thể nhập lịch cá nhân trực tiếp từ Study Plan tab. Phần LMS/calendar vẫn có mock data để chứng minh workflow.

Google Sign-In dùng Google Identity Services ở frontend. Backend xác minh ID token rồi cấp session riêng cho learner:

```text
GET /api/auth/google/login
```

Google Calendar integration có OAuth callback và sync events:

```text
GET /api/google/calendar/status
POST /api/google/calendar/connect
GET /api/auth/google/callback
POST /api/google/calendar/sync
POST /api/google/calendar/events
DELETE /api/google/calendar/disconnect
```

Để bật Google Calendar thật, enable Google Calendar API, tạo OAuth Client loại Web application, rồi set:

```text
GOOGLE_CLIENT_ID=<your-client-id>
GOOGLE_CLIENT_SECRET=<your-client-secret>
```

Backend tự tạo redirect URI theo URL người dùng đang mở. Trên Google Cloud, thêm đúng các URL app hiển thị trong Study Plan:

```text
Authorized JavaScript origin:
https://xxxx.trycloudflare.com

Authorized redirect URI:
https://xxxx.trycloudflare.com/api/auth/google/callback
```

Sau khi connect, bấm **Sync Google Calendar** để import event. Form Calendar có thể ghi event lên Google; xóa một Google event trong app cũng xóa event tương ứng trên Google.

## 15. Current Demo Scope And Future Work

Đã làm trong demo:

```text
Upload material -> RAG/Chroma -> Tutor Chat -> Practice Generation -> Answer Evaluation -> SQLite History
Quiz History -> Progress Monitor -> Weak-topic Alert -> Dynamic Study Plan
Personal Calendar -> Upcoming Exam Alert -> Review Plan
```

Chưa làm đầy đủ so với bản mô tả production:

```text
LMS integration OAuth
Email/push notification
Role-based access cho teacher/admin
Mã hóa OAuth token ở mức production, background sync và uptime guarantees
```

Hướng tiếp theo hợp lý:

```text
1. Tạo concept graph tự động từ uploaded documents.
2. Chuyển Topic input thành dropdown theo concept graph và prerequisite.
3. Thêm Calendar Free/Busy để tự chọn giờ trống trước khi tạo study block.
4. Thêm email/push notification và teacher dashboard.
5. Cập nhật report/slides theo learner-model architecture hiện tại.
```

K6
đo performance: 
cd D:\Project\Personal_AI_Tutoring_Tool\demo\backend
$env:LEARNING_DB_PATH = "$PWD\data\performance\tutorflow.sqlite"
.\.venv\Scripts\python -m uvicorn app.main:app --host 127.0.0.1 --port 8001 --no-access-log

Khi thấy Uvicorn running on http://127.0.0.1:8001, giữ terminal này mở
cd D:\Project\Personal_AI_Tutoring_Tool
$k6 = (Get-ChildItem .\.tools\k6 -Recurse -Filter k6.exe | Select-Object -First 1).FullName
$script = ".\demo\performance\tutorflow.k6.js"

& $k6 run -e MODE=web -e PORT=8001 -e SMOKE=1 $script
Nếu thấy checks_succeeded: 100% và 7 out of 7, chạy tiếp đoạn dưới trong chính Terminal 2.
Đo 2.000 người và xuất báo cáo HTML
$run = Get-Date -Format "yyyyMMdd-HHmmss"
$out = "$PWD\demo\performance\web-2000-$run"
$env:K6_WEB_DASHBOARD = "true"
$env:K6_WEB_DASHBOARD_PORT = "-1"
$env:K6_WEB_DASHBOARD_PERIOD = "3s"
$env:K6_WEB_DASHBOARD_EXPORT = "$out.html"

& $k6 run -e MODE=web -e PORT=8001 -e USERS=2000 -e HOLD_SECONDS=120 "--summary-export=$out.json" $script


Invoke-Item "$out.html"


