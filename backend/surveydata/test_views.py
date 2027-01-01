"""API tests for the surveydata app (users' answers to survey questions).

Tests marked @expectedFailure describe the correct behaviour for a known bug,
named in the comment above them. They pass once the bug is fixed; then remove
the decorator.
"""

import csv
import io
from unittest import expectedFailure

from django.urls import reverse

from HappinessAppApi.test_helpers import ApiTestCase, client_for, make_user
from survey.models import Survey, SurveyQuestion
from surveydata.models import SurveyFeedback


class SurveyDataTests(ApiTestCase):

    def setUp(self):
        super().setUp()
        self.user = make_user()
        self.client = client_for(self.user)
        self.survey = Survey.objects.create(name="Wellbeing")
        self.question = SurveyQuestion.objects.create(question="How do you feel?")
        self.survey.questions.add(self.question)

    def answer(self, answer="Good", question=None):
        return self.client.post(reverse("api-surveydata-set-questiondata", args=[(question or self.question).id]),
                                {"survey": self.survey.id, "survey_answer": answer}, format="json")

    def get_answer(self, question=None):
        return self.client.get(reverse("api-surveydata-get-questiondata", args=[(question or self.question).id]))

    def test_set_then_get_answer(self):
        self.assertEqual(self.answer().data, {"Success": "Success"})
        feedback = SurveyFeedback.objects.get()
        self.assertEqual((feedback.user, feedback.survey, feedback.survey_question, feedback.survey_answer),
                         (self.user, self.survey, self.question, "Good"))

        response = self.get_answer()
        self.assertEqual(response.status_code, 200)
        self.assertEqual((response.data["survey_answer"], response.data["user"], response.data["survey"]),
                         ("Good", self.user.id, self.survey.id))

    def test_get_answer_is_per_user(self):
        bob = make_user("bob")
        SurveyFeedback.objects.create(user=bob, survey=self.survey, survey_question=self.question,
                                      survey_answer="Bob's")
        self.answer("Mine")
        self.assertEqual(self.get_answer().data["survey_answer"], "Mine")

    def test_unanswered_question_returns_404(self):
        response = self.get_answer()
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.data["error"], "No answer is available for this survey question yet. Answer this question, then check again.")

    def test_answering_again_replaces_the_answer(self):
        self.answer("Good")
        self.answer("Better")
        self.assertEqual(self.get_answer().data["survey_answer"], "Better")
        self.assertEqual(SurveyFeedback.objects.filter(user=self.user, survey_question=self.question).count(), 1)

    def test_answering_again_does_not_touch_other_users_answers(self):
        bob = make_user("bob")
        SurveyFeedback.objects.create(user=bob, survey=self.survey, survey_question=self.question,
                                      survey_answer="Bob's")
        self.answer("Good")
        self.answer("Better")
        self.assertEqual(SurveyFeedback.objects.get(user=bob).survey_answer, "Bob's")
        self.assertEqual(SurveyFeedback.objects.count(), 2)

    def test_existing_duplicate_answers_still_read_and_update(self):
        # Rows saved before the fix: one user with two answers to the same question
        older = SurveyFeedback.objects.create(user=self.user, survey=self.survey, survey_question=self.question,
                                              survey_answer="Old")
        newer = SurveyFeedback.objects.create(user=self.user, survey=self.survey, survey_question=self.question,
                                              survey_answer="Newer")
        self.assertEqual(self.get_answer().data["survey_answer"], "Newer")

        self.answer("Newest")
        self.assertEqual(self.get_answer().data["survey_answer"], "Newest")
        newer.refresh_from_db()
        older.refresh_from_db()
        self.assertEqual((newer.survey_answer, older.survey_answer), ("Newest", "Old"))
        self.assertEqual(SurveyFeedback.objects.filter(user=self.user).count(), 2)

    # Known bug: a missing field raises KeyError (500) instead of returning 400
    @expectedFailure
    def test_missing_answer_returns_400(self):
        response = self.client.post(reverse("api-surveydata-set-questiondata", args=[self.question.id]),
                                    {"survey": self.survey.id}, format="json")
        self.assertEqual(response.status_code, 400)

    def test_endpoints_require_login(self):
        anonymous = client_for()
        self.assertEqual(anonymous.get(reverse("api-surveydata-get-questiondata", args=[self.question.id]))
                         .status_code, 401)
        self.assertEqual(anonymous.post(reverse("api-surveydata-set-questiondata", args=[self.question.id]),
                                        {"survey": self.survey.id, "survey_answer": "x"}).status_code, 401)


class DownloadTests(ApiTestCase):

    def setUp(self):
        super().setUp()
        self.user = make_user()
        survey = Survey.objects.create(name="Wellbeing")
        question = SurveyQuestion.objects.create(question="How do you feel?")
        SurveyFeedback.objects.create(user=self.user, survey=survey, survey_question=question, survey_answer="Good")

    def download(self, user=None):
        # download is a plain Django view, so it only sees session logins
        client = client_for()
        if user is not None:
            client.force_login(user)
        return client.get(reverse("api-surveydata-download"))

    def test_staff_get_a_csv_of_all_answers(self):
        staff = make_user("staff")
        staff.is_staff = True
        staff.save()

        response = self.download(staff)
        self.assertEqual(response["Content-Type"], "text/csv")
        self.assertIn('filename="survey_data.csv"', response["Content-Disposition"])
        rows = list(csv.reader(io.StringIO(response.content.decode())))
        self.assertEqual(rows, [["Username", "Survey", "Survey Question", "Survey Answer"],
                                ["alice", "Wellbeing", "How do you feel?", "Good"]])

    def test_non_staff_and_anonymous_are_refused(self):
        for user in (self.user, None):
            response = self.download(user)
            self.assertEqual(response.content, b"Unauthenticated")
