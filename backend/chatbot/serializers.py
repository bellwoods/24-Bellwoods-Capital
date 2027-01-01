from rest_framework import serializers
from django.conf import settings
from .models import Message

class MessageSerializer(serializers.ModelSerializer):
    class Meta:
        model = Message
        fields = ['role', 'content']


class ChatContentField(serializers.CharField):
    def to_internal_value(self, data):
        if not isinstance(data, str):
            raise serializers.ValidationError('Message content must be text.')
        return super().to_internal_value(data)


class ChatRequestSerializer(serializers.Serializer):
    role = serializers.ChoiceField(choices=['user'])
    content = ChatContentField(trim_whitespace=True)

    def validate_content(self, value):
        if len(value) > settings.AI_CHAT_MESSAGE_CHARACTERS:
            raise serializers.ValidationError('Messages must be at most {} characters.'.format(
                settings.AI_CHAT_MESSAGE_CHARACTERS))
        if any(ord(char) < 32 and char not in '\n\r\t' for char in value):
            raise serializers.ValidationError('Messages cannot contain control characters.')
        return value
