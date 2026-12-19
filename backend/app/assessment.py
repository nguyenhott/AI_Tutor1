from __future__ import annotations

import json
import re
import unicodedata
import uuid
from collections.abc import Awaitable, Callable
from datetime import date, timedelta
from pydantic import BaseModel, Field

from app.sources import Source

QuizGenerator = Callable[[list[dict], float], Awaitable[str]]
CJK_PATTERN = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")
VIETNAMESE_MARKS_PATTERN = re.compile(
    r"[\u0102\u0103\u00c2\u00e2\u0110\u0111\u00ca\u00ea\u00d4\u00f4\u01a0\u01a1\u01af\u01b0]",
    re.IGNORECASE,
)
VIETNAMESE_WORD_PATTERN = re.compile(
    r"\b(?:là|của|trong|được|nào|gì|hãy|khi|một|những|để|vì|theo|đúng|sau đây)\b",
    re.IGNORECASE,
)

LANGUAGE_RULES = (
    "Language constraint: use Vietnamese or English only. "
    "Never use Chinese, Japanese, Korean, Han characters, or mixed Chinese/Vietnamese text. "
    "If the source text is English, keep technical terms in English and explain them in Vietnamese."
)


class PracticeRequest(BaseModel):
    courseId: str | None = None
    course: str = "Calculus II"
    topic: str = "Integration by parts"
    prompt: str = ""
    documentId: str | None = None
    mastery: int = Field(default=46, ge=0, le=100)
    count: int = Field(default=4, ge=1, le=10)
    difficulty: str = "auto"
    questionType: str = "mixed"
    masteryConfidence: float = Field(default=0.0, ge=0, le=1)
    attemptCount: int = Field(default=0, ge=0)
    learnerGoal: str = ""
    explanationStyle: str = "step_by_step"
    preferredLanguage: str = "vi"
    misconceptions: list[str] = Field(default_factory=list)


class PracticeQuestion(BaseModel):
    id: str
    type: str
    level: str
    topic: str
    question: str
    choices: list[str] = []
    correctAnswer: str = ""
    expectedKeywords: list[str] = []
    explanation: str
    sourceIds: list[str] = []


class PracticeResponse(BaseModel):
    status: str
    generationMode: str = "llm_rag"
    course: str
    topic: str
    recommendedLevel: str
    questions: list[PracticeQuestion]
    retrievedSources: list[dict]


class PracticeSubmitRequest(BaseModel):
    question: PracticeQuestion
    answer: str
    courseId: str | None = None
    course: str = "Calculus II"
    documentId: str | None = None
    currentMastery: int = Field(default=46, ge=0, le=100)
    attemptCount: int = Field(default=0, ge=0)
    currentStreak: int = Field(default=0, ge=0)
    hintsUsed: int = Field(default=0, ge=0, le=10)
    responseTimeSeconds: float = Field(default=0, ge=0, le=7200)


class PracticeSubmitResponse(BaseModel):
    status: str
    correct: bool
    score: float
    feedback: str
    explanation: str
    correctAnswer: str = ""
    hint: str = ""
    missingConcepts: list[str] = []
    newMastery: int
    masteryChange: int = 0
    masteryConfidence: float = 0
    nextReview: str = ""
    adaptiveAction: str = ""


def _normalize(text: str) -> str:
    text = text.lower().strip()
    text = text.replace("'", "")
    return re.sub(r"\s+", " ", text)


def recommended_level(mastery: int) -> str:
    if mastery < 50:
        return "Level 1 - Foundation"
    if mastery < 75:
        return "Level 2 - Apply"
    return "Level 3 - Transfer"


def selected_level(mastery: int, difficulty: str = "auto") -> str:
    normalized = _normalize(difficulty)
    if normalized == "easy":
        return "Level 1 - Foundation"
    if normalized == "medium":
        return "Level 2 - Apply"
    if normalized == "hard":
        return "Level 3 - Transfer"
    return recommended_level(mastery)


