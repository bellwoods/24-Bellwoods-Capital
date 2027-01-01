"""API tests for the questdata app (quest history, statistics and recommendations)."""

import csv
import io
from datetime import timedelta
from unittest import mock

from django.db import connection
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIRequestFactory, force_authenticate

from HappinessAppApi.test_helpers import ApiTestCase, client_for, make_journey, make_quest, make_user
from journeys.models import AccessibleBy, AIGeneratedUserQuest, QuestType, SubmittedQuest
from questdata import views
from questdata.models import (AIGeneratedUserQuestFeedback, QuestFeedback, SubmittedQuestFeedback,
                              UserQuestTypesRelevancyScore)

RATINGS = {"answer": "Fine", "quest_rating": 5}


def make_submitted_quest(name="Mine", **fields):
    defaults = {"description": "D", "email": "alice@example.invalid", "user_name": "alice"}
    defaults.update(fields)
    return SubmittedQuest.objects.create(name=name, **defaults)


def give_feedback(user, quest, feeling=5, days_ago=0, **fields):
    """Feedback on a built-in or user-made quest, submitted the given number of days ago."""
    model = SubmittedQuestFeedback if isinstance(quest, SubmittedQuest) else QuestFeedback
    feedback = model.objects.create(user=user, quest=quest, feeling_rating=feeling, **RATINGS, **fields)
    if days_ago:
        # submit_time is auto_now, so it can only be backdated with update()
        model.objects.filter(id=feedback.id).update(submit_time=timezone.now() - timedelta(days=days_ago))
    return feedback


class HistoryTests(ApiTestCase):

    def setUp(self):
        super().setUp()
        self.user = make_user()
        self.client = client_for(self.user)

    def test_history_combines_every_kind_of_quest(self):
        quest = make_quest("Walk", numeric_description="Steps", numeric_unit="steps")
        journey = make_journey("Calm", [quest])
        give_feedback(self.user, quest, journey=journey, numeric_field=500)
        give_feedback(self.user, make_quest("Read"))
        give_feedback(self.user, make_submitted_quest("Mine"))
        ai_quest = AIGeneratedUserQuest.objects.create(user_name="alice", name="AI walk", description="D")
        AIGeneratedUserQuestFeedback.objects.create(user=self.user, quest=ai_quest, feeling_rating=7, **RATINGS)
        give_feedback(make_user("bob"), quest)

        response = self.client.get(reverse("api-questdata-gethistory"))
        self.assertEqual(response.status_code, 200)
        # journey is None unless the quest was completed in a journey
        self.assertEqual([(h["quest_name"], h["quest_type"], h["journey"]) for h in response.data],
                         [("Walk", "featured", "Calm"), ("Read", "featured", None),
                          ("Mine", "custom", None), ("AI walk", "ai_generated", None)])
        walk = response.data[0]
        self.assertEqual((walk["numeric_field"], walk["quest_numeric_description"], walk["quest_numeric_unit"]),
                         (500, "Steps", "steps"))

    def test_empty_history_returns_an_error_object(self):
        # The frontend relies on this shape, so it's tested as is
        response = self.client.get(reverse("api-questdata-gethistory"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["error"], "No quest history is available yet. Complete a quest, then check your history again.")

    def test_get_quest_data(self):
        # get_quest_data has no URL, so it's called directly
        quest = make_quest("Walk")
        give_feedback(self.user, quest, feeling=9)
        request = APIRequestFactory().get("/")
        force_authenticate(request, user=self.user)
        response = views.get_quest_data(request, quest.id)
        self.assertEqual(response.data["feeling_rating"], 9)

    def test_missing_quest_feedback_gives_quest_specific_guidance(self):
        quest = make_quest("Walk")
        request = APIRequestFactory().get("/")
        force_authenticate(request, user=self.user)
        response = views.get_quest_data(request, quest.id)
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.data["error"], "No feedback is available for this quest yet. Complete this quest and submit feedback, then check again.")

    def test_requires_login(self):
        self.assertEqual(client_for().get(reverse("api-questdata-gethistory")).status_code, 401)


