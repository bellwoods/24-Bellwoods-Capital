"""API tests for the progress app (completing quests, journey progress, streaks and XP).

These are in their own file so they don't conflict with the open PRs that edit
progress/tests.py. The first-day and timezone streak behaviour is left to those
PRs (#52, #60), so the streak tests here use noon UTC, which is the same
calendar day in UTC and in Toronto.

Tests marked @expectedFailure describe the correct behaviour for a known bug,
named in the comment above them. They pass once the bug is fixed; then remove
the decorator.
"""

from datetime import date, datetime, timedelta, timezone as dt_timezone
from unittest import expectedFailure, mock

from django.contrib.contenttypes.models import ContentType
from django.urls import reverse
from rest_framework.authtoken.models import Token
from rest_framework.test import APIClient
from taggit.models import Tag

from HappinessAppApi.test_helpers import ApiTestCase, client_for, make_journey, make_quest, make_user
from journeys.models import (AIGeneratedUserQuest, HistoricalJourney, HistoricalQuest, Journey, LockedQuest,
                             SubmittedJourney, SubmittedJourneyQuests, SubmittedQuest)
from progress import views
from progress.models import (QUEST_COMPLETE, QUEST_INCOMPLETE, QUEST_SKIPPED, Progress, Quest_Score, Streaks,
                             SubmittedProgress)
from questdata.models import (AIGeneratedUserQuestFeedback, QuestCompletion, QuestFeedback, QuestTypeCompletion,
                              SubmittedQuestCompletion, SubmittedQuestFeedback, UserQuestTypesRelevancyScore)
from users.models import (AIGeneratedUserQuestLog, JourneyLog, Playlist_Object, QuestLog, SubmittedQuestLog,
                          UserMeta)

FEEDBACK = {"answer": "It helped", "feeling_rating": 8, "quest_rating": 6, "survey_answer": "yes"}


def at(day, hour=12):
    """A UTC datetime on the given day of June 2026."""
    return datetime(2026, 6, day, hour, tzinfo=dt_timezone.utc)


def token_client(user):
    """A client that sends a real token header. check_complete_journey reads the header."""
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION="Token " + Token.objects.get(user=user).key)
    return client


def make_submitted_journey(owner, quests, name="Mine"):
    journey = SubmittedJourney.objects.create(name=name, description="D", email=owner.email,
                                              user_name=owner.username, created_by=owner)
    for order, quest in enumerate(quests, start=1):
        journey.quests.add(quest)
        SubmittedJourneyQuests.objects.create(journey=journey, quest=quest, order=order)
    return journey