def selected_question_types(question_type: str) -> str:
    normalized = _normalize(question_type)
    if normalized in {"multiple_choice", "multiple choice", "mcq"}:
        return "multiple_choice only"
    if normalized in {"short_answer", "short answer", "free_text", "free text"}:
        return "short_answer only"
    return "a balanced mix of multiple_choice and short_answer"


def adaptive_mastery_update(request: PracticeSubmitRequest, score: float) -> dict:
    """Update mastery from evidence instead of fixed point increments."""
    level = request.question.level.lower()
    difficulty_weight = 1.0
    if "level 1" in level or "foundation" in level:
        difficulty_weight = 0.85
    elif "level 3" in level or "transfer" in level:
        difficulty_weight = 1.15

    hint_penalty = min(0.24, request.hintsUsed * 0.08)
    adjusted_score = max(0.0, min(1.0, score - hint_penalty))
    evidence = 50 + ((adjusted_score * 100) - 50) * difficulty_weight
    alpha = 0.34 if request.attemptCount < 3 else 0.22
    new_mastery = round((1 - alpha) * request.currentMastery + alpha * evidence)

    correct_streak = request.currentStreak + 1 if score >= 0.8 else 0
    if correct_streak >= 3 and request.hintsUsed == 0:
        new_mastery += 2
    new_mastery = max(0, min(100, new_mastery))

    attempts = request.attemptCount + 1
    confidence = min(0.95, 0.12 + attempts * 0.11)
    if request.hintsUsed:
        confidence = max(0.05, confidence - min(0.15, request.hintsUsed * 0.04))
    confidence = round(confidence, 2)
    if new_mastery < 50:
        review_days = 1
        action = "Ôn lại khái niệm nền tảng và thử một câu dễ hơn."
    elif new_mastery < 70:
        review_days = 3
        action = "Làm thêm một ví dụ có hướng dẫn ở cùng chủ đề."
    elif new_mastery < 85:
        review_days = 7
        action = "Chuyển sang câu vận dụng và ôn lại sau một tuần."
    else:
        review_days = 14
        action = "Thử câu chuyển giao khó hơn và duy trì ôn tập định kỳ."
    if request.responseTimeSeconds > 180 and score < 0.8:
        action = "Chia nội dung thành bước nhỏ hơn, xem một ví dụ có hướng dẫn rồi thử lại."

    return {
        "newMastery": new_mastery,
        "masteryChange": new_mastery - request.currentMastery,
        "masteryConfidence": confidence,
        "correctStreak": correct_streak,
        "nextReview": (date.today() + timedelta(days=review_days)).isoformat(),
        "adaptiveAction": action,
    }


def _source_ids(sources: list[Source]) -> list[str]:
    return [source.id for source in sources[:2]]


def _source_summary(
    sources: list[Source],
    max_sources: int = 4,
    max_content_chars: int = 1200,
) -> str:
    if not sources:
        return "No retrieved sources. The evaluator must mark course-material support as insufficient."

    return "\n\n".join(
        (
            f"[{source.id}] {source.title}, page {source.page}\n"
            f"{source.content[:max_content_chars]}"
        )
        for source in sources[:max_sources]
    )


def _keywords_from_topic(topic: str) -> list[str]:
    return [token for token in re.findall(r"[a-zA-Z0-9]+", topic.lower()) if len(token) > 2][:4]


def _keywords_from_text(text: str, topic: str) -> list[str]:
    stopwords = {
        "the", "and", "for", "with", "that", "this", "from", "are", "was", "were",
        "you", "your", "can", "will", "into", "when", "then", "than", "have", "has",
        "using", "use", "used", "page", "chapter", "section",
    }
    topic_words = _keywords_from_topic(topic)
    words = [
        word
        for word in re.findall(r"[a-zA-Z0-9]+", text.lower())
        if len(word) > 3 and word not in stopwords
    ]
    result = []
    for word in topic_words + words:
        if word not in result:
            result.append(word)
        if len(result) >= 5:
            break
    return result or topic_words or ["concept"]


