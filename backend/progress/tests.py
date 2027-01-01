from unittest import mock

from django.db import DatabaseError
from django.test import TestCase, RequestFactory
from .models import *
from .views import *
from django.urls import reverse
from rest_framework.authtoken.models import Token
from rest_framework.test import APIClient

from users.models import User, UserMeta
from users.tests import UserTestCase

from datetime import date, timedelta

from datetime import datetime
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, patch

import pytz
from django.test import SimpleTestCase, override_settings
from rest_framework.test import APIRequestFactory, force_authenticate

from progress import views

# Create your tests here.

@override_settings(TIME_ZONE='UTC')
class StreakTestCase(TestCase):
    """
    Test Cases for Streaks
    """
    client: APIClient
    factory: RequestFactory
    user: User

    def setUp(self) -> None:
        self.client = APIClient()
        self.factory = RequestFactory()

        # Create a sample user
        new_user = User.objects.create_user(
                username="username",
                email="test@test.com",
                password="password"
            )
        new_user.is_active = False
        print("Trying to save user ...")
        new_user.save()

        print("Trying to save user meta ...")
        UserMeta(
                user=new_user, 
                firstname="firstname",
                lastname="lastname",
                age=900, 
                sex="M"
            ).save()

        print("Trying to get user ...")
        self.user = User.objects.get(username="username")

        self.quest = Quest.objects.create(name="Quest", description="Description", difficulty=1)

        # Freeze at 10 p.m. Toronto / 02:00 UTC the following day. Requests
        # without X-Timezone use UTC, so the previous completion must too.
        self.now = datetime(2026, 6, 15, 2, 0, tzinfo=pytz.UTC)
        clock = patch.object(views.dj_timezone, 'now', return_value=self.now)
        clock.start()
        self.addCleanup(clock.stop)
        Streaks.objects.create(
            user=self.user, streak=1, longest_streak=1,
            last_logged=self.now - timedelta(days=1),
        )

    def complete_quest_as_user(self, **headers):
        """Complete self.quest as the logged-in test user."""
        data = {
            "jid": None,
            "answer": "answer",
            "feeling_rating": 5,
            "quest_rating": 5,
            "survey_answer": "surveyAnswer"
        }
        request = self.factory.post(path='completeQuest/<int:qid>/', data=data, content_type='application/json', **headers)
        force_authenticate(request, user=self.user)
        return complete_quest(request, self.quest.pk)

    """
    Test that when the user completes a quest
        the longest_streak attribute correctly updates
    """
    def test_longest_streak(self) -> None:
        response = self.complete_quest_as_user()

        # Ensure the function passes
        self.assertEqual(response.status_code, 200)

        try:
            # Get the streak objects that was just updated
            current_streak = Streaks.objects.get(user=self.user)

            # Check that the longest_streak has been updated
            assert current_streak.longest_streak == 2

        except Exception as e:
            print(e)
            assert False

    def test_first_day_two_quests_streak_is_one(self) -> None:
        """A brand-new user completing two quests on the same day has a streak of 1, not 2."""
        Streaks.objects.filter(user=self.user).delete()

        # Freeze the clock at noon and 1 p.m. Toronto time on the same day. The bug
        # only showed up when the UTC and Toronto dates matched, so fixed times
        # keep this test from passing or failing depending on when it runs
        for utc_hour in (16, 17):
            fake_now = datetime(2026, 6, 15, utc_hour, 0, tzinfo=pytz.UTC)
            with patch.object(views.dj_timezone, 'now', return_value=fake_now):
                self.assertEqual(self.complete_quest_as_user(HTTP_X_TIMEZONE='America/Toronto').status_code, 200)

        current_streak = Streaks.objects.get(user=self.user)
        self.assertEqual(current_streak.streak, 1)
        self.assertEqual(current_streak.longest_streak, 1)