class CompleteQuestTests(ApiTestCase):

    def setUp(self):
        super().setUp()
        self.user = make_user()
        self.client = client_for(self.user)
        self.quest = make_quest("Walk", difficulty=3)
        self.quest.tags.add("outdoors")

    def complete(self, quest=None, **data):
        body = dict(FEEDBACK, **data)
        return self.client.post(reverse("api-progress-completeQuest", args=[(quest or self.quest).id]), body,
                                format="json")

    def meta(self):
        return UserMeta.objects.get(user=self.user)

    def test_complete_from_playground_records_everything(self):
        response = self.complete(numeric_field=12)
        self.assertEqual(response.data, {"Success": "Success"})

        feedback = QuestFeedback.objects.get(user=self.user, quest=self.quest)
        self.assertEqual((feedback.answer, feedback.feeling_rating, feedback.quest_rating, feedback.numeric_field),
                         ("It helped", 8, 6, 12))
        self.assertIsNone(feedback.journey)

        meta = self.meta()
        self.assertEqual(meta.num_quests_completed, 1)
        self.assertEqual(meta.coins, 300)
        self.assertEqual(meta.xp_carryover, 3)
        self.assertEqual(meta.monthly_xp, 3)

        self.assertEqual(Streaks.objects.get(user=self.user).streak, 1)
        self.assertTrue(QuestLog.objects.filter(user=self.user, quest=self.quest).exists())
        self.assertEqual(Quest_Score.objects.get(quest=self.quest).num_times, 1)
        self.assertEqual(self.user.tag_scores.get(tag__name="outdoors").count, 1)
        self.assertTrue(HistoricalQuest.objects.get(user=self.user, quest_id=self.quest.id).completed)
        self.assertEqual(QuestCompletion.objects.get(user=self.user, quest=self.quest).completed_count, 1)
        self.assertEqual(QuestTypeCompletion.objects.get(user=self.user, type="BI").completed_count, 1)

    def test_completing_again_adds_up(self):
        self.complete()
        self.complete(quest_rating=10)
        self.assertEqual(self.meta().num_quests_completed, 2)
        self.assertEqual(self.meta().coins, 600)
        score = Quest_Score.objects.get(quest=self.quest)
        self.assertEqual(score.num_times, 2)
        self.assertEqual(self.user.tag_scores.get(tag__name="outdoors").count, 2)
        self.assertEqual(QuestCompletion.objects.get(user=self.user, quest=self.quest).completed_count, 2)
        self.assertEqual(QuestTypeCompletion.objects.get(user=self.user, type="BI").completed_count, 2)

    def test_day_seven_completion_adds_quest_and_milestone_rewards(self):
        Streaks.objects.create(
            user=self.user,
            streak=6,
            longest_streak=6,
            last_logged=datetime.now(dt_timezone.utc) - timedelta(days=1),
        )

        response = self.complete()

        self.assertEqual(response.status_code, 200)
        self.assertEqual(Streaks.objects.get(user=self.user).streak, 7)
        meta = self.meta()
        self.assertEqual(meta.xp_carryover, 8)  # 3 quest XP + 5 milestone XP
        self.assertEqual(meta.monthly_xp, 8)
        self.assertEqual(meta.coins, 550)  # 300 quest coins + 250 milestone coins

    # #124: completing a quest again used to add a second log row
    def test_completing_again_keeps_one_log(self):
        self.complete()
        self.complete()
        self.assertEqual(QuestLog.objects.filter(user=self.user).count(), 1)

    def test_completing_again_moves_last_log_to_today(self):
        self.complete()
        QuestLog.objects.filter(user=self.user).update(last_log=date(2020, 1, 1))
        self.complete()
        self.assertEqual(QuestLog.objects.get(user=self.user).last_log, date.today())

    def test_existing_duplicate_logs_do_not_break_completion(self):
        # Users can already have duplicate rows from before #124 was fixed
        QuestLog.objects.create(user=self.user, quest=self.quest)
        QuestLog.objects.create(user=self.user, quest=self.quest)
        self.assertEqual(self.complete().status_code, 200)
        self.assertEqual(QuestLog.objects.filter(user=self.user).count(), 2)

    def test_jid_zero_or_missing_means_playground(self):
        self.complete(jid=0)
        self.complete(jid="not a number")
        self.assertEqual(QuestFeedback.objects.filter(journey__isnull=True).count(), 2)

    def test_complete_in_builtin_journey(self):
        other = make_quest("Other")
        journey = make_journey("Calm", quests=[self.quest, other])
        Progress.objects.create(user=self.user, journey=journey, quest=self.quest, progress=0)
        Quest_Score.objects.create(quest=self.quest, score=10, num_times=2)

        self.complete(jid=journey.id)
        self.assertEqual(Progress.objects.get(user=self.user, quest=self.quest).progress, 1)
        self.assertEqual(QuestFeedback.objects.get(user=self.user).journey, journey)
        self.assertEqual(Quest_Score.objects.get(quest=self.quest).num_times, 3)

        # A quest without a progress row gets one
        self.complete(quest=other, jid=journey.id)
        self.assertEqual(Progress.objects.get(user=self.user, quest=other).progress, 1)

    def test_complete_in_submitted_journey(self):
        journey = make_submitted_journey(self.user, [self.quest])
        SubmittedProgress.objects.create(user=self.user, journey=journey, quest=self.quest, progress=0)
        self.complete(jid=journey.id)
        self.assertEqual(SubmittedProgress.objects.get(user=self.user).progress, 1)
        # Feedback is only stored for builtin journeys
        self.assertFalse(QuestFeedback.objects.exists())

    def test_complete_in_submitted_journey_without_progress_row(self):
        journey = make_submitted_journey(self.user, [self.quest])
        self.complete(jid=journey.id)
        self.assertEqual(SubmittedProgress.objects.get(user=self.user).progress, 1)

    def test_completing_last_quest_completes_journey_history(self):
        other = make_quest("Other")
        journey = make_journey("Calm", quests=[self.quest, other])
        journey_type = ContentType.objects.get_for_model(Journey)
        self.complete()
        self.assertFalse(HistoricalJourney.objects.filter(journey_id=journey.id, content_type=journey_type).exists())
        self.complete(quest=other)
        self.assertTrue(HistoricalJourney.objects.get(journey_id=journey.id, user=self.user).completed)

    def test_requires_login(self):
        response = client_for().post(reverse("api-progress-completeQuest", args=[self.quest.id]), FEEDBACK)
        self.assertEqual(response.status_code, 401)

    # Bug #38: a quest without a difficulty crashes on `quest.difficulty * 100` (500), after the
    # feedback and streak have already been saved
    @expectedFailure
    def test_quest_without_difficulty(self):
        quest = make_quest("No difficulty", difficulty=None)
        self.client.raise_request_exception = False
        self.assertEqual(self.complete(quest=quest).status_code, 200)
        self.assertEqual(self.meta().num_quests_completed, 1)

    # Known bug: a jid that matches no journey leaves `journey` undefined, so the
    # view crashes with NameError (500)
    @expectedFailure
    def test_unknown_journey_id(self):
        self.client.raise_request_exception = False
        self.assertEqual(self.complete(jid=999999).status_code, 200)

    # Known bug: missing feedback fields raise KeyError (500) instead of returning 400
    @expectedFailure
    def test_missing_feedback_returns_400(self):
        self.client.raise_request_exception = False
        response = self.client.post(reverse("api-progress-completeQuest", args=[self.quest.id]), {}, format="json")
        self.assertEqual(response.status_code, 400)

    # Known bug: ratings outside 1-10 are saved, because model validators don't run
    # on save()
    @expectedFailure
    def test_out_of_range_rating_is_rejected(self):
        self.assertEqual(self.complete(feeling_rating=50).status_code, 400)
        self.assertFalse(QuestFeedback.objects.exists())

    # Known bug: a missing quest raises DoesNotExist (500) instead of returning 404
    @expectedFailure
    def test_missing_quest_returns_404(self):
        self.client.raise_request_exception = False
        response = self.client.post(reverse("api-progress-completeQuest", args=[999999]), FEEDBACK, format="json")
        self.assertEqual(response.status_code, 404)

    # #45: the skipQuest URL used to point at complete_quest, so skipping a quest counted as
    # completing it (streak, XP, coins). See SkipQuestTests for the skip itself.
    def test_skipping_a_quest_does_not_complete_it(self):
        self.client.post(f"/api/progress/skipQuest/{self.quest.id}/", FEEDBACK, format="json")
        self.assertEqual(self.meta().num_quests_completed, 0)
        self.assertFalse(Streaks.objects.filter(user=self.user).exists())

    # Bug #125: is_journey_complete looks at every user's quest history,
    # so a journey counts as complete for you once anyone has completed its quests
    @expectedFailure
    def test_other_users_progress_does_not_complete_my_journey(self):
        other = make_quest("Other")
        journey = make_journey("Calm", quests=[self.quest, other])
        bob = make_user("bob")
        for quest in (self.quest, other):
            client_for(bob).post(reverse("api-progress-completeQuest", args=[quest.id]), FEEDBACK, format="json")
        self.complete()
        self.assertFalse(HistoricalJourney.objects.filter(user=self.user, journey_id=journey.id).exists())


