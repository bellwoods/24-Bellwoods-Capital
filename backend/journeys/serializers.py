from rest_framework import serializers
from .models import *
from django.contrib.auth import get_user_model

User = get_user_model()

# Allows tags to be accepted through a REST API
from taggit.serializers import (TagListSerializerField,
                                TaggitSerializer)

class AbstractQuestSerializer(serializers.ModelSerializer):
    class Meta:
        model = AbstractQuest
        fields = ['id', 'name', 'description', 'media', 'survey_question',
                  'estimated_time', 'difficulty', 'numeric_description',
                  'numeric_unit', 'instructions', 'explanation']

class QuestSerializer(AbstractQuestSerializer):
    tags = TagListSerializerField(required=False)

    class Meta:
        model = Quest
        fields = AbstractQuestSerializer.Meta.fields + ['video', 'tags']


class QuestCreateSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=100)
    description = serializers.CharField()


class LockedQuestSerializer(AbstractQuestSerializer):
    tags = TagListSerializerField()
    is_unlocked = serializers.SerializerMethodField()

    class Meta:
        model = LockedQuest
        fields = AbstractQuestSerializer.Meta.fields + ['video', 'tags', 'unlock_price', 'is_unlocked']

    def get_is_unlocked(self, obj) -> bool:
        user = self.context['request'].user
        return obj.owners.filter(pk=user.pk).exists()

class HistoricalQuestSerializer(serializers.ModelSerializer):

    class Meta:
        model = HistoricalQuest
        fields = ['quest_id', 'content_  ']
        depth = 1

class SubmittedPlaylistQuestSerializer(AbstractQuestSerializer):
    class Meta(AbstractQuestSerializer.Meta):
        model = SubmittedQuest
        fields = AbstractQuestSerializer.Meta.fields

class ProfilePageQuestSerializer(SubmittedPlaylistQuestSerializer):
    """A quest in fetch_user_by_username's profile: the playlist fields (no email or username) plus who can see it.
    is_user_quest marks it as one a person made, so the app shows its photo."""
    is_user_quest = serializers.SerializerMethodField()

    class Meta(SubmittedPlaylistQuestSerializer.Meta):
        fields = SubmittedPlaylistQuestSerializer.Meta.fields + ['access', 'is_user_quest']

    def get_is_user_quest(self, obj):
        return True

class JourneySerializer(TaggitSerializer, serializers.ModelSerializer):

    tags = TagListSerializerField(required=False)

    class Meta:
        model = Journey
        fields = ['id', 'name', 'description', 'quests', 'media', 'video', 'tags']


class HistoricalJourneySerializer(serializers.ModelSerializer):

    class Meta:
        model = HistoricalJourney
        fields = ['content_type', 'journey_id']
        depth = 1

class SubmittedQuestSerializer(AbstractQuestSerializer):
    type = serializers.CharField(required=False)

    def validate_name(self, value):
        value = value.strip()
        request = self.context.get('request')
        # When editing, check the owner's library; when creating, the signed-in user's
        owner = self.instance.created_by if self.instance else (
            request.user if request and request.user.is_authenticated else None
        )
        existing = SubmittedQuest.objects.none()
        if owner:
            # Shared copies aren't in the Created Library, so they don't count as duplicates
            existing = SubmittedQuest.objects.filter(created_by=owner, is_shared=False, name__iexact=value)
        if self.instance:
            existing = existing.exclude(pk=self.instance.pk)
        if existing.exists():
            raise serializers.ValidationError("A quest with this name already exists in your Created Library.")
        return value

    class Meta:
        model = SubmittedQuest
        fields = AbstractQuestSerializer.Meta.fields + ['approved', 'user_name', 'email', 'is_shared', 'access', 'type']
        # The owner is set from the login when the quest is created, so it can't be
        # changed through the API (the library looks quests up by user_name)
        read_only_fields = ['user_name', 'email']


class ProfileQuestSerializer(SubmittedQuestSerializer):
    """ A SubmittedQuest as shown to other users on its creator's profile, without the creator's email. """

    class Meta(SubmittedQuestSerializer.Meta):
        fields = [field for field in SubmittedQuestSerializer.Meta.fields if field != 'email']


class AIGeneratedUserQuestSerializer(AbstractQuestSerializer):
    is_ai_generated = serializers.SerializerMethodField()

    class Meta:
        model = AIGeneratedUserQuest
        fields = AbstractQuestSerializer.Meta.fields + ['user_name', 'is_ai_generated', 'active', 'generated_date']

    def get_is_ai_generated(self, obj):
        return True

class SubmittedJourneySerializer(serializers.ModelSerializer):
    quests = QuestSerializer(many=True, read_only=True)

    def validate_name(self, value):
        value = value.strip()
        request = self.context.get('request')
        owner = self.instance.created_by if self.instance else (
            request.user if request and request.user.is_authenticated else None
        )
        existing = SubmittedJourney.objects.none()
        if owner:
            existing = SubmittedJourney.objects.filter(created_by=owner, name__iexact=value)
        if self.instance:
            existing = existing.exclude(pk=self.instance.pk)
        if existing.exists():
            raise serializers.ValidationError("A journey with this name already exists in your Created Library.")
        return value

    class Meta:
        model = SubmittedJourney
        fields = ['id', 'name', 'description', 'quests', 'media', 'approved', "user_name", "email"]
        # The owner is set from the login when the journey is created
        read_only_fields = ['id', 'user_name', 'email']

    def create(self, validated_data):
        # Assign ID here before saving
        if 'id' not in validated_data:
            # Try looking for a unique ID. This method is awful but we don't want to mess with
            # migrations at this stage after getting them cleaned up.
            for _ in range(0,999):
                try:
                    with transaction.atomic():
                        global_id = GlobalJourneyID.objects.create(used_in=self.__class__.__name__)
                        validated_data['id']= global_id.id
                        break
                except IntegrityError:
                    # Very unlikely unless there's a race condition or manual insert
                    continue
        instance = super().create(validated_data)
        return instance
