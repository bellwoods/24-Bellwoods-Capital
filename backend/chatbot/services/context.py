from django.conf import settings

from .usage import bounded_text


def conversation_context(conversation):
    """Send a bounded recent suffix; retain the complete history in the database."""
    rows = conversation.messages.filter(role__in=['user', 'assistant']).order_by('-timestamp', '-pk')
    remaining = settings.AI_CHAT_CONTEXT_BYTES
    messages = []
    for row in rows[:settings.AI_CHAT_CONTEXT_MESSAGES]:
        content = bounded_text(row.content, remaining)
        if not content:
            break
        messages.append({'role': row.role, 'content': content})
        remaining -= len(content.encode('utf-8'))
        if remaining == 0:
            break
    messages.reverse()
    # Don't begin the retained context with an answer to a discarded user turn.
    if len(messages) > 1 and messages[0]['role'] == 'assistant':
        messages.pop(0)
    return messages