class OtherQuestKindTests(ApiTestCase):

    def setUp(self):
        super().setUp()
        self.user = make_user()
        self.client = client_for(self.user)

    def test_complete_submitted_quest(self):
        quest = SubmittedQuest.objects.create(name="Mine", description="D", email="a", user_name="alice",
                                              difficulty=2, type="MF")
        url = reverse("api-progress-completeSubmittedQuest", args=[quest.id])
        self.assertEqual(self.client.post(url, FEEDBACK, format="json").data, {"Success": "Success"})
        self.client.post(url, FEEDBACK, format="json")

        self.assertEqual(SubmittedQuestFeedback.objects.filter(user=self.user).count(), 2)
        self.assertEqual(SubmittedQuestCompletion.objects.get(user=self.user).completed_count, 2)
        self.assertEqual(QuestTypeCompletion.objects.get(user=self.user, type="MF").completed_count, 2)
        meta = UserMeta.objects.get(user=self.user)
        self.assertEqual((meta.num_quests_completed, meta.xp_carryover), (2, 4))
        self.assertTrue(HistoricalQuest.objects.get(user=self.user, quest_id=quest.id).completed)

    # #124: see CompleteQuestTests.test_completing_again_keeps_one_log
    def test_completing_submitted_quest_again_keeps_one_log(self):
        quest = SubmittedQuest.objects.create(name="Mine", description="D", email="a", user_name="alice",
                                              difficulty=2)
        for _ in range(2):
            self.client.post(reverse("api-progress-completeSubmittedQuest", args=[quest.id]), FEEDBACK,
                             format="json")
        self.assertEqual(SubmittedQuestLog.objects.filter(user=self.user).count(), 1)

    # Completing the AI quest again keeps one log row (#124). (Completion
    # used to return 400 because of complete_history; #62 fixed that.)
    def test_complete_ai_generated_quest(self):
        quest = AIGeneratedUserQuest.objects.create(user_name="alice", name="AI", description="D", difficulty=5)
        url = reverse("api-progress-completeAIGeneratedUserQuest", args=[quest.id])
        self.assertEqual(self.client.post(url, FEEDBACK, format="json").data, {"Success": "Success"})
        self.client.post(url, FEEDBACK, format="json")
        self.assertEqual(AIGeneratedUserQuestFeedback.objects.filter(user=self.user).count(), 2)
        self.assertEqual(AIGeneratedUserQuestLog.objects.filter(user=self.user).count(), 1)
        self.assertEqual(UserMeta.objects.get(user=self.user).xp_carryover, 10)