class StatisticsTests(ApiTestCase):

    def setUp(self):
        super().setUp()
        self.user = make_user()
        self.client = client_for(self.user)
        self.walk = make_quest("Walk")
        self.read = make_quest("Read")
        self.mine = make_submitted_quest("Mine")

    def most_frequent(self, count, days=None):
        if days is None:
            url = reverse("api-questdata-get-most-frequent-quests", args=[count])
        else:
            url = reverse("api-questdata-get-most-frequent-quests-within", args=[count, days])
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        return [(row["name"], row["count"]) for row in response.data]

    def test_most_frequent_counts_built_in_and_user_made_quests(self):
        for _ in range(3):
            give_feedback(self.user, self.walk)
        give_feedback(self.user, self.read)
        for _ in range(2):
            give_feedback(self.user, self.mine)
        give_feedback(make_user("bob"), self.read)

        self.assertEqual(self.most_frequent(5), [("Walk", 3), ("Mine", 2), ("Read", 1)])
        self.assertEqual(self.most_frequent(1), [("Walk", 3)])

    # Bug #122: Zero results is a valid lower boundary for the count parameter.
    def test_most_frequent_zero_count_returns_no_results(self):
        give_feedback(self.user, self.walk)
        self.assertEqual(self.most_frequent(0), [])

    # Bug #122: A negative result count is rejected by the integer path parameter.
    def test_most_frequent_rejects_negative_count(self):
        response = self.client.get("/api/questdata/get-most-frequent-quests/-1")
        self.assertEqual(response.status_code, 404)

    # Bug #122: The statistics app requests at most five quests.
    def test_most_frequent_rejects_count_above_app_limit(self):
        response = self.client.get(
            reverse("api-questdata-get-most-frequent-quests", args=[6]))
        self.assertEqual(response.status_code, 400)

    # Bug #122: SQL-like text cannot be used where the route expects an integer count.
    def test_most_frequent_rejects_sql_metacharacters_in_count(self):
        response = self.client.get("/api/questdata/get-most-frequent-quests/1%20OR%201%3D1")
        self.assertEqual(response.status_code, 404)

    # Bug #122: Values used in raw statistics queries are passed separately from SQL text.
    def test_raw_statistics_queries_bind_client_values(self):
        captured = []

        def capture(execute, sql, params, many, context):
            if "questdata_submittedquestfeedback" in sql:
                captured.append((sql, params))
            return execute(sql, params, many, context)

        with connection.execute_wrapper(capture):
            self.most_frequent(5)
            self.most_frequent(5, days=7)
            self.assertEqual(self.client.get(reverse("api-questdata-get-avg-rating")).status_code, 200)

        self.assertEqual(len(captured), 3)
        self.assertEqual(tuple(captured[0][1]), (self.user.id, 5))
        self.assertEqual(tuple(captured[1][1]), (self.user.id, 7, 5))
        average_query = next(sql_params for sql_params in captured if "AVG(feeling_rating)" in sql_params[0])
        self.assertEqual(tuple(average_query[1]), (self.user.id,))
        self.assertTrue(all("%s" in sql for sql, _ in captured))

    def test_most_frequent_within_ignores_older_feedback(self):
        give_feedback(self.user, self.walk, days_ago=10)
        give_feedback(self.user, self.walk, days_ago=10)
        give_feedback(self.user, self.read)
        give_feedback(self.user, self.mine, days_ago=1)

        self.assertEqual(sorted(self.most_frequent(5, days=3)), [("Mine", 1), ("Read", 1)])
        self.assertEqual(dict(self.most_frequent(5, days=30)), {"Walk": 2, "Read": 1, "Mine": 1})

    # Bug #122: The app's current seven-day statistics window remains accepted.
    def test_most_frequent_seven_day_window_is_valid(self):
        with mock.patch.object(views.Quest.objects, "raw", return_value=[]):
            response = self.client.get(
                reverse("api-questdata-get-most-frequent-quests-within", args=[5, 7]))
        self.assertEqual(response.status_code, 200)

    # Bug #122: A zero-day lookback is a valid lower boundary.
    def test_most_frequent_zero_day_window_is_valid(self):
        with mock.patch.object(views.Quest.objects, "raw", return_value=[]):
            response = self.client.get(
                reverse("api-questdata-get-most-frequent-quests-within", args=[5, 0]))
        self.assertEqual(response.status_code, 200)

    # Bug #122: Lookback windows over the supported thirty days are rejected.
    def test_most_frequent_rejects_days_above_limit(self):
        response = self.client.get(
            reverse("api-questdata-get-most-frequent-quests-within", args=[5, 31]))
        self.assertEqual(response.status_code, 400)

    # Bug #122: A negative lookback is rejected by the integer path parameter.
    def test_most_frequent_rejects_negative_days(self):
        response = self.client.get("/api/questdata/get-most-frequent-quests/5/-1")
        self.assertEqual(response.status_code, 404)

    def test_most_frequent_with_no_feedback(self):
        self.assertEqual(self.most_frequent(5), [])
        self.assertEqual(self.most_frequent(5, days=7), [])

    def test_average_rating_across_built_in_and_user_made_quests(self):
        give_feedback(self.user, self.walk, feeling=4)
        give_feedback(self.user, self.mine, feeling=8)
        give_feedback(make_user("bob"), self.walk, feeling=1)

        response = self.client.get(reverse("api-questdata-get-avg-rating"))
        self.assertEqual(response.data["cnt"], 2)
        self.assertEqual(float(response.data["avg"]), 6.0)

    def test_average_rating_with_no_feedback(self):
        response = self.client.get(reverse("api-questdata-get-avg-rating"))
        self.assertEqual(response.data, {"cnt": 0, "avg": "n/a"})

    def test_statistics_require_login(self):
        anonymous = client_for()
        for url in (reverse("api-questdata-get-most-frequent-quests", args=[5]),
                    reverse("api-questdata-get-most-frequent-quests-within", args=[5, 7]),
                    reverse("api-questdata-get-avg-rating")):
            self.assertEqual(anonymous.get(url).status_code, 401)


