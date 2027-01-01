"""A set of serializers for chat models"""

from rest_framework import serializers

from users.serializers import UserMetaSerializer
from users.models import User
from inbox.models import Chat, Message, ChatAccessHistory
from journeys.models import Journey, JourneyQuests, SubmittedJourney, SubmittedJourneyQuests
from journeys.serializers import QuestSerializer, SubmittedQuestSerializer, AIGeneratedUserQuestSerializer


class MessageIntervalQuerySerializer(serializers.Serializer):
    chat_id = serializers.UUIDField()
    start = serializers.DateTimeField()
    end = serializers.DateTimeField()

    def validate(self, attrs):
        if attrs["start"] > attrs["end"]:
            raise serializers.ValidationError(
                {"from": "Start time must be earlier than or equal to end time."}
            )
        return attrs


class ChatMemberSerializer(serializers.ModelSerializer):
    """A serializer of user instances for chat information."""
    usermeta = UserMetaSerializer(read_only=True)

    class Meta:
        model = User
        fields = ['username', 'usermeta']


class SharedJourneySerializer(serializers.ModelSerializer):
    """A built-in journey shared in a chat, with its quests in order as the journey details screen expects."""
    journey_quest_model = JourneyQuests
    quests = serializers.SerializerMethodField()

    class Meta:
        model = Journey
        fields = ['id', 'name', 'description', 'media', 'video', 'quests']

    def get_quests(self, journey):
        links = self.journey_quest_model.objects.filter(journey=journey).order_by("order").select_related("quest")
        return QuestSerializer([link.quest for link in links], many=True).data


class SharedSubmittedJourneySerializer(SharedJourneySerializer):
    """A user-made journey shared in a chat. Leaves out the creator's email."""
    journey_quest_model = SubmittedJourneyQuests

    class Meta:
        model = SubmittedJourney
        fields = ['id', 'name', 'description', 'media', 'quests']


class MessageSerializer(serializers.ModelSerializer):
    """A serializer of message instances."""
    sender = ChatMemberSerializer(read_only=True)
    # Serialize message_type as its human-readable version, not its shortened database version
    message_type = serializers.CharField(source="get_message_type_display")
    quest = QuestSerializer(read_only=True)
    submitted_quest = SubmittedQuestSerializer(read_only=True)
    ai_generated_user_quest = AIGeneratedUserQuestSerializer(read_only=True)
    journey = SharedJourneySerializer(read_only=True)
    submitted_journey = SharedSubmittedJourneySerializer(read_only=True)

    class Meta:
        model = Message
        fields = ['m_id', 'sender', 'chat_id', 'time_sent', 'content', 'quest', 'message_type', 'submitted_quest',
                  'ai_generated_user_quest', 'share_purpose', 'reflection', 'journey', 'submitted_journey']


class ChatSerializer(serializers.ModelSerializer):
    """A serializer of chat instances, containing member information."""
    members = ChatMemberSerializer(many=True, read_only=True)
    admins = serializers.SerializerMethodField()
    profile_picture = serializers.SerializerMethodField()

    class Meta:
        model = Chat
        fields = ['chat_id', 'name', 'members', 'admins', 'profile_picture']

    def get_admins(self, obj):
        # avoids extra queries by using the prefetch_related data from the viewset
        return [admin.username for admin in obj.admins.all()]

    def get_profile_picture(self, obj):
        request = self.context.get("request")
        if obj.profile_picture and request:
            return request.build_absolute_uri(obj.profile_picture.url)
        if obj.profile_picture:
            return obj.profile_picture.url
        return None

class ChatAccessHistorySerializer(serializers.ModelSerializer):
    """A serializer of ChatAccessHistory instances."""
    class Meta:
        model = ChatAccessHistory
        fields = ['chat', 'last_access_time']
