"""The site's lessons an account without a subscription may take with Flua's voice (mode "lesson").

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

FREE_LESSON_IDS = frozenset({
    "beginner-01-verb-to-be",
    "beginner-02-personal-pronouns",
    "beginner-03-simple-present",
    "es-beginner-01-ser-estar",
    "es-beginner-02-saludos-vocabulario",
    "es-beginner-03-presente-indicativo",
})
