"""Add demo users with XP so the leaderboard isn't empty on a new deployment.

Unlike seed_dev_data, this runs with DEBUG off, so it works on Heroku. The users
get no usable password, so nobody can log in as them. Running it again tops up
their XP to the values below without creating duplicates; --remove deletes them.
"""

from django.core.management.base import BaseCommand
from django.db import transaction

from users.models import User, UserMeta

# Marks the accounts this command owns, so --remove never touches real users
EMAIL_DOMAIN = "demo.thrive.invalid"

# username, first name, last name, age, sex, monthly XP, last month's XP
DEMO_USERS = [
    ("maya.patel", "Maya", "Patel", 22, "F", 940, 1210),
    ("jordan.lee", "Jordan", "Lee", 27, "M", 870, 760),
    ("sofia.rossi", "Sofia", "Rossi", 31, "F", 815, 990),
    ("ethan.nguyen", "Ethan", "Nguyen", 19, "M", 760, 540),
    ("amara.okafor", "Amara", "Okafor", 25, "F", 700, 880),
    ("liam.oconnor", "Liam", "O'Connor", 34, "M", 640, 610),
    ("hana.kim", "Hana", "Kim", 23, "F", 580, 720),
    ("diego.alvarez", "Diego", "Alvarez", 29, "M", 510, 450),
    ("priya.shah", "Priya", "Shah", 21, "F", 430, 390),
    ("noah.wilson", "Noah", "Wilson", 38, "M", 360, 500),
    ("zoe.martin", "Zoe", "Martin", 26, "F", 280, 310),
    ("omar.haddad", "Omar", "Haddad", 30, "M", 190, 240),
]

XP_PER_LEVEL = 100


class Command(BaseCommand):
    help = (
        "Create demo users with XP to fill the leaderboard. They can't log in. "
        "Use --remove to delete them."
    )

    def add_arguments(self, parser):
        parser.add_argument("--remove", action="store_true", help="Delete the demo users instead")

    @transaction.atomic
    def handle(self, *args, **options):
        if options["remove"]:
            deleted, _ = User.objects.filter(
                username__in=[u[0] for u in DEMO_USERS], email__endswith=f"@{EMAIL_DOMAIN}"
            ).delete()
            self.stdout.write(self.style.SUCCESS(f"Removed demo users ({deleted} rows including related data)"))
            return

        created = 0
        for username, first, last, age, sex, monthly_xp, last_month_xp in DEMO_USERS:
            user = User.objects.filter(username=username).first()
            if user is None:
                user = User(username=username, email=f"{username}@{EMAIL_DOMAIN}", first_name=first, last_name=last)
                user.set_unusable_password()
                user.save()
                created += 1
            elif not user.email.endswith(f"@{EMAIL_DOMAIN}"):
                self.stdout.write(self.style.WARNING(f"Skipped {username}: a real user already has that name"))
                continue

            total_xp = monthly_xp + last_month_xp
            UserMeta.objects.update_or_create(
                user=user,
                defaults={
                    "firstname": first,
                    "lastname": last,
                    "age": age,
                    "sex": sex,
                    "monthly_xp": monthly_xp,
                    "last_month_xp": last_month_xp,
                    "level": 1 + total_xp // XP_PER_LEVEL,
                    "num_quests_completed": total_xp // 50,
                },
            )

        self.stdout.write(self.style.SUCCESS(
            f"Leaderboard demo users ready: {created} created, {len(DEMO_USERS) - created} already existed"
        ))
