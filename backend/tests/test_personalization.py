from __future__ import annotations

import json
import tempfile
import sys
import types
import unittest
from pathlib import Path

from pydantic import BaseModel


class _TestSource(BaseModel):
    id: str
    title: str
    page: int
    content: str
    documentId: str | None = None
    score: float | None = None


# Assessment unit tests do not need ChromaDB or PDF extraction.
_sources_stub = types.ModuleType("app.sources")
_sources_stub.Source = _TestSource
sys.modules.setdefault("app.sources", _sources_stub)

from app.assessment import (
    PracticeQuestion,
    PracticeRequest,
    PracticeSubmitRequest,
    adaptive_mastery_update,
    generate_practice_with_llm,
)
from app.progress import build_progress_report, build_study_plan
from app import storage


class PersonalizationStorageTests(unittest.TestCase):
    def setUp(self) -> None:
        self.original_db_path = storage.DB_PATH
        self.temp_dir = tempfile.TemporaryDirectory()
        storage.DB_PATH = Path(self.temp_dir.name) / "test.sqlite"
        storage.init_db()
        storage.ensure_user("student-a", "a@example.com", "Student A")
        storage.ensure_user("student-b", "b@example.com", "Student B")

    def tearDown(self) -> None:
        storage.DB_PATH = self.original_db_path
        self.temp_dir.cleanup()

    def test_auth_session_resolves_correct_learner(self) -> None:
        token_a = storage.create_auth_session("student-a")
        token_b = storage.create_auth_session("student-b")

        self.assertEqual(storage.get_user_by_session(token_a)["id"], "student-a")
        self.assertEqual(storage.get_user_by_session(token_b)["id"], "student-b")

        storage.delete_auth_session(token_a)
        self.assertIsNone(storage.get_user_by_session(token_a))
        self.assertEqual(storage.get_user_by_session(token_b)["id"], "student-b")

    def test_mastery_is_isolated_by_learner(self) -> None:
        storage.update_topic_mastery("C Programming", "Pointers", 82, user_id="student-a")
        storage.update_topic_mastery("C Programming", "Pointers", 31, user_id="student-b")

        self.assertEqual(storage.get_topic_mastery("C Programming", "Pointers", user_id="student-a"), 82)
        self.assertEqual(storage.get_topic_mastery("C Programming", "Pointers", user_id="student-b"), 31)

    def test_calendar_sync_upserts_google_event(self) -> None:
        first = storage.save_calendar_event(
            "C Programming",
            "Pointers",
            "Pointer quiz",
            "quiz",
            "2030-01-10",
            source="Google Calendar",
            user_id="student-a",
            google_event_id="google-1",
        )
        second = storage.save_calendar_event(
            "C Programming",
            "Pointers",
            "Pointer quiz updated",
            "quiz",
            "2030-01-11",
            source="Google Calendar",
            user_id="student-a",
            google_event_id="google-1",
        )

        events = storage.list_calendar_events(user_id="student-a")
        self.assertEqual(first["id"], second["id"])
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["title"], "Pointer quiz updated")

    def test_calendar_events_are_isolated_by_learner(self) -> None:
        storage.save_calendar_event(
            "C Programming",
            "Pointers",
            "Student A review",
            "review",
            "2030-01-12",
            user_id="student-a",
        )

        self.assertEqual(len(storage.list_calendar_events(user_id="student-a")), 1)
        self.assertEqual(storage.list_calendar_events(user_id="student-b"), [])

    def test_profile_is_saved_per_learner(self) -> None:
        profile = storage.update_learner_profile(
            "student-a",
            "Prepare for the final",
            "example_first",
            "vi",
            60,
            "weekends",
        )

        self.assertEqual(profile["goal"], "Prepare for the final")
        self.assertEqual(profile["daily_minutes"], 60)
        self.assertEqual(storage.get_learner_profile("student-b")["daily_minutes"], 45)