class LockedQuestCompletionTests(ApiTestCase):
    """Quests bought from the shop (issue #112)."""

    def setUp(self):
        super().setUp()
        self.user = make_user()
        self.client = client_for(self.user)
        self.shop_quest = LockedQuest.objects.create(name="Digital Detox", description="D", difficulty=6,
                                                     unlock_price=300)

    def complete(self, quest=None):
        return self.client.post(reverse("api-progress-completeLockedQuest", args=[(quest or self.shop_quest).id]),
                                FEEDBACK, format="json")

    def meta(self):
        return UserMeta.objects.get(user=self.user)

    def test_completing_a_bought_quest_gives_xp(self):
        self.user.unlocked_quests.add(self.shop_quest)
        UserMeta.objects.filter(user=self.user).update(xp_carryover=64, monthly_xp=64)

        response = self.complete()
        self.assertEqual(response.data, {"Success": "Success"})
        meta = self.meta()
        self.assertEqual((meta.xp_carryover, meta.monthly_xp, meta.num_quests_completed), (70, 70, 1))
        self.assertEqual(Streaks.objects.get(user=self.user).streak, 1)

    def test_uses_the_shop_quest_not_a_regular_quest_with_the_same_id(self):
        # Shop quests and regular quests are separate tables, so their ids can collide
        regular = make_quest("Regular", difficulty=1)
        shop_quest = LockedQuest.objects.create(id=regular.id, name="Shop", description="D", difficulty=4)
        self.user.unlocked_quests.add(shop_quest)

        self.complete(quest=shop_quest)
        self.assertEqual(self.meta().xp_carryover, 4)

    def test_a_quest_you_have_not_bought_cannot_be_completed(self):
        response = self.complete()
        self.assertEqual(response.status_code, 403)
        meta = self.meta()
        self.assertEqual((meta.xp_carryover, meta.num_quests_completed), (0, 0))
        self.assertFalse(Streaks.objects.filter(user=self.user).exists())

    def test_missing_shop_quest_returns_404(self):
        response = self.client.post(reverse("api-progress-completeLockedQuest", args=[999999]), FEEDBACK,
                                    format="json")
        self.assertEqual(response.status_code, 404)

    def test_requires_login(self):
        response = client_for().post(reverse("api-progress-completeLockedQuest", args=[self.shop_quest.id]),
                                     FEEDBACK)
        self.assertEqual(response.status_code, 401)


class XpTests(ApiTestCase):

    def setUp(self):
        super().setUp()
        self.user = make_user()

    def meta(self):
        return UserMeta.objects.get(user=self.user)

    def test_levels_up_and_carries_over_xp(self):
        UserMeta.objects.filter(user=self.user).update(xp_carryover=98, monthly_xp=98)
        views.update_xp(self.user, make_quest("Q", difficulty=5))
        meta = self.meta()
        self.assertEqual((meta.level, meta.xp_carryover, meta.monthly_xp), (2, 3, 103))

    def test_several_levels_at_once(self):
        UserMeta.objects.filter(user=self.user).update(xp_carryover=250)
        views.update_xp(self.user, make_quest("Q", difficulty=1))
        self.assertEqual((self.meta().level, self.meta().xp_carryover), (3, 51))

    def test_minimum_one_xp(self):
        views.update_xp(self.user, make_quest("None", difficulty=None))
        views.update_xp(self.user, make_quest("Zero", difficulty=0))
        self.assertEqual(self.meta().xp_carryover, 2)

    def test_user_without_meta_is_ignored(self):
        views.update_xp(make_user("nometa", with_meta=False), make_quest("Q"))


class RecommendationScoreTests(ApiTestCase):

    def setUp(self):
        super().setUp()
        self.user = make_user()

    def test_completing_a_quest_raises_its_type_score(self):
        views.trigger_quest_completion_action(self.user, make_quest("Q"), "BI", True)
        self.assertGreater(UserQuestTypesRelevancyScore.objects.get(user=self.user, type="BI").relevancy_score, 1)