class StreakReminderTestCase(TestCase):
    """
    Tests for the send_streak_reminders command, which warns users
    whose streak will break if they don't complete a quest today
    """

    def setUp(self) -> None:
        self.next_id = 0

    def make_user(self, streak, days_ago, expo_token='ExponentPushToken[test]'):
        self.next_id += 1
        user = User.objects.create_user(
                username=f"reminderuser{self.next_id}",
                email=f"reminder{self.next_id}@test.com",
                password="password"
            )
        user.expo_token = expo_token
        user.save()
        Streaks(
                user=user, streak=streak,
                last_logged=dj_timezone.now() - timedelta(days=days_ago),
                longest_streak=streak
            ).save()
        return user

    def run_command(self, side_effect=None):
        from unittest.mock import patch
        from django.core.management import call_command
        with patch('progress.management.commands.send_streak_reminders.send_push_message',
                   side_effect=side_effect) as send:
            call_command('send_streak_reminders')
        return send

    def test_reminds_user_whose_streak_is_about_to_break(self) -> None:
        user = self.make_user(streak=3, days_ago=1)

        send = self.run_command()

        send.assert_called_once()
        token, message = send.call_args[0][:2]
        self.assertEqual(token, user.expo_token)
        self.assertIn('3', message)

    def test_does_not_remind_user_who_completed_a_quest_today(self) -> None:
        self.make_user(streak=3, days_ago=0)

        send = self.run_command()

        send.assert_not_called()

    def test_does_not_remind_user_whose_streak_already_broke(self) -> None:
        self.make_user(streak=3, days_ago=2)

        send = self.run_command()

        send.assert_not_called()

    def test_skips_users_without_a_push_token(self) -> None:
        self.make_user(streak=3, days_ago=1, expo_token=None)
        self.make_user(streak=3, days_ago=1, expo_token='')

        send = self.run_command()

        send.assert_not_called()

    def test_failed_push_does_not_stop_other_reminders(self) -> None:
        self.make_user(streak=3, days_ago=1)
        self.make_user(streak=5, days_ago=1)

        send = self.run_command(side_effect=[Exception("push failed"), None])

        self.assertEqual(send.call_count, 2)


class StreakTimezoneTests(SimpleTestCase):
    def setUp(self):
        self.factory = APIRequestFactory()
        self.user = SimpleNamespace(is_authenticated=True)

    @override_settings(TIME_ZONE='UTC')
    def test_missing_or_invalid_timezone_uses_server_default(self):
        for headers in ({}, {'HTTP_X_TIMEZONE': 'invalid/zone'}):
            request = self.factory.get('/', **headers)
            self.assertEqual(str(views.get_streak_timezone(request)), 'UTC')

    def test_device_timezone_is_used(self):
        request = self.factory.get('/', HTTP_X_TIMEZONE='Asia/Tokyo')
        self.assertEqual(str(views.get_streak_timezone(request)), 'Asia/Tokyo')

    def update(self, now, last, zone, expected):
        streak = SimpleNamespace(last_logged=last, streak=3, longest_streak=3, save=Mock())
        result = MagicMock()
        result.select_for_update.return_value = result
        result.exists.return_value = True
        result.__getitem__.return_value = streak
        with patch.object(views.Streaks.objects, 'filter', return_value=result):
            with patch.object(views.dj_timezone, 'now', return_value=now):
                views.update_streaks(self.user, pytz.timezone(zone))
        self.assertEqual(streak.streak, expected)
        self.assertEqual(streak.longest_streak, max(3, expected))

    def test_midnight_depends_on_profile_timezone(self):
        now = datetime(2026, 1, 2, 0, 30, tzinfo=pytz.UTC)
        last = datetime(2026, 1, 1, 23, 30, tzinfo=pytz.UTC)
        self.update(now, last, 'UTC', 4)
        self.update(now, last, 'America/Los_Angeles', 3)
        self.update(now, last, 'Asia/Tokyo', 3)

    def test_consecutive_days_across_dst(self):
        self.update(datetime(2026, 3, 9, 4, 30, tzinfo=pytz.UTC),
                    datetime(2026, 3, 8, 5, 30, tzinfo=pytz.UTC),
                    'America/New_York', 4)

    def test_missed_local_day_resets_streak(self):
        self.update(datetime(2026, 1, 4, 12, tzinfo=pytz.UTC),
                    datetime(2026, 1, 1, 12, tzinfo=pytz.UTC),
                    'Asia/Tokyo', 1)

    def test_first_completion_saves_full_timestamp(self):
        now = datetime(2026, 1, 2, 0, 30, tzinfo=pytz.UTC)
        with patch.object(views.Streaks.objects, 'filter') as filtered, patch.object(views, 'Streaks') as model:
            filtered.return_value.select_for_update.return_value = filtered.return_value
            filtered.return_value.exists.return_value = False
            model.objects.filter = filtered
            with patch.object(views.dj_timezone, 'now', return_value=now):
                views.update_streaks(self.user, pytz.timezone('Asia/Tokyo'))
            self.assertEqual(model.call_args.kwargs['last_logged'], now)

    def test_read_uses_local_day_for_expiration(self):
        now = datetime(2026, 1, 3, 0, 30, tzinfo=pytz.UTC)
        last = datetime(2026, 1, 1, 23, 30, tzinfo=pytz.UTC)
        for zone, expected in [('UTC', 0), ('America/Los_Angeles', 3), ('Asia/Tokyo', 3)]:
            streak = SimpleNamespace(last_logged=last, streak=3, longest_streak=3, save=Mock())
            request = self.factory.get('/', HTTP_X_TIMEZONE=zone)
            force_authenticate(request, user=self.user)
            with patch.object(views.Streaks.objects, 'get', return_value=streak), patch.object(views.dj_timezone, 'now', return_value=now):
                response = views.get_streaks(request)
            self.assertEqual(response.data['streak'], expected)