def _sentence_candidates(sources: list[Source], topic: str) -> list[tuple[Source, str]]:
    candidates: list[tuple[Source, str]] = []
    topic_terms = set(_keywords_from_topic(topic))
    for source in sources:
        sentences = re.split(r"(?<=[.!?])\s+", source.content)
        for sentence in sentences:
            clean = re.sub(r"\s+", " ", sentence).strip()
            if len(clean) < 45:
                continue
            lower = clean.lower()
            score = sum(1 for term in topic_terms if term in lower)
            if topic_terms and score == 0:
                continue
            candidates.append((source, clean[:260]))

    if candidates:
        return candidates

    for source in sources:
        clean = re.sub(r"\s+", " ", source.content).strip()
        if clean:
            candidates.append((source, clean[:260]))
    return candidates


def _fallback_question_type(request: PracticeRequest, index: int) -> str:
    selected = selected_question_types(request.questionType)
    if selected.startswith("multiple_choice"):
        return "multiple_choice"
    if selected.startswith("short_answer"):
        return "short_answer"
    return "multiple_choice" if index % 2 == 0 else "short_answer"


def _extract_json_object(text: str) -> dict:
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?", "", cleaned, flags=re.IGNORECASE).strip()
        cleaned = re.sub(r"```$", "", cleaned).strip()

    object_start = cleaned.find("{")
    array_start = cleaned.find("[")
    starts = [position for position in (object_start, array_start) if position >= 0]
    if not starts:
        raise ValueError("Model did not return JSON")
    start = min(starts)
    opener = cleaned[start]
    closer = "}" if opener == "{" else "]"
    end = cleaned.rfind(closer)
    if start == -1 or end == -1 or end <= start:
        raise ValueError("Model did not return complete JSON")

    parsed = json.loads(cleaned[start : end + 1])
    if isinstance(parsed, list):
        return {"questions": parsed}
    if not isinstance(parsed, dict):
        raise ValueError("Model JSON must be an object or an array")
    return parsed


def _clean_list(value: object) -> list[str]:
    if isinstance(value, dict):
        value = list(value.values())
    if not isinstance(value, list):
        return []
    return [str(item).strip() for item in value if str(item).strip()]


def _clean_choice_label(value: str) -> str:
    return re.sub(r"^\s*[A-Da-d][\).:\-]\s*", "", value).strip()


def _resolve_correct_answer(value: object, choices: list[str]) -> str:
    answer = str(value or "").strip()
    if re.fullmatch(r"\d+", answer):
        index = int(answer) - 1
        return choices[index] if 0 <= index < len(choices) else ""
    letter_match = re.fullmatch(r"(?:answer\s*[:\-]?\s*)?([A-Da-d])[\).]?", answer, re.IGNORECASE)
    if letter_match:
        index = ord(letter_match.group(1).upper()) - ord("A")
        return choices[index] if index < len(choices) else ""

    cleaned_answer = _clean_choice_label(answer)
    normalized_answer = _normalize(cleaned_answer)
    for choice in choices:
        if _normalize(choice) == normalized_answer:
            return choice
    return cleaned_answer


def _has_cjk(text: str) -> bool:
    return bool(CJK_PATTERN.search(text or ""))


def _uses_preferred_language(text: str, preferred_language: str) -> bool:
    value = str(text or "").strip()
    language = (preferred_language or "vi").strip().lower()
    if not value:
        return False
    if language.startswith("vi"):
        normalized = unicodedata.normalize("NFD", value)
        marked = bool(VIETNAMESE_MARKS_PATTERN.search(value) or re.search(r"[\u0300-\u036f]", normalized))
        common_words = len(VIETNAMESE_WORD_PATTERN.findall(value))
        return marked or common_words >= 2
    if language.startswith("en"):
        return not VIETNAMESE_WORD_PATTERN.search(value)
    return True


