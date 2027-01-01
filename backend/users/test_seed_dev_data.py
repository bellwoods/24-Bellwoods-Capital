from io import StringIO

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase, override_settings

from inbox.models import Chat, Message
from journeys.models import Journey, Quest
from users.models import Buddy_Request, User


def seed():
    call_command("seed_dev_data", stdout=StringIO())


class SeedDevDataTests(TestCase):
    def test_refuses_to_run_without_debug(self):
        with override_settings(DEBUG=False):
            with self.assertRaises(CommandError):
                seed()
        self.assertFalse(User.objects.exists())

    @override_settings(DEBUG=True)
    def test_creates_users_that_can_log_in(self):
        seed()
        alice = User.objects.get(username="alice")
        self.assertTrue(alice.is_active)
        self.assertTrue(alice.check_password("Dev-pass-123"))
        self.assertEqual(alice.usermeta.firstname, "Alice")
        self.assertTrue(alice.email.endswith("@example.com"))
        self.assertTrue(User.objects.get(username="admin").is_staff)

    @override_settings(DEBUG=True)
    def test_creates_sample_content_and_relationships(self):
        seed()
        alice = User.objects.get(username="alice")
        self.assertEqual(Journey.objects.get(name="Calm Start").quests.count(), 3)
        self.assertSetEqual(set(alice.buddy.values_list("username", flat=True)), {"bob", "carol"})
        self.assertTrue(Buddy_Request.objects.filter(from_user__username="dave", to_user=alice).exists())
        chat = Chat.objects.get(name="Alice & Bob")
        self.assertEqual(Message.objects.filter(chat_id=chat).count(), 3)

    @override_settings(DEBUG=True)
    def test_running_twice_does_not_duplicate_anything(self):
        seed()
        counts = (User.objects.count(), Quest.objects.count(), Journey.objects.count(), Message.objects.count())
        seed()
        self.assertEqual(
            (User.objects.count(), Quest.objects.count(), Journey.objects.count(), Message.objects.count()),
            counts,
        )
