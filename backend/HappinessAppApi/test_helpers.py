"""Shared helpers for the backend tests."""

from django.core.cache import cache
from rest_framework.test import APIClient, APITestCase

from journeys.models import Journey, JourneyQuests, Quest
from users.models import User, UserMeta

PASSWORD = "Test-pass-123"


class ApiTestCase(APITestCase):
    """APITestCase that starts every test with no recorded push notifications and an
    empty cache, so rate limits from one test don't carry over to the next."""

    def setUp(self):
        from notifications.expo import PushClient
        PushClient.reset_mock()
        cache.clear()


def make_user(username="alice", with_meta=True, **meta_fields):
    """Create an active user (and their UserMeta unless with_meta is False)."""
    user = User.objects.create_user(username=username, email=f"{username}@example.invalid", password=PASSWORD)
    if with_meta:
        fields = {"firstname": username.title(), "lastname": "Tester", "age": 25, "sex": "F"}
        fields.update(meta_fields)
        UserMeta.objects.create(user=user, **fields)
    return user


def make_staff(username="admin"):
    """Create an active staff user, who can manage built-in content."""
    user = make_user(username)
    user.is_staff = True
    user.save()
    return user


def client_for(user=None):
    """An APIClient logged in as user, or an anonymous one if user is None."""
    client = APIClient()
    if user is not None:
        client.force_authenticate(user=user)
    return client


def make_quest(name="Stretch", difficulty=1, **fields):
    return Quest.objects.create(name=name, description=f"{name} description", difficulty=difficulty, **fields)


def make_journey(name="Calm", quests=()):
    """Create a journey whose quests are in the given order, starting at 1."""
    journey = Journey.objects.create(name=name, description=f"{name} description")
    for order, quest in enumerate(quests, start=1):
        JourneyQuests.objects.create(journey=journey, quest=quest, order=order)
    return journey


def give_push_token(user, token=None):
    """Register a device for user, as the app does after sign-in, so pushes to them are sent."""
    from notifications.models import PushToken
    return PushToken.objects.create(user=user, token=token or f"ExponentPushToken[{user.username}]")


def push_messages():
    """The (token, body) of every push notification sent so far in this test."""
    from notifications.expo import PushClient
    calls = PushClient.return_value.publish.call_args_list
    return [(c.args[0].to, c.args[0].body) for c in calls]