def _language_safe_text(text: object, fallback: str) -> str:
    value = str(text or "").strip()
    if not value or _has_cjk(value):
        return fallback
    return value


def _language_safe_list(value: object, fallback: list[str]) -> list[str]:
    items = [item for item in _clean_list(value) if not _has_cjk(item)]
    return items or fallback


def _coerce_generated_question(
    raw: dict,
    request: PracticeRequest,
    index: int,
    source_ids: list[str],
) -> PracticeQuestion:
    requested_type = selected_question_types(request.questionType)
    raw_type = _normalize(str(raw.get("type") or "")).replace("-", "_").replace(" ", "_")
    if requested_type.startswith("multiple_choice"):
        question_type = "multiple_choice"
    elif requested_type.startswith("short_answer"):
        question_type = "short_answer"
    else:
        question_type = raw_type if raw_type in {"multiple_choice", "short_answer"} else "short_answer"

    choices = [_clean_choice_label(choice) for choice in _clean_list(raw.get("choices") or raw.get("options"))]
    choices = [choice for choice in choices if choice]
    correct_answer = _resolve_correct_answer(
        raw.get("correctAnswer") or raw.get("correct_answer") or raw.get("answer"),
        choices,
    )
    expected_keywords = _clean_list(raw.get("expectedKeywords") or raw.get("expected_keywords"))

    if question_type == "multiple_choice":
        choices = list(dict.fromkeys(choices))
        if len(choices) != 4:
            raise ValueError("Generated multiple-choice question must have exactly four distinct choices")
        if not correct_answer:
            raise ValueError("Generated multiple-choice question is missing correctAnswer")
        if correct_answer not in choices:
            raise ValueError("Generated multiple-choice answer is not one of the choices")
    else:
        choices = []
        if not expected_keywords:
            expected_keywords = _keywords_from_topic(request.topic or request.prompt)

    question_text = str(raw.get("question") or "").strip()
    if not question_text:
        raise ValueError("Generated question is empty")
    if _has_cjk(question_text):
        raise ValueError("Generated question used a disallowed language")
    if not _uses_preferred_language(question_text, request.preferredLanguage):
        raise ValueError("Generated question did not use the learner's preferred language")

    explanation = str(raw.get("explanation") or "").strip()
    explanation = _language_safe_text(
        explanation,
        "Xem lại tài liệu nguồn liên quan và so sánh câu trả lời với ý chính cần nắm.",
    )
    if not _uses_preferred_language(explanation, request.preferredLanguage):
        raise ValueError("Generated explanation did not use the learner's preferred language")
    choices = [choice for choice in choices if not _has_cjk(choice)]
    correct_answer = _language_safe_text(correct_answer, "")
    expected_keywords = _language_safe_list(expected_keywords, _keywords_from_topic(request.topic or request.prompt))

    if question_type == "multiple_choice":
        choices = list(dict.fromkeys(choices))
        if len(choices) != 4 or not correct_answer:
            raise ValueError("Generated multiple-choice question used a disallowed language")
        if correct_answer not in choices:
            raise ValueError("Generated multiple-choice answer is not one of the choices")

    return PracticeQuestion(
        id=f"ai-{uuid.uuid4().hex[:10]}-{index + 1}",
        type=question_type,
        level=str(raw.get("level") or selected_level(request.mastery, request.difficulty)).strip(),
        topic=str(raw.get("topic") or request.topic or "Current topic").strip(),
        question=question_text,
        choices=choices,
        correctAnswer=correct_answer,
        expectedKeywords=expected_keywords,
        explanation=explanation,
        sourceIds=source_ids,
    )


def _serialize_sources(sources: list[Source]) -> list[dict]:
    return [
        {
            "sourceId": source.id,
            "title": source.title,
            "page": source.page,
            "documentId": source.documentId,
            "score": source.score,
        }
        for source in sources
    ]