class StreakTests(ApiTestCase):

    def setUp(self):
        super().setUp()
        self.user = make_user()
        self.quest = make_quest("Q")

    def complete_at(self, when):
        with mock.patch("django.utils.timezone.now", return_value=when):
            views.update_streaks(self.user)

    def streak(self):
        return Streaks.objects.get(user=self.user)

    def get_streak_at(self, when):
        with mock.patch("django.utils.timezone.now", return_value=when):
            return client_for(self.user).get(reverse("streak")).data

    def test_consecutive_days_grow_the_streak(self):
        Streaks.objects.create(user=self.user, streak=1, longest_streak=1, last_logged=at(1))
        self.complete_at(at(2))
        self.complete_at(at(3))
        self.assertEqual((self.streak().streak, self.streak().longest_streak), (3, 3))

    def test_same_day_does_not_change_streak(self):
        Streaks.objects.create(user=self.user, streak=2, longest_streak=2, last_logged=at(1, 12))
        self.complete_at(at(1, 15))
        self.assertEqual(self.streak().streak, 2)
        self.assertEqual(self.streak().last_logged, at(1, 12))

    def reward_at(self, when):
        with mock.patch("django.utils.timezone.now", return_value=when):
            return views.update_streak_and_reward(self.user)

    def rewards(self):
        meta = UserMeta.objects.get(user=self.user)
        return meta.xp_carryover, meta.monthly_xp, meta.coins

    def test_seven_day_milestone_grants_xp_and_coins(self):
        Streaks.objects.create(user=self.user, streak=6, longest_streak=6, last_logged=at(1))

        self.assertEqual(self.reward_at(at(2)), 7)

        self.assertEqual(self.rewards(), (5, 5, 250))

    def test_same_day_completion_does_not_repeat_milestone_reward(self):
        Streaks.objects.create(user=self.user, streak=6, longest_streak=6, last_logged=at(1))

        self.reward_at(at(2, 12))
        self.assertIsNone(self.reward_at(at(2, 15)))

        self.assertEqual(self.streak().streak, 7)
        self.assertEqual(self.rewards(), (5, 5, 250))

    def test_every_multiple_of_seven_is_rewarded(self):
        Streaks.objects.create(user=self.user, streak=20, longest_streak=20, last_logged=at(1))

        self.assertEqual(self.reward_at(at(2)), 21)

        self.assertEqual(self.rewards(), (5, 5, 250))

    def test_rebuilt_seven_day_streak_is_rewarded_again(self):
        Streaks.objects.create(user=self.user, streak=6, longest_streak=10, last_logged=at(1))

        # The missed day resets the active streak to one without a reward.
        self.assertIsNone(self.reward_at(at(3)))
        for day in range(4, 10):
            milestone = self.reward_at(at(day))

        self.assertEqual(milestone, 7)
        self.assertEqual(self.rewards(), (5, 5, 250))

    def test_missed_day_restarts_streak_but_keeps_longest(self):
        Streaks.objects.create(user=self.user, streak=4, longest_streak=4, last_logged=at(1))
        self.complete_at(at(3))
        self.assertEqual((self.streak().streak, self.streak().longest_streak), (1, 4))

    def test_longest_only_grows_past_previous_best(self):
        Streaks.objects.create(user=self.user, streak=1, longest_streak=5, last_logged=at(1))
        self.complete_at(at(2))
        self.assertEqual((self.streak().streak, self.streak().longest_streak), (2, 5))

    def test_first_completion_creates_streak(self):
        self.complete_at(at(1))
        self.assertEqual((self.streak().streak, self.streak().longest_streak), (1, 1))

    def test_errors_are_raised(self):
        with mock.patch.object(Streaks.objects, "filter", side_effect=RuntimeError("db down")):
            with self.assertRaises(RuntimeError):
                views.update_streaks(self.user)

    def test_get_streak(self):
        Streaks.objects.create(user=self.user, streak=3, longest_streak=6, last_logged=at(1))
        data = self.get_streak_at(at(2))
        self.assertEqual((data["Success"], data["streak"], data["longest_streak"]), (True, 3, 6))
        self.assertEqual(self.get_streak_at(at(1, 18))["streak"], 3)

    def test_get_streak_resets_broken_streak(self):
        Streaks.objects.create(user=self.user, streak=3, longest_streak=6, last_logged=at(1))
        data = self.get_streak_at(at(3))
        self.assertEqual((data["streak"], data["longest_streak"]), (0, 6))
        self.assertEqual(self.streak().streak, 0)

    def test_get_streak_without_any(self):
        self.assertEqual(client_for(self.user).get(reverse("streak")).data, {"Success": False})

    def test_get_streak_error_is_swallowed(self):
        with mock.patch.object(Streaks.objects, "get", side_effect=RuntimeError("db down")):
            self.assertEqual(client_for(self.user).get(reverse("streak")).data, {})


