"""API tests for the survey app (surveys and their questions).

Tests marked @expectedFailure describe the correct behaviour for a known bug,
named in the comment above them. They pass once the bug is fixed; then remove
the decorator.
"""

from unittest import expectedFailure

from django.urls import reverse

from HappinessAppApi.test_helpers import ApiTestCase, client_for, make_staff, make_user
from survey.models import Survey, SurveyQuestion


def make_survey(name="Wellbeing", questions=()):
    survey = Survey.objects.create(name=name, description=f"{name} description")
    for text in questions:
        survey.questions.add(SurveyQuestion.objects.create(question=text))
    return survey


class SurveyTests(ApiTestCase):

    def setUp(self):
        super().setUp()
        # Only staff can change surveys
        self.client = client_for(make_staff())
        self.survey = make_survey(questions=["How do you feel?", "Did you sleep well?"])

    def test_list_includes_each_surveys_questions(self):
        make_survey("Empty")
        response = self.client.get(reverse("api-surveys"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual([s["name"] for s in response.data], ["Wellbeing", "Empty"])
        self.assertEqual([q["question"] for q in response.data[0]["questions"]],
                         ["How do you feel?", "Did you sleep well?"])
        self.assertEqual(response.data[1]["questions"], [])

    def test_create_survey(self):
        question = SurveyQuestion.objects.create(question="Rate your day")
        response = self.client.post(reverse("api-surveys"),
                                    {"name": "Daily", "description": "D", "questions": [question.id]},
                                    format="json")
        self.assertEqual(response.status_code, 200)
        survey = Survey.objects.get(name="Daily")
        self.assertEqual(response.data["id"], survey.id)
        self.assertEqual(list(survey.questions.all()), [question])

    # Known bug: an invalid survey saves nothing but still returns 200
    @expectedFailure
    def test_invalid_survey_returns_400(self):
        response = self.client.post(reverse("api-surveys"), {"description": "no name"}, format="json")
        self.assertEqual(response.status_code, 400)

    def test_get_survey(self):
        response = self.client.get(reverse("api-survey", args=[self.survey.id]))
        self.assertEqual(response.data["name"], "Wellbeing")
        self.assertEqual(len(response.data["questions"]), 2)
        self.assertEqual(set(response.data["questions"][0]), {"id", "question"})

    def test_update_survey(self):
        question_ids = list(self.survey.questions.values_list("id", flat=True))
        response = self.client.put(reverse("api-survey", args=[self.survey.id]),
                                   {"name": "Renamed", "description": "New", "questions": question_ids[:1]},
                                   format="json")
        self.assertEqual(response.data["name"], "Renamed")
        self.survey.refresh_from_db()
        self.assertEqual((self.survey.name, self.survey.questions.count()), ("Renamed", 1))

    # Known bug: an invalid update saves nothing but still returns 200
    @expectedFailure
    def test_invalid_update_returns_400(self):
        response = self.client.put(reverse("api-survey", args=[self.survey.id]), {"description": "x"},
                                   format="json")
        self.assertEqual(response.status_code, 400)

    def test_delete_survey_returns_what_was_deleted(self):
        response = self.client.delete(reverse("api-survey", args=[self.survey.id]))
        self.assertEqual(response.data["name"], "Wellbeing")
        self.assertFalse(Survey.objects.filter(id=self.survey.id).exists())
        # Its questions stay, since other surveys can share them
        self.assertEqual(SurveyQuestion.objects.count(), 2)

    # Known bug: a missing survey raises DoesNotExist (500) instead of returning 404
    @expectedFailure
    def test_missing_survey_returns_404(self):
        self.assertEqual(self.client.get(reverse("api-survey", args=[999999])).status_code, 404)

    def test_anonymous_cannot_delete_survey(self):
        response = client_for().delete(reverse("api-survey", args=[self.survey.id]))
        self.assertIn(response.status_code, (401, 403))
        self.assertTrue(Survey.objects.filter(id=self.survey.id).exists())

    def test_regular_user_can_read_but_not_change_surveys(self):
        user = client_for(make_user())
        self.assertEqual(user.get(reverse("api-survey", args=[self.survey.id])).status_code, 200)
        self.assertEqual(user.delete(reverse("api-survey", args=[self.survey.id])).status_code, 403)
        self.assertEqual(user.post(reverse("api-surveys"), {"name": "Spam"}, format="json").status_code, 403)
        self.assertEqual(Survey.objects.count(), 1)


class SurveyQuestionTests(ApiTestCase):

    def setUp(self):
        super().setUp()
        self.client = client_for(make_staff())
        self.survey = make_survey(questions=["How do you feel?"])
        self.question = self.survey.questions.get()

    def url(self, question=None):
        return reverse("api-question", args=[self.survey.id, (question or self.question).id])

    def test_list_questions(self):
        make_survey("Other", questions=["Not in this survey"])
        response = self.client.get(reverse("api-questions", args=[self.survey.id]))
        self.assertEqual(response.data, [{"id": self.question.id, "question": "How do you feel?"}])

    def test_get_question(self):
        self.assertEqual(self.client.get(self.url()).data, {"id": self.question.id, "question": "How do you feel?"})

    def test_update_question(self):
        response = self.client.put(self.url(), {"question": "How are you?"}, format="json")
        self.assertEqual(response.data["question"], "How are you?")
        self.question.refresh_from_db()
        self.assertEqual(self.question.question, "How are you?")

    def test_delete_question(self):
        response = self.client.delete(self.url())
        self.assertEqual(response.data["question"], "How do you feel?")
        self.assertFalse(SurveyQuestion.objects.filter(id=self.question.id).exists())
        self.assertEqual(self.survey.questions.count(), 0)

    # Known bug: a missing question raises DoesNotExist (500) instead of returning 404
    @expectedFailure
    def test_missing_question_returns_404(self):
        response = self.client.get(reverse("api-question", args=[self.survey.id, 999999]))
        self.assertEqual(response.status_code, 404)

    def test_model_strings(self):
        self.assertEqual(str(self.survey), "Wellbeing")
        self.assertEqual(str(self.question), "How do you feel?")