def _fallback_practice_response(
    request: PracticeRequest,
    sources: list[Source],
    level: str,
    reason: str,
) -> PracticeResponse:
    source_ids = _source_ids(sources)
    topic = request.topic or request.prompt or "Current topic"
    candidates = _sentence_candidates(sources, topic)
    questions: list[PracticeQuestion] = []

    if not candidates:
        return PracticeResponse(
            status="source_insufficient",
            generationMode="source_insufficient",
            course=request.course,
            topic=request.topic,
            recommendedLevel=level,
            questions=[],
            retrievedSources=_serialize_sources(sources),
        )

    if _fallback_question_type(request, 0) == "multiple_choice":
        # Do not silently replace an explicitly requested MCQ with a different
        # question type. The client can report the model-format failure and let
        # the learner retry instead of displaying a misleading short answer.
        return PracticeResponse(
            status="generation_failed",
            generationMode="generation_failed",
            course=request.course,
            topic=request.topic,
            recommendedLevel=level,
            questions=[],
            retrievedSources=_serialize_sources(sources),
        )

    for index in range(request.count):
        source, sentence = candidates[index % len(candidates)]
        # A deterministic MCQ cannot provide credible distractors without a model.
        # Fall back to a source-grounded short answer instead of showing nonsense choices.
        question_type = "short_answer"
        keywords = _keywords_from_text(sentence, topic)
        explanation = (
            f"Câu hỏi được tạo từ {source.title}, trang {source.page}. "
            f"Hệ thống dùng chế độ dự phòng vì model tạo quiz chưa trả về định dạng hợp lệ ({reason})."
        )

        questions.append(
            PracticeQuestion(
                id=f"fallback-{uuid.uuid4().hex[:10]}-{index + 1}",
                type=question_type,
                level=level,
                topic=topic,
                question=(
                    f"Dựa trên {source.title}"
                    f"{f', trang {source.page}' if source.page else ''}, "
                    f"hãy trình bày ý chính liên quan đến '{topic}'."
                ),
                choices=[],
                correctAnswer=sentence,
                expectedKeywords=keywords,
                explanation=explanation,
                sourceIds=[source.id],
            )
        )

    return PracticeResponse(
        status="ok",
        generationMode="fallback_rag",
        course=request.course,
        topic=request.topic,
        recommendedLevel=level,
        questions=questions,
        retrievedSources=_serialize_sources(sources),
    )


