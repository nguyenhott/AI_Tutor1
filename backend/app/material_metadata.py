from __future__ import annotations


COURSE_IDS = {
    "C Programming": "course-c-programming",
    "Electric Circuits": "course-electric-circuits",
    "Calculus II": "course-calculus-ii",
}


def effective_course(title: str | None, course: str | None) -> str:
    if course:
        return course

    normalized_title = (title or "").lower()
    if "circuit" in normalized_title:
        return "Electric Circuits"
    if "program" in normalized_title or "how to c" in normalized_title:
        return "C Programming"
    if "calculus" in normalized_title:
        return "Calculus II"
    return ""


def effective_course_id(title: str | None, course: str | None, course_id: str | None) -> str:
    if course_id:
        return course_id
    return COURSE_IDS.get(effective_course(title, course), "")
