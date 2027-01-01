import logging
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated, AllowAny
from rest_framework.response import Response
from django.conf import settings
from .serializers import MessageSerializer, ChatRequestSerializer
from .models import Conversation, Message
from .services.clients import client
from .services.context import conversation_context
from .services.usage import reserve_usage

logger = logging.getLogger(__name__)

@api_view(['POST'])
@permission_classes([IsAuthenticated])
def get_response(request):
    """ Get a chatbot response.
    Future TODOs: establish an mcp, pagination
    """
    serializer = ChatRequestSerializer(data=request.data)
    if not serializer.is_valid():
        error = str(next(iter(serializer.errors.values()))[0])
        return Response({'error': error, **serializer.errors}, status=400)
    
    reserve_usage(request.user, 'chatbot')
    conversation, created = Conversation.objects.get_or_create(user=request.user)
    Message.objects.create(
        conversation = conversation,
        role = "user",
        content = serializer.validated_data['content'],
    )

    messages = conversation_context(conversation)

    try:
        response = client.responses.create(
            prompt={
                "id": "pmpt_6896639ae19c81969ebca657b08d79b5049dd7ea18b65a02",
                "version": "3",
            },
            model="gpt-4.1-mini",
            input=messages,
            max_output_tokens=settings.AI_CHAT_OUTPUT_TOKENS,
        )
    except Exception:
        logger.exception("Chatbot request failed")
        return Response({"error": "The assistant is temporarily unavailable. Your message is saved; please try again later."}, status=500)

    Message.objects.create(
        conversation = conversation,
        role = "assistant",
        content = response.output_text,
    )

    return Response({"response": response.output_text}, status=200)

@api_view(['POST'])
@permission_classes([IsAuthenticated])
def clear_chat(request):
    """ Clear past messages in this user's chatbot convo.
    """
    try:
        conversation, created = Conversation.objects.get_or_create(user=request.user)
        conversation.messages.all().delete()
        return Response(status=204)
    except Exception:
        logger.exception("Chatbot request failed")
        return Response({"error": "We couldn't clear your chat history. Please try again later."}, status=400)

@api_view(['GET'])
@permission_classes([IsAuthenticated])
def get_history(request):
    """ Get all messages between user and chatbot.
    Future TODOs: pagination
    """
    messages = [{
        "role": "assistant",
        "content": (
            "Hello and welcome to Thrive! 😊 I'm here to help you make "
            "the most of your journey toward better well-being. "
            "Feel free to ask me anything about how to navigate the app, "
            "get inspired with new tasks, or build habits that stick. "
            "\n\nReady to get started? Let me know what you're interested in today! 🌟"
        ),
    }]
    conversation, created = Conversation.objects.get_or_create(user=request.user)
    messages.extend(MessageSerializer(conversation.messages.all(), many=True).data)
    return Response({"history": messages}, status=200)
