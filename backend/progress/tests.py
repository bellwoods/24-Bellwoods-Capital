from unittest import mock

from django.db import DatabaseError
from django.test import TestCase, RequestFactory
from .models import *
from .views import *
from django.urls import reverse
from rest_framework.authtoken.models import Token
from rest_framework.test import APIClient
import unittest

from users.models import User, UserMeta
from users.tests import UserTestCase

import datetime as dt  # 24's reminder tests; team 7's tests use the datetime class imported below
from datetime import date, timedelta
from unittest.mock import patch

from django.db import IntegrityError, transaction

import pytz

from django.core.management import call_command
from io import StringIO

from notifications.models import PushToken
from .reminders import (DEFAULT_TIMEZONE, get_user_timezone, get_users_eligible_for_streak_reminder,
                        is_eligible_for_streak_reminder, send_streak_reminders)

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
        
    

class StreakReminderEligibilityTestCase(TestCase):
    """
    Test Cases for deciding which users get a streak reminder
    """
    # 11:00 in Toronto (EDT, UTC-4)
    NOW = dt.datetime(2026, 10, 14, 15, 0, tzinfo=pytz.utc)
    YESTERDAY = dt.datetime(2026, 10, 13, 18, 0, tzinfo=pytz.utc)

    def make_user(self, username, timezone='America/Toronto', last_logged=YESTERDAY, streak=3):
        user = User.objects.create_user(username=username, email=f"{username}@test.com", password="password")
        meta = UserMeta.objects.create(user=user, firstname="first", lastname="last", age=20, sex="M",
                                       streak_timezone=timezone, pref_alert_time=dt.time(9, 0))
        if last_logged is not None:
            Streaks.objects.create(user=user, streak=streak, longest_streak=streak, last_logged=last_logged)
        return meta

    def is_eligible(self, meta, now=NOW):
        meta = UserMeta.objects.select_related('user', 'user__streaks').get(pk=meta.pk)
        return is_eligible_for_streak_reminder(meta, getattr(meta.user, 'streaks', None), now)

    def test_eligible_when_streak_at_risk(self) -> None:
        self.assertTrue(self.is_eligible(self.make_user("atrisk")))

    def test_not_eligible_when_completed_today(self) -> None:
        meta = self.make_user("done", last_logged=dt.datetime(2026, 10, 14, 13, 0, tzinfo=pytz.utc))
        self.assertFalse(self.is_eligible(meta))

    def test_not_eligible_when_streak_already_broken(self) -> None:
        meta = self.make_user("broken", last_logged=dt.datetime(2026, 10, 12, 18, 0, tzinfo=pytz.utc))
        self.assertFalse(self.is_eligible(meta))

    def test_not_eligible_without_streak(self) -> None:
        self.assertFalse(self.is_eligible(self.make_user("nostreak", last_logged=None)))
        self.assertFalse(self.is_eligible(self.make_user("zerostreak", streak=0)))

    def test_not_eligible_when_reminders_disabled(self) -> None:
        meta = self.make_user("optedout")
        meta.streak_reminders_enabled = False
        meta.save()
        self.assertFalse(self.is_eligible(meta))

    def test_not_eligible_when_inactive(self) -> None:
        meta = self.make_user("inactive")
        meta.user.is_active = False
        meta.user.save()
        self.assertFalse(self.is_eligible(meta))

    def test_not_eligible_before_alert_time(self) -> None:
        meta = self.make_user("early")
        # 08:00 in Toronto, an hour before the alert time
        self.assertFalse(self.is_eligible(meta, now=dt.datetime(2026, 10, 14, 12, 0, tzinfo=pytz.utc)))
        meta.pref_alert_time = dt.time(7, 30)
        meta.save()
        self.assertTrue(self.is_eligible(meta, now=dt.datetime(2026, 10, 14, 12, 0, tzinfo=pytz.utc)))

    def test_uses_users_timezone(self) -> None:
        # Completed at 23:00 on Oct 13 in Tokyo, which is 10:00 on Oct 13 in Toronto
        last_logged = dt.datetime(2026, 10, 13, 14, 0, tzinfo=pytz.utc)
        tokyo = self.make_user("tokyo", timezone='Asia/Tokyo', last_logged=last_logged)
        toronto = self.make_user("toronto", timezone='America/Toronto', last_logged=last_logged)
        # 10:00 on Oct 14 in Tokyo (streak at risk), 21:00 on Oct 13 in Toronto (already completed today)
        now = dt.datetime(2026, 10, 14, 1, 0, tzinfo=pytz.utc)
        self.assertTrue(self.is_eligible(tokyo, now=now))
        self.assertFalse(self.is_eligible(toronto, now=now))

    def test_invalid_timezone_falls_back_to_default(self) -> None:
        meta = self.make_user("badtz", timezone='Not/AZone')
        self.assertEqual(get_user_timezone(meta).zone, DEFAULT_TIMEZONE)
        self.assertEqual(get_user_timezone(None).zone, DEFAULT_TIMEZONE)
        self.assertTrue(self.is_eligible(meta))

    def test_get_users_eligible_for_streak_reminder(self) -> None:
        eligible = self.make_user("eligible1")
        # 16:00 in London (BST) at NOW, completed at 13:00 London time the day before
        eligible_london = self.make_user("eligible2", timezone='Europe/London',
                                         last_logged=dt.datetime(2026, 10, 13, 12, 0, tzinfo=pytz.utc))
        self.make_user("done", last_logged=dt.datetime(2026, 10, 14, 13, 0, tzinfo=pytz.utc))
        self.make_user("broken", last_logged=dt.datetime(2026, 10, 1, 18, 0, tzinfo=pytz.utc))
        self.make_user("nostreak", last_logged=None)
        UserMeta.objects.filter(pk=self.make_user("optedout").pk).update(streak_reminders_enabled=False)

        users = get_users_eligible_for_streak_reminder(now=self.NOW)
        self.assertCountEqual([u.username for u in users], [eligible.user.username, eligible_london.user.username])

    def test_update_streaks_uses_users_timezone(self) -> None:
        # Completed at 23:00 on Oct 13 in Tokyo; the next completion is at 10:00 on Oct 14 in Tokyo,
        # which is still Oct 13 in Toronto, so the streak only continues if Tokyo time is used
        tokyo = self.make_user("tokyo", timezone='Asia/Tokyo',
                               last_logged=dt.datetime(2026, 10, 13, 14, 0, tzinfo=pytz.utc))
        with patch('progress.views.dj_timezone.now',
                   return_value=dt.datetime(2026, 10, 14, 1, 0, tzinfo=pytz.utc)):
            update_streaks(tokyo.user)
        self.assertEqual(Streaks.objects.get(user=tokyo.user).streak, 4)

    def test_prefilter_keeps_earliest_local_yesterday_completions(self) -> None:
        # The earliest possible local-yesterday completion is ~48h before now, at 23:59
        # local time, whatever the UTC offset. Check the extreme offsets
        for tz_name in ('Pacific/Kiritimati', 'Etc/GMT+12', 'America/Toronto', 'Asia/Kathmandu'):
            tz = pytz.timezone(tz_name)
            now = tz.localize(dt.datetime(2026, 10, 14, 23, 59)).astimezone(pytz.utc)
            last_logged = tz.localize(dt.datetime(2026, 10, 13, 0, 0)).astimezone(pytz.utc)
            meta = self.make_user(tz_name.replace('/', '_'), timezone=tz_name, last_logged=last_logged)
            users = get_users_eligible_for_streak_reminder(now=now)
            self.assertIn(meta.user, users, tz_name)

    def test_first_completion_is_not_treated_as_yesterday(self) -> None:
        # First ever quest at 10:00 in Toronto, then check for a reminder an hour later
        meta = self.make_user("firsttime", last_logged=None)
        with patch('progress.views.dj_timezone.now',
                   return_value=dt.datetime(2026, 10, 14, 14, 0, tzinfo=pytz.utc)):
            update_streaks(meta.user)
        self.assertFalse(self.is_eligible(meta))


