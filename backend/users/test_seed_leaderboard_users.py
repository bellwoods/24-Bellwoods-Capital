from io import StringIO

from django.core.management import call_command
from django.test import TestCase, override_settings

from users.management.commands.seed_leaderboard_users import DEMO_USERS
from users.models import User, UserMeta


def run(*args):
    out = StringIO()
    call_command("seed_leaderboard_users", *args, stdout=out)
    return out.getvalue()


@override_settings(DEBUG=False)
class SeedLeaderboardUsersTests(TestCase):
    def test_creates_demo_users_with_xp_that_cannot_log_in(self):
        run()
        self.assertEqual(User.objects.count(), len(DEMO_USERS))
        maya = User.objects.get(username="maya.patel")
        self.assertFalse(maya.has_usable_password())
        self.assertEqual(maya.usermeta.monthly_xp, 940)
        self.assertEqual(maya.usermeta.last_month_xp, 1210)
        self.assertEqual(maya.usermeta.level, 22)

    def test_running_twice_does_not_duplicate(self):
        run()
        run()
        self.assertEqual(User.objects.count(), len(DEMO_USERS))
        self.assertEqual(UserMeta.objects.count(), len(DEMO_USERS))

    def test_leaves_a_real_user_with_the_same_name_alone(self):
        real = User.objects.create_user(username="maya.patel", email="maya@gmail.com", password="x")
        UserMeta.objects.create(user=real, firstname="Real", lastname="Maya", age=20, sex="F", monthly_xp=5)
        run()
        real.refresh_from_db()
        self.assertTrue(real.check_password("x"))
        self.assertEqual(real.usermeta.monthly_xp, 5)
        self.assertEqual(User.objects.count(), len(DEMO_USERS))

    def test_remove_deletes_only_demo_users(self):
        User.objects.create_user(username="real", email="real@gmail.com", password="x")
        run()
        run("--remove")
        self.assertEqual(list(User.objects.values_list("username", flat=True)), ["real"])