class JourneyProgressTests(ApiTestCase):

    def setUp(self):
        super().setUp()
        self.user = make_user()
        self.client = client_for(self.user)
        self.one, self.two = make_quest("One"), make_quest("Two")
        self.journey = make_journey("Calm", quests=[self.one, self.two])

    def test_progress_lists_completed_and_skipped(self):
        three = make_quest("Three")
        self.journey.quests.add(three)
        Progress.objects.create(user=self.user, journey=self.journey, quest=self.one, progress=QUEST_COMPLETE)
        Progress.objects.create(user=self.user, journey=self.journey, quest=self.two, progress=QUEST_SKIPPED)
        Progress.objects.create(user=self.user, journey=self.journey, quest=three, progress=QUEST_INCOMPLETE)
        data = self.client.get(reverse("api-progress-getJourneyProgress", args=[self.journey.id])).data
        self.assertEqual([q["name"] for q in data["completed"]], ["One"])
        # Unfinished quests aren't skipped
        self.assertEqual([q["name"] for q in data["skipped"]], ["Two"])

    def test_journey_progress_builtin(self):
        Progress.objects.create(user=self.user, journey=self.journey, quest=self.one, progress=1)
        Progress.objects.create(user=self.user, journey=self.journey, quest=self.two, progress=0)
        Playlist_Object.objects.create(user=self.user, quest=self.one, time_added=at(1))
        data = self.client.get(reverse("api-progress-getJourneyProgressNew", args=[self.journey.id])).data
        self.assertTrue(data["Success"])
        self.assertFalse(data["is_complete"])
        self.assertEqual([(q["name"], q["completed"], q["is_playlist"]) for q in data["data"]],
                         [("One", True, True), ("Two", False, False)])

    def test_journey_progress_complete(self):
        for quest in (self.one, self.two):
            Progress.objects.create(user=self.user, journey=self.journey, quest=quest, progress=1)
        data = self.client.get(reverse("api-progress-getJourneyProgressNew", args=[self.journey.id])).data
        self.assertTrue(data["is_complete"])

    def test_journey_progress_submitted(self):
        journey = make_submitted_journey(self.user, [self.one, self.two])
        SubmittedProgress.objects.create(user=self.user, journey=journey, quest=self.one, progress=1)
        SubmittedProgress.objects.create(user=self.user, journey=journey, quest=self.two, progress=0)
        data = self.client.get(reverse("api-progress-getJourneyProgressNew", args=[journey.id])).data
        self.assertEqual([q["completed"] for q in data["data"]], [True, False])
        self.assertFalse(data["is_complete"])

    def test_journey_progress_unknown(self):
        self.assertEqual(self.client.get(reverse("api-progress-getJourneyProgressNew", args=[999999])).data,
                         {"response": "Failure"})

    def test_journey_progress_errors_are_swallowed(self):
        with mock.patch.object(views.Progress.objects, "filter", side_effect=RuntimeError("db down")):
            data = self.client.get(reverse("api-progress-getJourneyProgressNew", args=[self.journey.id])).data
        self.assertIsNone(data["Success"])
        journey = make_submitted_journey(self.user, [self.one])
        with mock.patch.object(views.SubmittedProgress.objects, "filter", side_effect=RuntimeError("db down")):
            data = self.client.get(reverse("api-progress-getJourneyProgressNew", args=[journey.id])).data
        self.assertIsNone(data["Success"])

    def test_incomplete_journeys(self):
        finished = make_journey("Finished", quests=[make_quest("Done")])
        untouched = make_journey("Untouched", quests=[make_quest("Never")])
        Progress.objects.create(user=self.user, journey=self.journey, quest=self.one, progress=1)
        Progress.objects.create(user=self.user, journey=finished, quest=finished.quests.get(), progress=1)
        data = self.client.get(reverse("api-progress-incompleteJourney")).data
        self.assertEqual([j["name"] for j in data], ["Calm"])
        self.assertEqual(len(data[0]["quests"]), 2)
        self.assertNotIn(untouched.name, [j["name"] for j in data])

    def test_incomplete_journeys_with_unfinished_quest(self):
        Progress.objects.create(user=self.user, journey=self.journey, quest=self.one, progress=1)
        Progress.objects.create(user=self.user, journey=self.journey, quest=self.two, progress=0)
        self.assertEqual([j["name"] for j in self.client.get(reverse("api-progress-incompleteJourney")).data],
                         ["Calm"])

    def test_skipped_quests_count_as_done_for_incomplete_journeys(self):
        Progress.objects.create(user=self.user, journey=self.journey, quest=self.one, progress=QUEST_COMPLETE)
        Progress.objects.create(user=self.user, journey=self.journey, quest=self.two, progress=QUEST_SKIPPED)
        self.assertEqual(self.client.get(reverse("api-progress-incompleteJourney")).data, [])

    def test_journey_progress_reports_skipped_quests(self):
        Progress.objects.create(user=self.user, journey=self.journey, quest=self.one, progress=QUEST_SKIPPED)
        Progress.objects.create(user=self.user, journey=self.journey, quest=self.two, progress=QUEST_INCOMPLETE)
        data = self.client.get(reverse("api-progress-getJourneyProgressNew", args=[self.journey.id])).data
        self.assertEqual([(q["name"], q["completed"], q["skipped"]) for q in data["data"]],
                         [("One", False, True), ("Two", False, False)])
        self.assertFalse(data["is_complete"])

        Progress.objects.filter(quest=self.two).update(progress=QUEST_COMPLETE)
        data = self.client.get(reverse("api-progress-getJourneyProgressNew", args=[self.journey.id])).data
        self.assertTrue(data["is_complete"])

    # #196: a started user-made journey never showed up in the Active tab
    def test_incomplete_journeys_include_started_user_journeys(self):
        started = make_submitted_journey(self.user, [self.two, self.one], name="Mine")
        finished = make_submitted_journey(self.user, [self.one], name="Finished")
        make_submitted_journey(self.user, [self.one], name="Not started")
        for journey in (started, finished):
            self.user.active_subjourneys.add(journey)
        SubmittedProgress.objects.create(user=self.user, journey=started, quest=self.two, progress=1)
        SubmittedProgress.objects.create(user=self.user, journey=started, quest=self.one, progress=0)
        SubmittedProgress.objects.create(user=self.user, journey=finished, quest=self.one, progress=1)

        data = self.client.get(reverse("api-progress-incompleteJourney")).data
        self.assertEqual([j["name"] for j in data], ["Mine"])
        self.assertEqual([q["name"] for q in data[0]["quests"]], ["Two", "One"])
        self.assertTrue(data[0]["is_user_journey"])

    def test_drop_journey(self):
        other = make_journey("Other", quests=[self.one])
        Progress.objects.create(user=self.user, journey=self.journey, quest=self.one, progress=1)
        Progress.objects.create(user=self.user, journey=other, quest=self.one, progress=1)
        self.assertEqual(self.client.delete(reverse("api-progress-dropJourney", args=[self.journey.id])).data,
                         {"success": "Success"})
        self.assertEqual(list(Progress.objects.values_list("journey", flat=True)), [other.id])

    def test_drop_journey_without_progress(self):
        self.assertEqual(self.client.delete(reverse("api-progress-dropJourney", args=[self.journey.id])).data,
                         {"success": "Failure"})

    def test_completed_history(self):
        Progress.objects.create(user=self.user, journey=self.journey, quest=self.one, progress=1)
        Progress.objects.create(user=self.user, journey=self.journey, quest=self.two, progress=0)
        data = self.client.get(reverse("quest-history")).data["completed"]
        self.assertEqual([(p["quest"]["name"], p["journey"]["name"]) for p in data], [("One", "Calm")])


