from datetime import timedelta

from django.core.management.base import BaseCommand
from django.utils import timezone
from pytz import timezone as pytz_timezone

from notifications.expo import send_push_message
from progress.models import Streaks


class Command(BaseCommand):
    help = "Sends a push notification to users whose streak will break if they don't complete a quest today"

    def handle(self, *args, **options):
        # Same hardcoded timezone that update_streaks and get_streaks use
        user_timezone = pytz_timezone('America/Toronto')
        today = timezone.now().astimezone(user_timezone).date()
        yesterday = today - timedelta(days=1)

        streaks = Streaks.objects.filter(streak__gt=0, last_logged__isnull=False).select_related('user')

        sent_count = 0
        failed_count = 0
        for streak in streaks:
            # Only users whose last quest was yesterday: their streak breaks at midnight
            if streak.last_logged.astimezone(user_timezone).date() != yesterday:
                continue

            token = streak.user.expo_token
            if not token:
                continue

            days = streak.streak
            message = (f"Your {days}-day streak ends tonight! "
                       "Complete a quest to keep it going.")
            try:
                send_push_message(token, message)
                sent_count += 1
            except Exception as e:
                # Keep going so one bad token doesn't stop everyone else's reminder
                failed_count += 1
                self.stderr.write(f"Failed to send streak reminder to {streak.user.username}: {e}")

        self.stdout.write(self.style.SUCCESS(f'Sent {sent_count} streak reminders'))
        if failed_count > 0:
            self.stdout.write(self.style.WARNING(f'Failed to send {failed_count} streak reminders'))
