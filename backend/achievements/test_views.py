"""API tests for the achievements app.

Achievements aren't stored. The view builds them on each request from the
prototypes in models.py and the user's stats, so these tests check the progress
each achievement reports.
"""

from django.urls import reverse

from HappinessAppApi.test_helpers import ApiTestCase, client_for, make_user
from achievements.models import Achievement, AchievementPrototype, AchievementPrototypes, AchievementType
from progress.models import Streaks
from users.models import UserMeta

TITLES = ["The First Step", "Quest Taker", "Adventurer",
          "Streak Builder", "Pyrotechnical", "Wildfire",
          "Friendly", "Good Company", "Thrive Together",
          "Greenhorn", "Seasoned", "Sage"]


class GetAchievementsTests(ApiTestCase):

    def setUp(self):
        super().setUp()
        self.user = make_user()
        self.client = client_for(self.user)

    def achievements(self):
        response = self.client.get(reverse("get-achievements"))
        self.assertEqual(response.status_code, 200)
        return {a["title"]: a for a in response.data}

    def progress(self):
        return {title: a["progress"] for title, a in self.achievements().items()}

    def test_new_user_has_every_achievement_at_zero(self):
        achievements = self.achievements()
        self.assertEqual(list(achievements), TITLES)
        self.assertEqual(achievements["The First Step"],
                         {"title": "The First Step", "description": "Complete 1 quest", "progress": 0, "threshold": 1})
        self.assertEqual(achievements["Friendly"]["description"], "Add your first buddy")
        self.assertEqual(achievements["Wildfire"]["description"], "Achieve a Streak of 10")
        # A new user starts at level 1, so the level achievements aren't at zero
        progress = self.progress()
        self.assertEqual(progress["Greenhorn"], 1)
        self.assertTrue(all(progress[title] == 0 for title in TITLES[:9]))

    def test_progress_comes_from_user_stats_and_stops_at_the_threshold(self):
        UserMeta.objects.filter(user=self.user).update(num_quests_completed=7, level=6)
        Streaks.objects.create(user=self.user, streak=1, longest_streak=4)
        for name in ("bob", "carol"):
            make_user(name).buddy.add(self.user)

        progress = self.progress()
        self.assertEqual([progress[t] for t in ("The First Step", "Quest Taker", "Adventurer")], [1, 5, 7])
        self.assertEqual([progress[t] for t in ("Streak Builder", "Pyrotechnical", "Wildfire")], [2, 4, 4])
        self.assertEqual([progress[t] for t in ("Friendly", "Good Company", "Thrive Together")], [1, 2, 2])
        self.assertEqual([progress[t] for t in ("Greenhorn", "Seasoned", "Sage")], [2, 5, 6])

    def test_streak_achievements_use_the_longest_streak_not_the_current_one(self):
        Streaks.objects.create(user=self.user, streak=1, longest_streak=3)
        self.assertEqual(self.progress()["Pyrotechnical"], 3)

    def test_user_without_meta_gets_404(self):
        user = make_user("nometa", with_meta=False)
        response = client_for(user).get(reverse("get-achievements"))
        self.assertEqual(response.status_code, 404)

    def test_requires_login(self):
        response = client_for().get(reverse("get-achievements"))
        self.assertEqual(response.status_code, 401)


class AchievementModelTests(ApiTestCase):

    def test_prototypes_cover_every_type(self):
        prototypes = AchievementPrototypes().get_achievement_prototypes()
        self.assertEqual([p.title for p in prototypes], TITLES)
        self.assertEqual({p.achievement_type for p in prototypes}, set(AchievementType))

    def test_achievement_copies_its_prototype_and_caps_progress(self):
        prototype = AchievementPrototype("Title", 3, "Desc", AchievementType.BUDDIES)
        achievement = Achievement(prototype, 10)
        self.assertEqual((achievement.title, achievement.threshold, achievement.description,
                          achievement.achievement_type, achievement.progress),
                         ("Title", 3, "Desc", AchievementType.BUDDIES, 3))
        self.assertEqual(Achievement(prototype, 2).progress, 2)