class RecommendationTests(ApiTestCase):

    def setUp(self):
        super().setUp()
        self.user = make_user()
        self.client = client_for(self.user)

    def recommend(self, limit):
        response = self.client.get(reverse("api-questdata-get-recommendations-for-user", args=[limit]))
        self.assertEqual(response.status_code, 200)
        return [quest["name"] for quest in response.data]

    def prefer(self, quest_type):
        """Make quest_type far more relevant to the user than any other type."""
        UserQuestTypesRelevancyScore.objects.create(user=self.user, type=quest_type, relevancy_score=1000)

    def test_returns_distinct_quests_up_to_the_limit(self):
        for name in ("A", "B", "C"):
            make_quest(name)
        names = self.recommend(2)
        self.assertEqual(len(names), 2)
        self.assertEqual(len(set(names)), 2)

    def test_stops_when_there_are_no_quests_left(self):
        for name in ("A", "B", "C"):
            make_quest(name)
        self.assertEqual(sorted(self.recommend(10)), ["A", "B", "C"])

    def test_no_quests_gives_an_empty_list(self):
        self.assertEqual(self.recommend(5), [])

    # Bug #122: Recommendations reject limits above the maximum exercised by the existing tests.
    def test_recommendation_limit_is_bounded(self):
        response = self.client.get(
            reverse("api-questdata-get-recommendations-for-user", args=[11]))
        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.recommend(0), [])

    def test_picks_shared_public_quests_of_the_preferred_type(self):
        make_quest("Built-in")
        make_submitted_quest("Run", type=QuestType.MOVEMENT, access=AccessibleBy.EVERYONE, is_shared=True)
        self.prefer(QuestType.MOVEMENT)

        # The preferred type has the highest probability, so it's last in the cumulative order
        with mock.patch.object(views.random, "random", return_value=0.999):
            self.assertEqual(self.recommend(1), ["Run"])

    def test_skips_private_and_unshared_quests(self):
        make_quest("Built-in")
        make_submitted_quest("Private", type=QuestType.MOVEMENT, access=AccessibleBy.PRIVATE, is_shared=True)
        make_submitted_quest("Unshared", type=QuestType.MOVEMENT, access=AccessibleBy.EVERYONE, is_shared=False)
        self.prefer(QuestType.MOVEMENT)

        with mock.patch.object(views.random, "random", return_value=0.999):
            self.assertEqual(self.recommend(3), ["Built-in"])

    def test_empty_type_falls_back_to_default_quests(self):
        make_quest("Built-in")
        make_submitted_quest("Default", type=QuestType.DEFAULT, access=AccessibleBy.EVERYONE, is_shared=True)
        self.prefer(QuestType.MOVEMENT)

        with mock.patch.object(views.random, "random", return_value=0.999):
            self.assertEqual(self.recommend(1), ["Default"])

    def test_creates_a_relevancy_score_for_every_type(self):
        self.recommend(1)
        self.assertEqual(UserQuestTypesRelevancyScore.objects.filter(user=self.user).count(), len(QuestType.values))

    def test_pick_quest_with_no_types_returns_none(self):
        self.assertIsNone(views.pick_quest({}, {}, 0.5))

    def test_requires_login(self):
        response = client_for().get(reverse("api-questdata-get-recommendations-for-user", args=[1]))
        self.assertEqual(response.status_code, 401)


class DownloadTests(ApiTestCase):

    def download(self, user=None):
        # download is a plain Django view, so it only sees session logins
        client = client_for()
        if user is not None:
            client.force_login(user)
        return client.get(reverse("api-questdata-download"))

    def test_staff_get_a_csv_of_all_feedback(self):
        user = make_user()
        give_feedback(user, make_quest("Walk"), feeling=7)
        staff = make_user("staff")
        staff.is_staff = True
        staff.save()

        response = self.download(staff)
        self.assertEqual(response["Content-Type"], "text/csv")
        self.assertIn('filename="quest_data.csv"', response["Content-Disposition"])
        rows = list(csv.reader(io.StringIO(response.content.decode())))
        self.assertEqual(rows, [["Username", "Answer", "Quest Rating", "Feeling Rating"],
                                ["alice", "Fine", "5", "7"]])

    def test_non_staff_and_anonymous_are_refused(self):
        for user in (make_user(), None):
            self.assertEqual(self.download(user).content, b"Unauthenticated")