class CheckCompleteJourneyTests(ApiTestCase):

    def setUp(self):
        super().setUp()
        self.user = make_user()
        self.client = token_client(self.user)
        self.one, self.two = make_quest("One"), make_quest("Two")

    def check(self, journey):
        return self.client.get(reverse("api-progress-getCompletedJourneys", args=[journey.id])).json()

    def test_builtin_journey_complete(self):
        journey = make_journey("Calm", quests=[self.one, self.two])
        self.user.active_journeys.add(journey)
        for quest in (self.one, self.two):
            Progress.objects.create(user=self.user, journey=journey, quest=quest, progress=1)

        self.assertEqual(self.check(journey), {"response": "true"})
        self.assertFalse(Progress.objects.exists())
        self.assertFalse(self.user.active_journeys.exists())
        self.assertTrue(JourneyLog.objects.filter(user=self.user, journey=journey).exists())


    # #124: see CompleteQuestTests.test_completing_again_keeps_one_log
    def test_completing_journey_again_keeps_one_log(self):
        journey = make_journey("Calm", quests=[self.one])
        for _ in range(2):
            self.user.active_journeys.add(journey)
            Progress.objects.create(user=self.user, journey=journey, quest=self.one, progress=1)
            self.check(journey)
        self.assertEqual(JourneyLog.objects.filter(user=self.user).count(), 1)

    def test_builtin_journey_incomplete(self):
        journey = make_journey("Calm", quests=[self.one, self.two])
        Progress.objects.create(user=self.user, journey=journey, quest=self.one, progress=1)
        self.assertEqual(self.check(journey), {"response": "false"})
        Progress.objects.create(user=self.user, journey=journey, quest=self.two, progress=0)
        self.assertEqual(self.check(journey), {"response": "false"})
        self.assertEqual(Progress.objects.count(), 2)

    def test_builtin_journey_error(self):
        journey = make_journey("Calm", quests=[self.one])
        self.user.active_journeys.add(journey)
        self.client.raise_request_exception = False
        with mock.patch.object(views.Progress.objects, "filter", side_effect=RuntimeError("db down")):
            response = self.client.get(reverse("api-progress-getCompletedJourneys", args=[journey.id]))
        self.assertEqual(response.status_code, 500)

    def test_submitted_journey_complete(self):
        journey = make_submitted_journey(self.user, [self.one, self.two])
        self.user.active_subjourneys.add(journey)
        for quest in (self.one, self.two):
            SubmittedProgress.objects.create(user=self.user, journey=journey, quest=quest, progress=1)
        self.assertEqual(self.check(journey), {"response": "true"})
        self.assertFalse(SubmittedProgress.objects.exists())
        self.assertFalse(self.user.active_subjourneys.exists())

    def test_submitted_journey_incomplete(self):
        journey = make_submitted_journey(self.user, [self.one, self.two])
        SubmittedProgress.objects.create(user=self.user, journey=journey, quest=self.one, progress=0)
        self.assertEqual(self.check(journey), {"response": "false"})

    def test_submitted_journey_error_is_not_complete(self):
        journey = make_submitted_journey(self.user, [self.one])
        with mock.patch.object(views.SubmittedProgress.objects, "filter",
                               side_effect=[RuntimeError("db down"), SubmittedProgress.objects.none()]):
            self.assertEqual(self.check(journey), {"response": "false"})

    # Bug #125: a user-made journey with no progress at all was reported as
    # complete, because the check only looped over existing progress rows
    def test_submitted_journey_without_progress_is_not_complete(self):
        self.assertEqual(self.check(make_submitted_journey(self.user, [self.one])), {"response": "false"})

    def test_unknown_journey(self):
        self.assertEqual(self.client.get(reverse("api-progress-getCompletedJourneys", args=[999999])).data,
                         {"response": "Failure"})


