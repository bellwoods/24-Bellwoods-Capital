from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from django.test import SimpleTestCase
from rest_framework.test import APIRequestFactory, force_authenticate

from .views import get_response


class MessageRoleTests(SimpleTestCase):
    @patch("chatbot.views.conversation_context", return_value=[{'role': 'user', 'content': 'Hello'}])
    @patch("chatbot.views.reserve_usage")
    @patch("chatbot.views.client")
    @patch("chatbot.views.Message.objects.create")
    @patch("chatbot.views.Conversation.objects.get_or_create")
    def test_client_cannot_choose_instruction_role(self, get_conversation, create_message, client, reserve, context):
        for role in ["user", "developer", "system", "assistant"]:
            with self.subTest(role=role):
                create_message.reset_mock()
                conversation = MagicMock()
                conversation.messages.filter.return_value = []
                get_conversation.return_value = (conversation, False)
                client.responses.create.return_value.output_text = "Hello"
                request = APIRequestFactory().post(
                    "/api/chatbot/get-response",
                    {"role": role, "content": "Hello"},
                    format="json",
                )
                force_authenticate(request, user=SimpleNamespace(is_authenticated=True))

                response = get_response(request)

                if role == 'user':
                    self.assertEqual(response.status_code, 200)
                    self.assertEqual(create_message.call_args_list[0].kwargs['role'], 'user')
                else:
                    self.assertEqual(response.status_code, 400)
                    create_message.assert_not_called()