class UpdateStreaksTestCase(TestCase):
    """
    Tests for how update_streaks and get-streak handle each day
    """

    def setUp(self) -> None:
        self.user = User.objects.create_user(
                username="streakuser",
                email="streak@test.com",
                password="password"
            )
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)

    def set_streak(self, streak, longest_streak, days_ago):
        Streaks(
                user=self.user, streak=streak,
                last_logged=dj_timezone.now() - timedelta(days=days_ago),
                longest_streak=longest_streak
            ).save()

    def test_first_completion_starts_streak(self) -> None:
        update_streaks(self.user)

        streak = Streaks.objects.get(user=self.user)
        self.assertEqual(streak.streak, 1)
        self.assertEqual(streak.longest_streak, 1)

    def test_second_completion_same_day_does_not_increment(self) -> None:
        self.set_streak(streak=3, longest_streak=3, days_ago=0)

        update_streaks(self.user)
        update_streaks(self.user)

        self.assertEqual(Streaks.objects.get(user=self.user).streak, 3)

    def test_completion_day_after_increments(self) -> None:
        self.set_streak(streak=3, longest_streak=3, days_ago=1)

        update_streaks(self.user)

        streak = Streaks.objects.get(user=self.user)
        self.assertEqual(streak.streak, 4)
        self.assertEqual(streak.longest_streak, 4)

    def test_longest_streak_kept_when_current_is_shorter(self) -> None:
        self.set_streak(streak=2, longest_streak=10, days_ago=1)

        update_streaks(self.user)

        streak = Streaks.objects.get(user=self.user)
        self.assertEqual(streak.streak, 3)
        self.assertEqual(streak.longest_streak, 10)

    def test_completion_after_missed_day_resets_to_one(self) -> None:
        self.set_streak(streak=5, longest_streak=5, days_ago=3)

        update_streaks(self.user)

        streak = Streaks.objects.get(user=self.user)
        self.assertEqual(streak.streak, 1)
        self.assertEqual(streak.longest_streak, 5)

    def test_get_streak_returns_current_streak(self) -> None:
        self.set_streak(streak=4, longest_streak=6, days_ago=1)

        response = self.client.get('/api/progress/get-streak')

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['streak'], 4)
        self.assertEqual(response.json()['longest_streak'], 6)

    def test_get_streak_is_zero_after_missed_day(self) -> None:
        self.set_streak(streak=4, longest_streak=6, days_ago=2)

        response = self.client.get('/api/progress/get-streak')

        self.assertEqual(response.json()['streak'], 0)
        self.assertEqual(response.json()['longest_streak'], 6)


