from django.db import models
from django.conf import settings
from django.utils import timezone
from users.models import User

# Create your models here.

class Conversation(models.Model):
    user = models.OneToOneField(User, on_delete=models.CASCADE)


class AIUsage(models.Model):
    """One admitted paid request; reservations survive upstream failures."""

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    scope = models.CharField(max_length=16, choices=[('chatbot', 'Chatbot'), ('quests', 'Quests')])
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        indexes = [models.Index(fields=['user', 'scope', 'created_at'], name='ai_usage_user_scope_time')]

class Message(models.Model):
    conversation = models.ForeignKey(Conversation, on_delete=models.CASCADE, related_name='messages')
    role = models.TextField()
    content = models.TextField()
    timestamp = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['timestamp']
