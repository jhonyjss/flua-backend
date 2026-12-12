"""The site's lessons an account without a subscription may take with Flua's voice (mode "lesson").

Since owner's decision E4 (11/12/2026) they are the person's too (free_perks): a recreated or sibling account of the
same mailbox does not get them again, and an account resumes only the lessons it took itself, because the lesson
time is kept per account (claim, flueai migration 20261211_site_free_lessons_by_person).

Owner's decision D1 (11/12/2026, flueai-app spec 2026-12-11-seguranca-voz-e-contas): the site's free voice lessons
stay open, and the server checks that the lesson is one the site gives for free, while its time is left.

The rule is the site's (flueai app/composables/useLessonAccess.ts, canAccessLesson): a free account gets the
first FREE_LESSON_LIMIT (3) lessons of the Básico track. The ids are those lessons' LessonMeta ids, in English
(app/data/lessonData.ts, getLearningPathLessons) and in Spanish (app/data/spanishLessonData.ts); the site sends the
same id as `lessonId` (the one its lesson timer uses). Keeping the two in step: a change to the site's free lessons
(the limit, the order of the Básico track or a lesson id) changes this list in the same delivery;
tests/test_seguranca_voz.py pins it here, and the site's side is a test over its own lesson data that expects
these ids.
"""

import logging

from app.services import free_perks
from app.services import supabase_admin as db

logger = logging.getLogger(__name__)

FREE_LESSON_IDS = frozenset({
    "beginner-01-verb-to-be",
    "beginner-02-personal-pronouns",
    "beginner-03-simple-present",
    "es-beginner-01-ser-estar",
    "es-beginner-02-saludos-vocabulario",
    "es-beginner-03-presente-indicativo",
})


class SiteLessonUnavailable(Exception):
    """The claim could not be made (no person key, or the database): no free lesson on an error."""


async def claim(user_id: str, lesson_id: str, email: str | None) -> bool:
    """Take (or resume) one of the site's free lessons for this account and its person: False when the person
    took it on another account. Raises SiteLessonUnavailable (fail closed)."""
    try:
        answer = await db.rpc("claim_site_free_lesson", {
            "p_user_id": user_id, "p_lesson_id": lesson_id, "p_identity": free_perks.person_key(email, user_id),
        })
    except Exception as err:
        logger.warning("site lesson: free lesson not claimed (%s)", type(err).__name__)
        raise SiteLessonUnavailable from err
    granted = answer.get("granted") if isinstance(answer, dict) else None
    if not isinstance(granted, bool):
        raise SiteLessonUnavailable
    return granted