class AtomicQuestCompletionTestCase(TestCase):
    """
    Tests that each quest completion endpoint commits all of its writes together,
    and rolls all of them back if one fails partway through
    """

    def setUp(self) -> None:
        self.user = User.objects.create_user(
                username="atomicuser",
                email="atomic@test.com",
                password="password"
            )
        UserMeta(user=self.user, firstname="firstname", lastname="lastname", age=20, sex="M").save()
        Streaks(
                user=self.user, streak=1,
                last_logged=dj_timezone.now() - timedelta(days=1),
                longest_streak=1
            ).save()
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)

        self.data = {
            "jid": 0,
            "answer": "answer",
            "feeling_rating": 5,
            "quest_rating": 5,
            "survey_answer": "surveyAnswer"
        }

        # Each endpoint with a quest it completes, the feedback model it writes to,
        # and whether it records a HistoricalQuest (which AI-generated quests can't have)
        self.endpoints = [
            ("completeQuest",
             Quest.objects.create(name="Quest", description="Quest", difficulty=3),
             QuestFeedback, True),
            ("completeSubmittedQuest",
             SubmittedQuest.objects.create(name="Submitted", description="Submitted", difficulty=3,
                                           email=self.user.email, user_name=self.user.username,
                                           created_by=self.user),
             SubmittedQuestFeedback, True),
            ("completeAIGeneratedUserQuest",
             AIGeneratedUserQuest.objects.create(name="AI", description="AI", difficulty=3,
                                                 user_name=self.user.username),
             AIGeneratedUserQuestFeedback, False),
        ]

    def user_state(self):
        """ The streak and user stats that a quest completion changes """
        streak = Streaks.objects.get(user=self.user)
        meta = UserMeta.objects.get(user=self.user)
        return {
            "streak": streak.streak,
            "level": meta.level,
            "xp_carryover": meta.xp_carryover,
            "monthly_xp": meta.monthly_xp,
            "num_quests_completed": meta.num_quests_completed,
            "coins": meta.coins,
        }

    def test_completion_commits_all_writes(self) -> None:
        for endpoint, quest, feedback_model, has_history in self.endpoints:
            with self.subTest(endpoint=endpoint):
                before = self.user_state()

                response = self.client.post(f'/api/progress/{endpoint}/{quest.id}/', self.data, format='json')

                self.assertEqual(response.status_code, 200, response.data)
                after = self.user_state()
                self.assertEqual(after["num_quests_completed"], before["num_quests_completed"] + 1)
                self.assertEqual(after["monthly_xp"], before["monthly_xp"] + 3)
                self.assertTrue(feedback_model.objects.filter(user=self.user, quest=quest).exists())
                if has_history:
                    self.assertTrue(HistoricalQuest.objects.filter(user=self.user, quest_id=quest.id,
                                                                   completed=True).exists())

        # The first completion advanced yesterday's streak
        self.assertEqual(Streaks.objects.get(user=self.user).streak, 2)

    def test_xp_failure_rolls_back_completion(self) -> None:
        for endpoint, quest, feedback_model, _ in self.endpoints:
            with self.subTest(endpoint=endpoint):
                before = self.user_state()

                with mock.patch('progress.views.update_xp', side_effect=DatabaseError("XP update failed")):
                    with self.assertRaises(DatabaseError):
                        self.client.post(f'/api/progress/{endpoint}/{quest.id}/', self.data, format='json')

                # The feedback and streak written before the XP update are rolled back with it
                self.assertEqual(self.user_state(), before)
                self.assertFalse(feedback_model.objects.filter(user=self.user, quest=quest).exists())
                self.assertFalse(HistoricalQuest.objects.filter(user=self.user, quest_id=quest.id).exists())
