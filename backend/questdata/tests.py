from django.test import TestCase
from django.urls import reverse
from rest_framework.test import APIClient

from journeys.models import AIGeneratedUserQuest, Journey, Quest, SubmittedQuest
from questdata.models import AIGeneratedUserQuestFeedback, QuestFeedback, SubmittedQuestFeedback
from users.models import User


class GetHistoryTestCase(TestCase):
    """
    Regression test for: "Every history title shows '.../FavouriteQuests', even
    for quests that are not favourited." Quests done outside a journey used to
    get a placeholder journey name such as "FeaturedQuests/FavouriteQuests".
    """

    def setUp(self):
        self.client = APIClient()
        self.user = User.objects.create_user(username="user", password="password")
        self.client.force_authenticate(user=self.user)

    def _feedback(self, model, quest, **extra):
        return model.objects.create(user=self.user, quest=quest, answer="answer",
                                    quest_rating=5, feeling_rating=5, **extra)

    def _history_by_name(self):
        response = self.client.get(reverse("api-questdata-gethistory"))
        self.assertEqual(response.status_code, 200)
        return {entry["quest_name"]: entry for entry in response.data}

    def test_quest_outside_a_journey_has_no_journey(self):
        quest = Quest.objects.create(name="Solo Quest", description="d")
        self._feedback(QuestFeedback, quest)

        entry = self._history_by_name()["Solo Quest"]

        self.assertIsNone(entry["journey"])
        self.assertEqual(entry["quest_type"], "featured")
        self.assertEqual(entry["quest_id"], quest.id)

    def test_quest_in_a_journey_reports_the_journey(self):
        quest = Quest.objects.create(name="Journey Quest", description="d")
        journey = Journey.objects.create(name="Kindness", description="d")
        self._feedback(QuestFeedback, quest, journey=journey)

        entry = self._history_by_name()["Journey Quest"]

        self.assertEqual(entry["journey"], "Kindness")
        self.assertEqual(entry["quest_type"], "featured")

    def test_custom_and_ai_generated_quests_are_labelled_by_type(self):
        custom = SubmittedQuest.objects.create(name="Custom Quest", description="d",
                                               email="user@example.com", user_name="user")
        ai_generated = AIGeneratedUserQuest.objects.create(name="AI Quest", description="d",
                                                           user_name="user")
        self._feedback(SubmittedQuestFeedback, custom)
        self._feedback(AIGeneratedUserQuestFeedback, ai_generated)

        history = self._history_by_name()

        self.assertEqual(history["Custom Quest"]["quest_type"], "custom")
        self.assertIsNone(history["Custom Quest"]["journey"])
        self.assertEqual(history["AI Quest"]["quest_type"], "ai_generated")
        self.assertIsNone(history["AI Quest"]["journey"])