class AdaptiveLearningTests(unittest.TestCase):
    def test_harder_correct_answer_increases_mastery(self) -> None:
        question = PracticeQuestion(
            id="q1",
            type="multiple_choice",
            level="Level 3 - Transfer",
            topic="Pointers",
            question="Question",
            choices=["A", "B", "C", "D"],
            correctAnswer="A",
            explanation="Explanation",
        )
        request = PracticeSubmitRequest(
            question=question,
            answer="A",
            course="C Programming",
            currentMastery=60,
            attemptCount=2,
            currentStreak=2,
            hintsUsed=0,
        )

        update = adaptive_mastery_update(request, 1.0)
        self.assertGreater(update["newMastery"], 60)
        self.assertGreater(update["masteryConfidence"], 0)
        self.assertTrue(update["nextReview"])

    def test_study_plan_uses_real_allowed_days(self) -> None:
        report = build_progress_report(
            [],
            [{"course": "C Programming", "topic": "Pointers", "mastery": 40}],
            [],
        )
        plan = build_study_plan(report, available_minutes=120, study_days="weekends", session_minutes=60)

        self.assertTrue(plan["items"])
        for item in plan["items"]:
            self.assertIn(item["day"], {"SAT", "SUN"})


class AssessmentLanguageTests(unittest.IsolatedAsyncioTestCase):
    async def test_accepts_root_array_and_numeric_answer(self) -> None:
        request = PracticeRequest(
            course="C Programming",
            topic="Pointers in C",
            count=1,
            questionType="multiple_choice",
            preferredLanguage="vi",
        )
        sources = [
            _TestSource(
                id="S1",
                title="C textbook",
                page=100,
                content="A pointer stores the address of an object.",
            )
        ]
        model_output = [
            {
                "type": "multiple_choice",
                "question": "Con trỏ trong C thường lưu thông tin nào?",
                "choices": [
                    "Kích thước của mọi kiểu dữ liệu",
                    "Địa chỉ của một đối tượng",
                    "Tên của trình biên dịch",
                    "Số lượng hàm trong chương trình",
                ],
                "correctAnswer": 2,
                "explanation": "Con trỏ được dùng để lưu địa chỉ của một đối tượng trong bộ nhớ.",
            }
        ]

        async def fake_quiz_generator(messages: list[dict], temperature: float) -> str:
            del messages, temperature
            return json.dumps(model_output, ensure_ascii=False)

        result = await generate_practice_with_llm(request, sources, fake_quiz_generator)

        self.assertEqual(result.status, "ok")
        self.assertEqual(result.questions[0].correctAnswer, "Địa chỉ của một đối tượng")

    async def test_vietnamese_profile_repairs_english_quiz(self) -> None:
        request = PracticeRequest(
            course="C Programming",
            topic="Pointers in C",
            count=1,
            questionType="multiple_choice",
            preferredLanguage="vi",
        )
        sources = [
            _TestSource(
                id="S1",
                title="C textbook",
                page=100,
                content="An array of pointers stores addresses that can refer to separate objects.",
            )
        ]
        model_outputs = iter(
            [
                {
                    "questions": [
                        {
                            "type": "multiple_choice",
                            "question": "What is the purpose of an array of pointers in C?",
                            "choices": ["A", "B", "C", "D"],
                            "correctAnswer": "A",
                            "explanation": "It stores addresses of objects.",
                        }
                    ]
                },
                {
                    "questions": [
                        {
                            "type": "multiple_choice",
                            "question": "Mục đích của mảng con trỏ trong C là gì?",
                            "choices": [
                                "Lưu địa chỉ của nhiều đối tượng",
                                "Chỉ lưu một ký tự duy nhất",
                                "Tự động giải phóng mọi vùng nhớ",
                                "Thay thế hoàn toàn mọi vòng lặp",
                            ],
                            "correctAnswer": "Lưu địa chỉ của nhiều đối tượng",
                            "explanation": "Mảng con trỏ được dùng để lưu nhiều địa chỉ và truy cập các đối tượng tương ứng.",
                        }
                    ]
                },
            ]
        )

        async def fake_quiz_generator(messages: list[dict], temperature: float) -> str:
            del messages, temperature
            return json.dumps(next(model_outputs), ensure_ascii=False)

        result = await generate_practice_with_llm(request, sources, fake_quiz_generator)

        self.assertEqual(result.status, "ok")
        self.assertEqual(result.generationMode, "llm_rag")
        self.assertEqual(result.questions[0].question, "Mục đích của mảng con trỏ trong C là gì?")


if __name__ == "__main__":
    unittest.main()