def expo_result(token, accepted=True):
    return {"token": token, "accepted": accepted, "attempts": 1, "ticket_id": None,
            "error": None if accepted else "ConnectionError"}


# Mocks the single-device Expo call, so send_push_to_user's token handling still runs
@patch('notifications.expo.send_push_message', side_effect=lambda token, **kwargs: expo_result(token))
class StreakReminderSendingTestCase(TestCase):
    """
    Test Cases for sending streak reminders without duplicates
    """
    # 11:00 in Toronto (EDT, UTC-4)
    NOW = dt.datetime(2026, 10, 14, 15, 0, tzinfo=pytz.utc)
    YESTERDAY = dt.datetime(2026, 10, 13, 18, 0, tzinfo=pytz.utc)

    def make_user(self, username, tokens=(), last_logged=YESTERDAY):
        user = User.objects.create_user(username=username, email=f"{username}@test.com", password="password")
        UserMeta.objects.create(user=user, firstname="first", lastname="last", age=20, sex="M",
                                pref_alert_time=dt.time(9, 0))
        Streaks.objects.create(user=user, streak=3, longest_streak=3, last_logged=last_logged)
        for token in tokens:
            PushToken.objects.create(user=user, token=token)
        return user

    def sent_tokens(self, send):
        return [c.args[0] for c in send.call_args_list]

    def test_sends_to_each_active_token(self, send) -> None:
        user = self.make_user("twodevices", tokens=["ExponentPushToken[a]", "ExponentPushToken[b]"])
        PushToken.objects.create(user=user, token="ExponentPushToken[old]", active=False)
        self.make_user("done", tokens=["ExponentPushToken[done]"],
                       last_logged=dt.datetime(2026, 10, 14, 13, 0, tzinfo=pytz.utc))

        results = send_streak_reminders(now=self.NOW)

        self.assertEqual(results['sent'], [user])
        self.assertCountEqual(self.sent_tokens(send), ["ExponentPushToken[a]", "ExponentPushToken[b]"])
        self.assertEqual(send.call_args.kwargs['title'], "Don't lose your streak!")
        self.assertIn("3-day streak", send.call_args.kwargs['body'])
        self.assertEqual(send.call_args.kwargs['data'], {"type": "streak_reminder"})
        self.assertTrue(StreakReminder.objects.filter(user=user, date=dt.date(2026, 10, 14)).exists())

    def test_sends_only_once_per_day(self, send) -> None:
        user = self.make_user("once", tokens=["ExponentPushToken[a]"])
        send_streak_reminders(now=self.NOW)
        results = send_streak_reminders(now=self.NOW + timedelta(minutes=15))

        self.assertEqual(send.call_count, 1)
        self.assertEqual(results['already_reminded'], [user])

    def test_sends_again_the_next_day(self, send) -> None:
        user = self.make_user("daily", tokens=["ExponentPushToken[a]"])
        send_streak_reminders(now=self.NOW)
        # They kept their streak that day, and it's at risk again the next day
        Streaks.objects.filter(user=user).update(last_logged=self.NOW)
        send_streak_reminders(now=self.NOW + timedelta(days=1))

        self.assertEqual(send.call_count, 2)
        self.assertEqual(StreakReminder.objects.filter(user=user).count(), 2)

    def test_skips_users_without_active_tokens_until_they_register(self, send) -> None:
        user = self.make_user("notokens")
        results = send_streak_reminders(now=self.NOW)
        self.assertEqual(results['no_tokens'], [user])
        self.assertFalse(StreakReminder.objects.exists())

        PushToken.objects.create(user=user, token="ExponentPushToken[new]")
        results = send_streak_reminders(now=self.NOW + timedelta(minutes=15))
        self.assertEqual(results['sent'], [user])

    def test_retries_when_every_send_fails(self, send) -> None:
        user = self.make_user("flaky", tokens=["ExponentPushToken[a]"])
        send.side_effect = lambda token, **kwargs: expo_result(token, accepted=False)
        results = send_streak_reminders(now=self.NOW)
        self.assertEqual(results['failed'], [user])
        self.assertFalse(StreakReminder.objects.exists())

        send.side_effect = lambda token, **kwargs: expo_result(token)
        results = send_streak_reminders(now=self.NOW + timedelta(minutes=15))
        self.assertEqual(results['sent'], [user])

    def test_counts_as_sent_when_one_device_succeeds(self, send) -> None:
        user = self.make_user("partial", tokens=["ExponentPushToken[a]", "ExponentPushToken[b]"])
        send.side_effect = [expo_result("ExponentPushToken[a]", accepted=False), expo_result("ExponentPushToken[b]")]
        results = send_streak_reminders(now=self.NOW)
        self.assertEqual(results['sent'], [user])
        self.assertTrue(StreakReminder.objects.filter(user=user).exists())

    def test_one_reminder_per_user_per_day_enforced_by_database(self, send) -> None:
        user = self.make_user("unique")
        StreakReminder.objects.create(user=user, date=dt.date(2026, 10, 14))
        with self.assertRaises(IntegrityError), transaction.atomic():
            StreakReminder.objects.create(user=user, date=dt.date(2026, 10, 14))

    def test_dry_run_sends_and_saves_nothing(self, send) -> None:
        user = self.make_user("dryrun", tokens=["ExponentPushToken[a]"])
        results = send_streak_reminders(now=self.NOW, dry_run=True)
        self.assertEqual(results['sent'], [user])
        send.assert_not_called()
        self.assertFalse(StreakReminder.objects.exists())

    def test_management_command(self, send) -> None:
        self.make_user("command", tokens=["ExponentPushToken[a]"])
        out = StringIO()
        with patch('progress.reminders.dj_timezone.now', return_value=self.NOW):
            call_command('send_streak_reminders', stdout=out)
            call_command('send_streak_reminders', stdout=out)
        self.assertEqual(send.call_count, 1)
        self.assertIn("Sent streak reminders to 1 users", out.getvalue())
        self.assertIn("Skipped 1 users (already reminded today)", out.getvalue())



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