async def generate_practice_with_llm(
    request: PracticeRequest,
    sources: list[Source],
    quiz_generator: QuizGenerator,
) -> PracticeResponse:
    level = selected_level(request.mastery, request.difficulty)
    source_ids = _source_ids(sources)
    preferred_language = (request.preferredLanguage or "vi").strip().lower()
    use_vietnamese = preferred_language.startswith("vi")
    target_language = "natural Vietnamese" if use_vietnamese else "English"
    if use_vietnamese:
        system_prompt = (
            "Bạn là chuyên gia thiết kế bài đánh giá nghiêm ngặt cho hệ thống gia sư AI. "
            "Bắt buộc viết toàn bộ câu hỏi, phương án và lời giải bằng tiếng Việt tự nhiên; "
            "chỉ giữ thuật ngữ kỹ thuật tiếng Anh khi cần thiết. "
            "Không dùng chữ Hán, tiếng Trung, tiếng Nhật, tiếng Hàn hoặc trộn ngôn ngữ bất thường. "
            "Chỉ tạo câu hỏi từ SOURCES được cung cấp và mọi câu phải trả lời được bằng SOURCES. "
            "Bám đúng chủ đề, số lượng, độ khó và loại câu hỏi đã yêu cầu. "
            "Phương án nhiễu phải là ngộ nhận hợp lý về cùng khái niệm, không dùng lựa chọn nói rằng tài liệu thiếu, "
            "chủ đề không liên quan, bỏ qua nguồn hoặc dùng kiến thức bên ngoài. "
            "Chỉ trả về JSON hợp lệ, không thêm markdown hay lời dẫn ngoài JSON. "
            "Không bịa dữ kiện, trích dẫn hoặc nội dung nguồn."
        )
    else:
        system_prompt = (
            "You are a strict assessment designer for an AI tutoring system. "
            f"{LANGUAGE_RULES} "
            "Write every learner-facing field in English. "
            "Generate practice questions using ONLY the provided course sources. "
            "Respect the requested number of questions, difficulty, and question type. "
            "Every question must be answerable from the sources and test the requested topic. "
            "Return ONLY valid JSON without markdown or comments. "
            "Multiple-choice distractors must be plausible misconceptions about the same concept. "
            "Do not invent facts, citations, or source content."
        )
    source_context = _source_summary(sources, max_sources=3, max_content_chars=550)
    question_types = selected_question_types(request.questionType)
    if use_vietnamese:
        user_prompt = f"""
Tạo đúng {request.count} câu hỏi bằng tiếng Việt từ nguồn dưới đây.
Môn: {request.course}
Chủ đề: {request.topic}
Loại câu: {question_types}
Độ khó: {level}; mastery: {request.mastery}/100
Mục tiêu học: {(request.learnerGoal or "chưa đặt")[:160]}
Ngộ nhận cần sửa: {", ".join(request.misconceptions[:3]) or "chưa ghi nhận"}

NGUỒN:
{source_context}

Chỉ trả một JSON object có key questions. questions phải là mảng đúng {request.count} phần tử.
Mỗi phần tử phải có đủ các key: type, level, topic, question, choices, correctAnswer,
expectedKeywords và explanation. Không sao chép chữ mô tả hoặc tạo nội dung mẫu.

Quy tắc: mọi nội dung hiển thị phải bằng tiếng Việt; chỉ thuật ngữ kỹ thuật được giữ tiếng Anh.
Mỗi câu phải đúng chủ đề và trả lời được từ NGUỒN. Với multiple_choice, tạo đúng 4 phương án khác nhau,
gồm 1 đáp án đúng và 3 ngộ nhận hợp lý cùng chủ đề; correctAnswer phải trùng chính xác một phương án.
Không dùng lựa chọn kiểu thiếu tài liệu, không liên quan, tất cả/không đáp án nào, hoặc kiến thức bên ngoài.
"""
    else:
        user_prompt = f"""
Create exactly {request.count} questions in English from the sources below.
Course: {request.course}; topic: {request.topic}; type: {question_types}; difficulty: {level}.
Learner goal: {(request.learnerGoal or "not provided")[:160]}.
Known misconceptions: {", ".join(request.misconceptions[:3]) or "none"}.

SOURCES:
{source_context}

Return one JSON object with a questions array containing exactly {request.count} items.
Each item must contain: type, level, topic, question, choices, correctAnswer, expectedKeywords,
and explanation. Generate real source-grounded content rather than placeholder text.
Every question must be source-grounded and on-topic. Multiple-choice questions require four distinct,
plausible same-topic choices and correctAnswer must exactly match one choice. Do not use meta choices.
"""
    try:
        raw_answer = await quiz_generator(
            [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            0.1,
        )
    except Exception as exc:
        return _fallback_practice_response(request, sources, level, f"model call failed: {exc}")

    try:
        parsed = _extract_json_object(raw_answer)
    except Exception:
        repair_prompt = f"""
BẮT BUỘC dùng {target_language} cho toàn bộ nội dung người học nhìn thấy.
Hãy sửa đầu ra model dưới đây thành JSON hợp lệ, đúng schema và tất cả quy tắc.
Chỉ trả JSON. Giữ đúng chủ đề và chỉ dùng SOURCES đã cung cấp.

ĐẦU RA KHÔNG HỢP LỆ:
{raw_answer[:6000]}

YÊU CẦU GỐC:
{user_prompt}
"""
        try:
            repaired_answer = await quiz_generator(
                [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": repair_prompt},
                ],
                0.0,
            )
            parsed = _extract_json_object(repaired_answer)
        except Exception as exc:
            return _fallback_practice_response(request, sources, level, f"invalid model JSON after repair: {exc}")

    raw_questions = parsed.get("questions")
    if not isinstance(raw_questions, list) or not raw_questions:
        return _fallback_practice_response(request, sources, level, "missing questions array")

    questions = []
    for index, raw in enumerate(raw_questions[: request.count]):
        if not isinstance(raw, dict):
            continue
        try:
            questions.append(_coerce_generated_question(raw, request, index, source_ids))
        except ValueError:
            continue
    if len(questions) != request.count:
        validation_repair_prompt = f"""
BẮT BUỘC tạo lại TOÀN BỘ quiz bằng {target_language}. Chỉ trả JSON.
JSON dưới đây đọc được nhưng có câu sai ngôn ngữ, thiếu lời giải, lặp phương án hoặc sai định dạng.
Mọi câu hỏi và explanation phải dùng {target_language}; không được giữ nguyên câu tiếng Anh.
Với mỗi câu multiple_choice, tạo đúng bốn phương án khác nhau và đặt correctAnswer
bằng chính xác nội dung một phương án hoặc một chữ A, B, C, D. Tuân thủ QUESTION TYPE.

QUIZ KHÔNG HỢP LỆ:
{raw_answer[:6000]}

YÊU CẦU GỐC:
{user_prompt}
"""
        try:
            repaired_answer = await quiz_generator(
                [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": validation_repair_prompt},
                ],
                0.0,
            )
            repaired = _extract_json_object(repaired_answer)
            repaired_raw_questions = repaired.get("questions")
            repaired_questions = []
            if isinstance(repaired_raw_questions, list):
                for index, raw in enumerate(repaired_raw_questions[: request.count]):
                    if not isinstance(raw, dict):
                        continue
                    repaired_questions.append(
                        _coerce_generated_question(raw, request, index, source_ids)
                    )
            if len(repaired_questions) == request.count:
                questions = repaired_questions
            else:
                return _fallback_practice_response(request, sources, level, "invalid questions after repair")
        except Exception as exc:
            return _fallback_practice_response(request, sources, level, f"question validation repair failed: {exc}")

    return PracticeResponse(
        status="ok",
        generationMode="llm_rag",
        course=request.course,
        topic=request.topic,
        recommendedLevel=level,
        questions=questions,
        retrievedSources=_serialize_sources(sources),
    )


def grade_answer(request: PracticeSubmitRequest) -> PracticeSubmitResponse:
    question = request.question
    answer = _normalize(request.answer)

    if question.type == "multiple_choice":
        correct = _normalize(question.correctAnswer) == answer
        score = 1.0 if correct else 0.0
    else:
        keywords = [_normalize(keyword) for keyword in question.expectedKeywords if keyword.strip()]
        hits = [keyword for keyword in keywords if keyword and keyword in answer]
        score = len(hits) / max(1, len(keywords))
        correct = score >= 0.5

    adaptive = adaptive_mastery_update(request, score)
    if correct:
        feedback = "Đúng. Bạn đã nắm được ý chính."
        hint = ""
    elif score > 0:
        feedback = "Gần đúng. Câu trả lời có một phần ý đúng nhưng còn thiếu điểm quan trọng."
        hint = "Đọc lại phần giải thích và bổ sung ý còn thiếu."
    else:
        feedback = "Chưa đúng. Hãy xem lại đáp án tham khảo và thử trả lời cụ thể hơn."
        hint = "Bắt đầu từ định nghĩa chính, sau đó đối chiếu với tài liệu nguồn."

    return PracticeSubmitResponse(
        status="ok",
        correct=correct,
        score=round(score, 2),
        feedback=feedback,
        explanation=question.explanation,
        correctAnswer=question.correctAnswer,
        hint=hint,
        missingConcepts=[] if correct else (question.expectedKeywords[:3] or [question.topic]),
        newMastery=adaptive["newMastery"],
        masteryChange=adaptive["masteryChange"],
        masteryConfidence=adaptive["masteryConfidence"],
        nextReview=adaptive["nextReview"],
        adaptiveAction=adaptive["adaptiveAction"],
    )


async def evaluate_answer_with_llm(
    request: PracticeSubmitRequest,
    sources: list[Source],
    evaluator: QuizGenerator,
) -> PracticeSubmitResponse:
    question = request.question
    if question.type == "multiple_choice":
        return grade_answer(request)

    system_prompt = (
        "You are a strict but helpful Vietnamese tutor. "
        f"{LANGUAGE_RULES} "
        "Evaluate the student's short answer using ONLY the provided source material, "
        "the question, the expected answer, and the rubric keywords. "
        "Do not use outside knowledge to rescue an answer when the provided sources are insufficient. "
        "Return ONLY valid JSON. Do not include markdown. "
        "Be fair: give partial credit when the core idea is present and grounded in the sources."
    )
    user_prompt = f"""
QUESTION:
{question.question}

EXPECTED ANSWER:
{question.correctAnswer}

RUBRIC KEYWORDS:
{", ".join(question.expectedKeywords)}

STUDENT ANSWER:
{request.answer}

SOURCES:
{_source_summary(sources)}

JSON SCHEMA:
{{
  "correct": true,
  "score": 0.0,
  "feedback": "short feedback in Vietnamese",
  "explanation": "explain the correct idea in Vietnamese",
  "missingConcepts": ["concept1", "concept2"],
  "hint": "one short hint in Vietnamese"
}}

RULES:
- score must be between 0 and 1.
- correct is true only if score >= 0.7.
- feedback must mention what is correct and what is missing.
- explanation must be grounded in SOURCES and must not introduce unsupported facts.
- hint must help the student retry without giving a long solution.
- feedback, explanation, missingConcepts, and hint must use Vietnamese or English only.
- Do not use Chinese characters or Chinese sentences anywhere in the JSON.
- If SOURCES are insufficient, set correct to false, score at most 0.3, and explain that the uploaded material is insufficient.
"""
    try:
        raw_answer = await evaluator(
            [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            0.1,
        )
        parsed = _extract_json_object(raw_answer)
    except Exception:
        # Keep short-answer practice usable when a local model times out or
        # returns malformed JSON. The deterministic rubric is source-derived.
        return grade_answer(request)
    score = max(0.0, min(1.0, float(parsed.get("score", 0))))
    correct = bool(parsed.get("correct", score >= 0.7))
    if score < 0.7:
        correct = False
    adaptive = adaptive_mastery_update(request, score)

    return PracticeSubmitResponse(
        status="ok",
        correct=correct,
        score=round(score, 2),
        feedback=_language_safe_text(
            parsed.get("feedback"),
            "Câu trả lời cần xem lại. Hãy so sánh với đáp án tham khảo và bổ sung các ý còn thiếu.",
        ),
        explanation=_language_safe_text(
            parsed.get("explanation"),
            _language_safe_text(
                question.explanation,
                "Câu trả lời cần bám vào ý chính trong đáp án tham khảo và tài liệu nguồn.",
            ),
        ),
        correctAnswer=question.correctAnswer,
        hint=_language_safe_text(
            parsed.get("hint"),
            "Đọc lại phần đáp án tham khảo, sau đó trả lời bằng các ý chính trong tài liệu.",
        ),
        missingConcepts=_language_safe_list(parsed.get("missingConcepts"), question.expectedKeywords[:3]),
        newMastery=adaptive["newMastery"],
        masteryChange=adaptive["masteryChange"],
        masteryConfidence=adaptive["masteryConfidence"],
        nextReview=adaptive["nextReview"],
        adaptiveAction=adaptive["adaptiveAction"],
    )