class SkipQuestTests(ApiTestCase):

    def setUp(self):
        super().setUp()
        self.user = make_user()
        self.client = token_client(self.user)
        self.one, self.two = make_quest("One", difficulty=3), make_quest("Two")
        self.journey = make_journey("Calm", quests=[self.one, self.two])
        self.user.active_journeys.add(self.journey)
        views.start_journey(self.user, self.journey.id)

    def skip(self, quest=None, jid=None):
        body = {"jid": self.journey.id if jid is None else jid}
        return self.client.post(reverse("api-progress-skipQuest", args=[(quest or self.one).id]), body,
                                format="json")

    def state(self, quest, journey=None):
        return Progress.objects.get(user=self.user, quest=quest, journey=journey or self.journey).progress

    def test_skip_marks_quest_skipped_and_awards_nothing(self):
        meta_before = UserMeta.objects.get(user=self.user)
        response = self.skip()
        self.assertEqual(response.data, {"Success": "Success"})
        self.assertEqual(self.state(self.one), QUEST_SKIPPED)
        self.assertEqual(self.state(self.two), QUEST_INCOMPLETE)

        meta = UserMeta.objects.get(user=self.user)
        self.assertEqual((meta.num_quests_completed, meta.coins, meta.xp_carryover, meta.monthly_xp, meta.level),
                         (meta_before.num_quests_completed, meta_before.coins, meta_before.xp_carryover,
                          meta_before.monthly_xp, meta_before.level))
        self.assertFalse(Streaks.objects.filter(user=self.user).exists())
        self.assertFalse(QuestFeedback.objects.exists())
        self.assertFalse(QuestLog.objects.exists())
        self.assertFalse(HistoricalQuest.objects.exists())
        self.assertFalse(QuestCompletion.objects.exists())

    def test_skip_only_changes_the_given_journey(self):
        other = make_journey("Other", quests=[self.one])
        views.start_journey(self.user, other.id)
        self.skip(jid=other.id)
        self.assertEqual(self.state(self.one, other), QUEST_SKIPPED)
        self.assertEqual(self.state(self.one), QUEST_INCOMPLETE)

    def test_skip_needs_a_journey_id(self):
        response = self.client.post(reverse("api-progress-skipQuest", args=[self.one.id]), {}, format="json")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.state(self.one), QUEST_INCOMPLETE)

    def test_skip_unknown_quest(self):
        response = self.client.post(reverse("api-progress-skipQuest", args=[999999]), {"jid": self.journey.id},
                                    format="json")
        self.assertEqual(response.status_code, 404)

    def test_skip_quest_not_in_my_journey(self):
        self.assertEqual(self.skip(quest=make_quest("Elsewhere")).status_code, 404)
        # Another user's journey progress doesn't count
        bob = make_user("bob")
        bob_journey = make_journey("Bob's", quests=[self.one])
        views.start_journey(bob, bob_journey.id)
        self.assertEqual(self.skip(jid=bob_journey.id).status_code, 404)
        self.assertEqual(Progress.objects.get(user=bob).progress, QUEST_INCOMPLETE)

    def test_cannot_skip_a_completed_quest(self):
        Progress.objects.filter(quest=self.one).update(progress=QUEST_COMPLETE)
        self.assertEqual(self.skip().status_code, 400)
        self.assertEqual(self.state(self.one), QUEST_COMPLETE)

    def test_skip_with_get_is_not_allowed(self):
        response = self.client.get(reverse("api-progress-skipQuest", args=[self.one.id]))
        self.assertEqual(response.status_code, 405)

    def test_skipped_quest_can_be_completed_later(self):
        self.skip()
        self.client.post(reverse("api-progress-completeQuest", args=[self.one.id]),
                         dict(FEEDBACK, jid=self.journey.id), format="json")
        self.assertEqual(self.state(self.one), QUEST_COMPLETE)
        self.assertEqual(UserMeta.objects.get(user=self.user).num_quests_completed, 1)

    def test_skipping_the_last_quest_finishes_the_journey(self):
        self.client.post(reverse("api-progress-completeQuest", args=[self.one.id]),
                         dict(FEEDBACK, jid=self.journey.id), format="json")
        self.skip(quest=self.two)
        check = self.client.get(reverse("api-progress-getCompletedJourneys", args=[self.journey.id])).json()
        self.assertEqual(check, {"response": "true"})
        self.assertFalse(self.user.active_journeys.exists())
        self.assertTrue(JourneyLog.objects.filter(user=self.user, journey=self.journey).exists())
        # Skipping doesn't put the journey in the user's completed history
        self.assertFalse(HistoricalJourney.objects.filter(user=self.user, journey_id=self.journey.id).exists())

    def test_skip_in_user_made_journey(self):
        journey = make_submitted_journey(self.user, [self.one, self.two], name="Mine")
        self.user.active_subjourneys.add(journey)
        views.start_submitted_journey(self.user, journey.id)
        self.assertEqual(self.skip(jid=journey.id).status_code, 200)
        self.assertEqual(SubmittedProgress.objects.get(user=self.user, journey=journey, quest=self.one).progress,
                         QUEST_SKIPPED)

        self.skip(quest=self.two, jid=journey.id)
        check = self.client.get(reverse("api-progress-getCompletedJourneys", args=[journey.id])).json()
        self.assertEqual(check, {"response": "true"})
        self.assertFalse(self.user.active_subjourneys.exists())
