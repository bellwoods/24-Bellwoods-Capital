"""Fill a local database with fake users and sample content for development.

Replaces the production dumps that used to be committed to the repo. Everything
created here is made up, so the database can be shared or reset freely. Running
it again only adds what is missing.
"""

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from inbox.models import Chat, Message
from journeys.models import Journey, JourneyQuests, Quest, QuestType
from users.models import Buddy_Request, User, UserMeta

DEFAULT_PASSWORD = "Dev-pass-123"

# username, first name, last name, age, sex
USERS = [
    ("alice", "Alice", "Anderson", 24, "F"),
    ("bob", "Bob", "Brown", 31, "M"),
    ("carol", "Carol", "Chen", 27, "F"),
    ("dave", "Dave", "Diaz", 45, "M"),
]
ADMIN_USERNAME = "admin"

# name, type, difficulty, estimated minutes, instructions
QUESTS = [
    ("Morning Stretch", QuestType.MOVEMENT, 1, 10, "Spend ten minutes stretching right after you wake up."),
    ("Walk Without Your Phone", QuestType.DIGITAL_DETOX, 2, 20, "Go for a 20 minute walk and leave your phone at home."),
    ("Box Breathing", QuestType.MINDFULNESS, 1, 5, "Breathe in for 4 seconds, hold for 4, out for 4, hold for 4. Repeat."),
    ("Gratitude List", QuestType.EVALUATION, 1, 5, "Write down three things you are grateful for today."),
    ("Try a New Route", QuestType.ADVENTURE, 2, 30, "Get somewhere you go often by a route you have never taken."),
    ("Tea Break", QuestType.RELAXATION, 1, 15, "Make a cup of tea and drink it without doing anything else."),
    # Long enough that the quest page scrolls past the bottom of the screen, for testing the
    # response box and Next button at the bottom of the page.
    ("Body Scan", QuestType.MINDFULNESS, 2, 15, "\n\n".join([
        "Find somewhere quiet where you can sit or lie down comfortably for about fifteen minutes. "
        "Turn off notifications so nothing interrupts you.",
        "Close your eyes and take three slow breaths. Notice the weight of your body against the chair, "
        "bed or floor, and let it feel heavy.",
        "Bring your attention to your feet. Notice any warmth, coolness, tingling or tension without "
        "trying to change it. Stay there for a few breaths.",
        "Slowly move your attention up through your ankles, calves, knees and thighs. If you find "
        "tension, breathe into it and imagine it softening as you breathe out.",
        "Continue through your hips, lower back, stomach and chest. Notice how your chest and stomach "
        "rise and fall with each breath.",
        "Move to your hands, then your arms, shoulders and neck. Many people hold stress in their "
        "shoulders, so give them a little extra time.",
        "Finish with your jaw, cheeks, eyes and forehead. Let your jaw loosen and your forehead smooth out.",
        "Take a moment to notice your whole body at once. When you are ready, open your eyes slowly.",
        "Afterwards, write a few sentences about what you noticed: where you felt tension, what felt "
        "relaxed, and how you feel now compared to before you started.",
    ])),
]

# name, description, quest names in order
JOURNEYS = [
    ("Calm Start", "A gentle week of mindful mornings.", ["Morning Stretch", "Box Breathing", "Gratitude List"]),
    ("Unplug", "Spend less time on screens and more time outside.", ["Walk Without Your Phone", "Try a New Route", "Tea Break"]),
]

# Pairs of usernames that are buddies with each other.
BUDDIES = [("alice", "bob"), ("alice", "carol")]

# from, to
BUDDY_REQUESTS = [("dave", "alice")]

CHAT_NAME = "Alice & Bob"
CHAT_MESSAGES = [
    ("alice", "Hey! Want to do the Calm Start journey together?"),
    ("bob", "Sure, I'll start tomorrow morning."),
    ("alice", "Great, see you on the leaderboard"),
]


class Command(BaseCommand):
    help = "Fill a local database with fake users, buddies, a chat, quests and journeys. Only runs when DEBUG is on."

    def add_arguments(self, parser):
        parser.add_argument(
            "--password",
            default=DEFAULT_PASSWORD,
            help=f"Password for the created users (default: {DEFAULT_PASSWORD})",
        )

    def handle(self, *args, **options):
        # DEBUG is only on for local development, so this keeps fake data out of production
        if not settings.DEBUG:
            raise CommandError("seed_dev_data only runs when DEBUG is on (DEBUG_DJANGO=TRUE).")

        password = options["password"]
        users = {
            username: self.get_or_create_user(username, password, first, last, age, sex)
            for username, first, last, age, sex in USERS
        }
        self.get_or_create_admin(password)

        quests = {}
        for name, quest_type, difficulty, minutes, instructions in QUESTS:
            quests[name], _ = Quest.objects.get_or_create(
                name=name,
                defaults={
                    "description": instructions,
                    "instructions": instructions,
                    "type": quest_type,
                    "difficulty": difficulty,
                    "estimated_time": minutes,
                },
            )

        journeys = {}
        for name, description, quest_names in JOURNEYS:
            journey, _ = Journey.objects.get_or_create(name=name, defaults={"description": description})
            for order, quest_name in enumerate(quest_names, start=1):
                JourneyQuests.objects.get_or_create(journey=journey, quest=quests[quest_name], order=order)
            journeys[name] = journey

        for a, b in BUDDIES:
            users[a].buddy.add(users[b])
            users[b].buddy.add(users[a])
        for sender, receiver in BUDDY_REQUESTS:
            Buddy_Request.objects.get_or_create(from_user=users[sender], to_user=users[receiver])

        users["alice"].active_journeys.add(journeys["Calm Start"])

        chat = Chat.objects.filter(name=CHAT_NAME, members=users["alice"]).first()
        if chat is None:
            chat = Chat.objects.create(name=CHAT_NAME)
            chat.members.add(users["alice"], users["bob"])
            for sender, content in CHAT_MESSAGES:
                Message.objects.create(chat_id=chat, sender=users[sender], content=content)

        self.stdout.write(self.style.SUCCESS("Seeded development data."))
        self.stdout.write(f"Log in as any of: {', '.join(users)}, {ADMIN_USERNAME} (staff)")
        self.stdout.write(f"Password: {password}")

    def get_or_create_user(self, username, password, first, last, age, sex):
        user = User.objects.filter(username=username).first()
        if user is None:
            user = User.objects.create_user(username=username, email=f"{username}@example.com", password=password)
        UserMeta.objects.get_or_create(
            user=user, defaults={"firstname": first, "lastname": last, "age": age, "sex": sex}
        )
        return user

    def get_or_create_admin(self, password):
        admin = self.get_or_create_user(ADMIN_USERNAME, password, "Admin", "User", 30, "F")
        if not admin.is_staff:
            admin.is_staff = True
            admin.is_superuser = True
            admin.save()
        return admin
