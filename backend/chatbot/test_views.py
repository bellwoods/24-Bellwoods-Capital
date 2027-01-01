"""API tests for the chatbot app.

OpenAI is never called: each test that needs a reply patches the shared client's
`responses`. Only the "user" role is sent here, because #73 changes how other
roles are stored.
"""

from types import SimpleNamespace
from unittest import mock

from HappinessAppApi.test_helpers import ApiTestCase, client_for, make_user
from chatbot.models import Conversation, Message
from chatbot.services.clients import client as openai_client

GET_RESPONSE = "/api/chatbot/get-response"
CLEAR_CHAT = "/api/chatbot/clear-chat"
GET_HISTORY = "/api/chatbot/get-history"


def reply_with(text):
    """Patch OpenAI so it replies with text, and return the mock to inspect the call."""
    responses = mock.Mock()
    responses.create.return_value = SimpleNamespace(output_text=text)
    return mock.patch.object(openai_client, "responses", responses)


class GetResponseTests(ApiTestCase):

    def setUp(self):
        super().setUp()
        self.user = make_user()
        self.client = client_for(self.user)

    def stored(self):
        return list(Message.objects.filter(conversation__user=self.user).values_list("role", "content"))

    def test_saves_both_messages_and_returns_the_reply(self):
        with reply_with("Try a walk") as responses:
            response = self.client.post(GET_RESPONSE, {"role": "user", "content": "I'm bored"}, format="json")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data, {"response": "Try a walk"})
        self.assertEqual(self.stored(), [("user", "I'm bored"), ("assistant", "Try a walk")])
        self.assertEqual(responses.create.call_args.kwargs["input"], [{"role": "user", "content": "I'm bored"}])

    def test_sends_recent_conversation_in_order(self):
        with reply_with("First reply"):
            self.client.post(GET_RESPONSE, {"role": "user", "content": "one"}, format="json")
        with reply_with("Second reply") as responses:
            self.client.post(GET_RESPONSE, {"role": "user", "content": "two"}, format="json")

        sent = [m["content"] for m in responses.create.call_args.kwargs["input"]]
        self.assertEqual(sent, ["one", "First reply", "two"])

    def test_conversations_are_per_user(self):
        other = make_user("bob")
        with reply_with("Hi Bob"):
            client_for(other).post(GET_RESPONSE, {"role": "user", "content": "Bob here"}, format="json")
        with reply_with("Hi Alice") as responses:
            self.client.post(GET_RESPONSE, {"role": "user", "content": "Alice here"}, format="json")

        self.assertEqual(responses.create.call_args.kwargs["input"], [{"role": "user", "content": "Alice here"}])

    def test_invalid_message_returns_400_without_calling_openai(self):
        with reply_with("unused") as responses:
            response = self.client.post(GET_RESPONSE, {"role": "user"}, format="json")
        self.assertEqual(response.status_code, 400)
        self.assertIn("content", response.data)
        responses.create.assert_not_called()
        self.assertEqual(self.stored(), [])

    def test_openai_error_returns_500_and_keeps_the_users_message(self):
        responses = mock.Mock()
        responses.create.side_effect = RuntimeError("rate limited")
        with mock.patch.object(openai_client, "responses", responses):
            response = self.client.post(GET_RESPONSE, {"role": "user", "content": "hello"}, format="json")
        self.assertEqual(response.status_code, 500)
        self.assertEqual(response.data, {"error": "The assistant is temporarily unavailable. Your message is saved; please try again later."})
        self.assertEqual(self.stored(), [("user", "hello")])


class HistoryTests(ApiTestCase):

    def setUp(self):
        super().setUp()
        self.user = make_user()
        self.client = client_for(self.user)

    def add_messages(self, user, *contents):
        conversation, _ = Conversation.objects.get_or_create(user=user)
        for content in contents:
            Message.objects.create(conversation=conversation, role="user", content=content)

    def test_history_starts_with_the_welcome_message(self):
        response = self.client.get(GET_HISTORY)
        self.assertEqual(response.status_code, 200)
        history = response.data["history"]
        self.assertEqual(len(history), 1)
        self.assertEqual(history[0]["role"], "assistant")
        self.assertIn("welcome to Thrive", history[0]["content"])

    def test_history_lists_only_this_users_messages_in_order(self):
        self.add_messages(self.user, "first", "second")
        self.add_messages(make_user("bob"), "not mine")
        history = self.client.get(GET_HISTORY).data["history"]
        self.assertEqual([m["content"] for m in history[1:]], ["first", "second"])

    def test_clear_chat_deletes_only_this_users_messages(self):
        bob = make_user("bob")
        self.add_messages(self.user, "first")
        self.add_messages(bob, "bob's")

        response = self.client.post(CLEAR_CHAT)
        self.assertEqual(response.status_code, 204)
        self.assertEqual(len(self.client.get(GET_HISTORY).data["history"]), 1)
        self.assertEqual(Message.objects.filter(conversation__user=bob).count(), 1)

    def test_clear_chat_works_before_any_messages(self):
        self.assertEqual(self.client.post(CLEAR_CHAT).status_code, 204)

    def test_clear_chat_error_returns_400(self):
        with mock.patch.object(Conversation.objects, "get_or_create", side_effect=RuntimeError("db down")):
            response = self.client.post(CLEAR_CHAT)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.data, {"error": "We couldn't clear your chat history. Please try again later."})

    def test_endpoints_require_login(self):
        anonymous = client_for()
        self.assertEqual(anonymous.get(GET_HISTORY).status_code, 401)
        self.assertEqual(anonymous.post(CLEAR_CHAT).status_code, 401)
        self.assertEqual(anonymous.post(GET_RESPONSE, {"role": "user", "content": "hi"}, format="json").status_code,
                         401)
