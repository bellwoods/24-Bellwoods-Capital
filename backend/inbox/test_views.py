"""API tests for the inbox app (group chats and messages).

Tests marked @expectedFailure describe the correct behaviour for a known bug,
named in the comment above them. They pass once the bug is fixed; then remove
the decorator.
"""

import io
from datetime import timedelta
from unittest import expectedFailure, mock

from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone
from PIL import Image
from requests.exceptions import ReadTimeout

from HappinessAppApi.test_helpers import ApiTestCase, client_for, make_journey, make_quest, make_user, push_messages, give_push_token
from inbox.models import Chat, ChatAccessHistory, Message
from journeys.models import AIGeneratedUserQuest, SubmittedJourney, SubmittedJourneyQuests, SubmittedQuest


def png_upload(name="chat.png"):
    buffer = io.BytesIO()
    Image.new("RGB", (2, 2), "teal").save(buffer, format="PNG")
    return SimpleUploadedFile(name, buffer.getvalue(), content_type="image/png")


def failing_push():
    """ Make every push notification time out, as Expo can when it's slow. """
    # Replace PushClient as a whole: patching an attribute of the test runner's shared
    # PushClient mock doesn't restore cleanly and breaks later tests that read its calls
    return mock.patch("notifications.expo.PushClient", **{"return_value.publish.side_effect": ReadTimeout("slow")})


class ChatTestCase(ApiTestCase):
    """Alice (admin), Bob and Carol in one chat. Bob and Carol have push tokens."""

    def setUp(self):
        super().setUp()
        self.alice = make_user("alice")
        self.bob = make_user("bob")
        self.carol = make_user("carol")
        self.outsider = make_user("dave")
        for user in (self.bob, self.carol):
            give_push_token(user)
        self.chat = Chat.objects.create(name="alice, bob, carol")
        self.chat.members.add(self.alice, self.bob, self.carol)
        self.chat.admins.add(self.alice)

    def as_user(self, user):
        return client_for(user)

    def pushed_to(self):
        return sorted(token for token, _ in push_messages())


class LeaveChatTests(ChatTestCase):

    def leave(self, user, chat=None):
        return self.as_user(user).delete(reverse("api-leave-chat", args=[(chat or self.chat).chat_id]))

    def test_member_leaves_and_others_are_notified(self):
        response = self.leave(self.bob)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["name"], "alice, bob, carol")
        self.assertFalse(self.chat.members.filter(pk=self.bob.pk).exists())
        self.assertEqual(push_messages(), [("ExponentPushToken[carol]", "bob has left the chat")])

    def test_admin_can_leave_when_another_admin_exists(self):
        self.chat.admins.add(self.carol)
        self.assertEqual(self.leave(self.alice).status_code, 200)
        self.assertFalse(self.chat.admins.filter(pk=self.alice.pk).exists())

    def test_last_admin_must_promote_someone_first(self):
        self.assertEqual(self.leave(self.alice).status_code, 400)

    def test_non_member_cannot_leave(self):
        self.assertEqual(self.leave(self.outsider).status_code, 403)

    def test_leaving_two_person_chat_deletes_it(self):
        chat = Chat.objects.create(name="pair")
        chat.members.add(self.bob, self.carol)
        client = self.as_user(self.bob)
        client.raise_request_exception = False
        response = client.delete(reverse("api-leave-chat", args=[chat.chat_id]))
        self.assertEqual(response.status_code, 200)
        self.assertFalse(Chat.objects.filter(pk=chat.pk).exists())


class AddMemberTests(ChatTestCase):

    def add(self, user, data, chat_id=None):
        return self.as_user(user).post(reverse("api-add-member", args=[chat_id or self.chat.chat_id]), data)

    def test_admin_adds_member(self):
        response = self.add(self.alice, {"username": "dave"})
        self.assertEqual(response.status_code, 200)
        self.assertTrue(self.chat.members.filter(pk=self.outsider.pk).exists())
        self.assertEqual(self.pushed_to(), ["ExponentPushToken[bob]", "ExponentPushToken[carol]"])
        self.assertIn("dave has been added", response.data["details"])

    def test_bad_requests(self):
        import uuid
        self.assertEqual(self.add(self.alice, {}).status_code, 400)
        self.assertEqual(self.add(self.alice, {"username": "dave"}, chat_id=uuid.uuid4()).status_code, 400)
        self.assertEqual(self.add(self.alice, {"username": "nobody"}).status_code, 400)
        self.assertEqual(self.add(self.outsider, {"username": "dave"}).status_code, 400)
        self.assertEqual(self.add(self.bob, {"username": "dave"}).status_code, 403)
        self.assertFalse(self.chat.members.filter(pk=self.outsider.pk).exists())


class ChatPictureTests(ChatTestCase):

    def upload(self, user, data=None):
        return self.as_user(user).post(reverse("api-upload-chat-profile-picture", args=[self.chat.chat_id]),
                                       data if data is not None else {"profile_picture": png_upload()},
                                       format="multipart")

    def test_admin_uploads_replaces_and_removes_picture(self):
        response = self.upload(self.alice)
        self.assertEqual(response.status_code, 200)
        self.assertIn("assets/chat_pics/chat", response.data["chat"]["profile_picture"])
        self.assertTrue(response.data["chat"]["profile_picture"].startswith("http://testserver/"))

        self.upload(self.alice, {"profile_picture": png_upload("second.png")})
        self.chat.refresh_from_db()
        self.assertIn("second", self.chat.profile_picture.name)

        response = self.as_user(self.alice).delete(
            reverse("api-remove-chat-profile-picture", args=[self.chat.chat_id]))
        self.assertIsNone(response.data["chat"]["profile_picture"])
        self.chat.refresh_from_db()
        self.assertFalse(self.chat.profile_picture)

    def test_remove_when_there_is_no_picture(self):
        response = self.as_user(self.alice).delete(
            reverse("api-remove-chat-profile-picture", args=[self.chat.chat_id]))
        self.assertEqual(response.status_code, 200)

    def test_permissions_and_missing_file(self):
        self.assertEqual(self.upload(self.outsider).status_code, 403)
        self.assertEqual(self.upload(self.bob).status_code, 403)
        self.assertEqual(self.upload(self.alice, {}).status_code, 400)
        remove_url = reverse("api-remove-chat-profile-picture", args=[self.chat.chat_id])
        self.assertEqual(self.as_user(self.outsider).delete(remove_url).status_code, 403)
        self.assertEqual(self.as_user(self.bob).delete(remove_url).status_code, 403)

    def test_serializer_without_request_returns_relative_url(self):
        from inbox.serializers import ChatSerializer
        self.upload(self.alice)
        self.chat.refresh_from_db()
        self.assertTrue(ChatSerializer(self.chat).data["profile_picture"].startswith("/media/"))


class CreateAndDeleteChatTests(ChatTestCase):

    def test_create_chat(self):
        response = self.as_user(self.alice).post(reverse("api-create-chat"), {
            "name": "Walkers", "members": [{"username": "bob"}, {"username": "dave"}]}, format="json")
        chat = Chat.objects.get(name="Walkers")
        self.assertEqual(response.data["chat_id"], str(chat.chat_id))
        self.assertEqual(set(chat.members.values_list("username", flat=True)), {"alice", "bob", "dave"})
        self.assertEqual(list(chat.admins.all()), [self.alice])
        self.assertEqual(push_messages(), [("ExponentPushToken[bob]",
                                            "alice has added you to a new chat: Walkers.")])

    # Known bug: an unknown member raises DoesNotExist (500) after the chat has been
    # created, so a half-made chat is left behind
    @expectedFailure
    def test_create_chat_with_unknown_member(self):
        client = self.as_user(self.alice)
        client.raise_request_exception = False
        response = client.post(reverse("api-create-chat"), {"name": "Oops", "members": [{"username": "nobody"}]},
                               format="json")
        self.assertEqual(response.status_code, 400)
        self.assertFalse(Chat.objects.filter(name="Oops").exists())

    def test_delete_chat(self):
        url = reverse("api-delte-chat", args=[self.chat.chat_id])
        self.assertEqual(self.as_user(self.outsider).delete(url).status_code, 400)
        self.assertEqual(self.as_user(self.bob).delete(url).status_code, 403)
        self.assertEqual(self.as_user(self.alice).delete(url).status_code, 200)
        self.assertFalse(Chat.objects.exists())

    def test_rename_chat(self):
        response = self.as_user(self.alice).patch(reverse("api-rename-chat"),
                                                  {"chat_id": self.chat.chat_id, "new_name": "Friends"})
        self.assertEqual(response.status_code, 200)
        self.chat.refresh_from_db()
        self.assertEqual(self.chat.name, "Friends")
        self.assertEqual(self.pushed_to(), ["ExponentPushToken[bob]", "ExponentPushToken[carol]"])

    def test_rename_chat_permissions_and_errors(self):
        url = reverse("api-rename-chat")
        data = {"chat_id": self.chat.chat_id, "new_name": "Mine"}
        self.assertEqual(self.as_user(self.outsider).patch(url, data).status_code, 400)
        self.assertEqual(self.as_user(self.bob).patch(url, data).status_code, 403)
        self.assertEqual(self.as_user(self.alice).patch(url, {"chat_id": "not-a-uuid"}).status_code, 400)
        self.chat.refresh_from_db()
        self.assertEqual(self.chat.name, "alice, bob, carol")


    # #168: the rename is already saved when notifications go out, so a failed push
    # must not turn into an error that makes the user rename again
    def test_rename_succeeds_when_push_fails(self):
        with failing_push():
            response = self.as_user(self.alice).patch(reverse("api-rename-chat"),
                                                      {"chat_id": self.chat.chat_id, "new_name": "Friends"})
        self.assertEqual(response.status_code, 200)
        self.chat.refresh_from_db()
        self.assertEqual(self.chat.name, "Friends")


class RemoveMemberTests(ChatTestCase):

    def remove(self, user, username):
        return self.as_user(user).patch(reverse("api-remove-chat-member"),
                                        {"chat_id": self.chat.chat_id, "to_remove": username})

    def test_admin_removes_member(self):
        self.chat.admins.add(self.carol)
        self.assertEqual(self.remove(self.alice, "carol").status_code, 200)
        self.assertFalse(self.chat.members.filter(pk=self.carol.pk).exists())
        self.assertFalse(self.chat.admins.filter(pk=self.carol.pk).exists())
        self.assertEqual(self.pushed_to(), ["ExponentPushToken[bob]"])

    def test_permissions(self):
        self.assertEqual(self.remove(self.outsider, "bob").status_code, 400)
        self.assertEqual(self.remove(self.bob, "carol").status_code, 403)
        self.assertEqual(self.remove(self.alice, "alice").status_code, 400)
        self.assertEqual(self.remove(self.alice, "nobody").status_code, 400)
        self.assertEqual(self.chat.members.count(), 3)

    def test_removing_down_to_one_member_deletes_chat(self):
        self.chat.members.remove(self.carol)
        self.assertEqual(self.remove(self.alice, "bob").status_code, 200)
        self.assertFalse(Chat.objects.exists())


class AdminRoleTests(ChatTestCase):

    def promote(self, user, data):
        return self.as_user(user).post(reverse("api-add-chat-admin", args=[self.chat.chat_id]), data)

    def demote(self, user, data):
        return self.as_user(user).post(reverse("api-remove-chat-admin", args=[self.chat.chat_id]), data)

    def test_promote_notifies_members(self):
        self.assertEqual(self.promote(self.alice, {"username": "bob"}).status_code, 200)
        self.assertEqual(self.pushed_to(), ["ExponentPushToken[bob]", "ExponentPushToken[carol]"])

    def test_promote_edge_cases(self):
        self.assertEqual(self.promote(self.alice, {}).status_code, 400)
        self.assertEqual(self.promote(self.outsider, {"username": "bob"}).status_code, 400)
        self.assertEqual(self.promote(self.bob, {"username": "carol"}).status_code, 403)
        self.assertEqual(self.promote(self.alice, {"username": "dave"}).status_code, 400)
        response = self.promote(self.alice, {"username": "alice"})
        self.assertIn("already an admin", response.data["details"])
        self.assertEqual(list(self.chat.admins.all()), [self.alice])

    def test_demote_another_admin(self):
        self.chat.admins.add(self.bob)
        self.assertEqual(self.demote(self.alice, {"username": "bob"}).status_code, 200)
        self.assertEqual(list(self.chat.admins.all()), [self.alice])
        self.assertEqual(self.pushed_to(), ["ExponentPushToken[bob]", "ExponentPushToken[carol]"])

    def test_demote_edge_cases(self):
        self.assertEqual(self.demote(self.alice, {}).status_code, 400)
        self.assertEqual(self.demote(self.outsider, {"username": "alice"}).status_code, 400)
        self.assertEqual(self.demote(self.bob, {"username": "alice"}).status_code, 403)
        self.assertEqual(self.demote(self.alice, {"username": "dave"}).status_code, 400)
        self.assertEqual(self.demote(self.alice, {"username": "bob"}).status_code, 400)
        self.assertEqual(self.demote(self.alice, {"username": "alice"}).status_code, 400)
        self.assertEqual(list(self.chat.admins.all()), [self.alice])

    def test_thriveapp_account_can_demote_last_admin(self):
        thrive = make_user("thriveapp")
        self.chat.members.add(thrive)
        self.assertEqual(self.demote(thrive, {"username": "alice"}).status_code, 200)
        self.assertFalse(self.chat.admins.exists())


class MessageTests(ChatTestCase):

    def send(self, user, **data):
        return self.as_user(user).post(reverse("api-send-messages"), dict({"chat_id": self.chat.chat_id}, **data))

    def test_send_regular_message_notifies_other_members(self):
        response = self.send(self.alice, content="Hi all")
        self.assertEqual(response.status_code, 201)
        message = Message.objects.get()
        self.assertEqual((message.content, message.message_type, message.sender), ("Hi all", "REG", self.alice))
        self.assertEqual(sorted(push_messages()), [("ExponentPushToken[bob]", "alice:\nHi all"),
                                                   ("ExponentPushToken[carol]", "alice:\nHi all")])

    def test_message_types_by_label(self):
        quest = make_quest("Walk")
        submitted = SubmittedQuest.objects.create(name="Mine", description="D", email="a", user_name="alice")
        ai = AIGeneratedUserQuest.objects.create(user_name="alice", name="AI", description="D")
        self.send(self.alice, content="sys", message_type="SYSTEM")
        self.send(self.alice, content="q", message_type="share quest", quest_id=quest.id)
        self.send(self.alice, content="s", message_type="Share Submitted Quest", quest_id=submitted.id)
        # AI quests are personal, so they can't be shared to a chat
        self.assertEqual(self.send(self.alice, content="a", message_type="Share AI Generated Quest",
                                   quest_id=ai.id).status_code, 400)
        messages = {m.content: m for m in Message.objects.all()}
        self.assertEqual(messages["sys"].message_type, "SYS")
        self.assertEqual(messages["q"].quest, quest)
        self.assertEqual(messages["s"].submitted_quest, submitted)
        self.assertNotIn("a", messages)

    # #168: the message is already saved when notifications go out, so a failed push
    # must not report "couldn't send", which leads the user to send it again
    def test_message_is_sent_once_when_push_fails(self):
        with failing_push():
            response = self.send(self.alice, content="Hi all")
        self.assertEqual(response.status_code, 201)
        self.assertEqual(Message.objects.count(), 1)

    def test_unknown_message_type(self):
        response = self.send(self.alice, content="x", message_type="shout")
        self.assertEqual(response.status_code, 400)
        self.assertIn("format isn't supported", response.data["error"])
        self.assertFalse(Message.objects.exists())

    def test_non_member_cannot_send(self):
        self.assertEqual(self.send(self.outsider, content="Hi").status_code, 403)
        self.assertFalse(Message.objects.exists())

    def test_thriveapp_account_can_send_without_being_a_member(self):
        self.assertEqual(self.send(make_user("thriveapp"), content="Welcome").status_code, 201)

    def test_missing_content(self):
        self.assertEqual(self.send(self.alice).status_code, 400)
        self.assertEqual(self.send(self.alice, content="x", quest_id=999999).status_code, 400)

    def make_messages(self):
        old = Message.objects.create(chat_id=self.chat, sender=self.bob, content="old")
        Message.objects.filter(pk=old.pk).update(time_sent=timezone.now() - timedelta(hours=2))
        Message.objects.create(chat_id=self.chat, sender=self.alice, content="mine")
        return Message.objects.create(chat_id=self.chat, sender=self.carol, content="new")

    def test_get_all_messages(self):
        self.make_messages()
        response = self.as_user(self.alice).get(reverse("api-get-messages", args=[self.chat.chat_id]))
        self.assertEqual(sorted(m["content"] for m in response.data["messages"]), ["mine", "new", "old"])
        self.assertEqual(response.data["messages"][0]["message_type"], "Regular")

    def test_non_member_cannot_read_messages(self):
        self.make_messages()
        response = self.as_user(self.outsider).get(reverse("api-get-messages", args=[self.chat.chat_id]))
        self.assertIn(response.status_code, (401, 403))

    def test_unread_count(self):
        self.make_messages()
        url = reverse("api-get-num-unread-messages", args=[self.chat.chat_id])
        self.assertEqual(self.as_user(self.alice).get(url).data, {"num_unread_messages": 2})
        ChatAccessHistory.objects.create(user=self.alice, chat=self.chat,
                                         last_access_time=timezone.now() - timedelta(hours=1))
        self.assertEqual(self.as_user(self.alice).get(url).data, {"num_unread_messages": 1})

    def test_last_access_time(self):
        url = reverse("api-update-chat-last-access-time")
        first = self.as_user(self.alice).post(url, {"chat_id": self.chat.chat_id}).data["last_access_time"]
        second = self.as_user(self.alice).post(url, {"chat_id": self.chat.chat_id}).data["last_access_time"]
        self.assertGreater(second, first)
        self.assertEqual(ChatAccessHistory.objects.filter(user=self.alice).count(), 1)

        other_chat = Chat.objects.create(name="other")
        other_chat.members.add(self.alice)
        times = self.as_user(self.alice).get(reverse("api-get-all-chat-last-access-times")).data
        self.assertEqual([t["chat"] for t in times], [self.chat.chat_id])

    # Bug #122: the view filters on a "timestamp" field, which doesn't exist (the
    # field is time_sent), so it always fails with FieldError (500)
    def test_messages_between_times(self):
        self.make_messages()
        client = self.as_user(self.alice)
        client.raise_request_exception = False
        now = timezone.now()
        response = client.get(reverse("api-get-interval-messages"), {
            "chat_id": self.chat.chat_id, "from": (now - timedelta(minutes=5)).isoformat(),
            "to": (now + timedelta(minutes=5)).isoformat()})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(sorted(m["content"] for m in response.data["messages"]), ["mine", "new"])

    # Bug #122: Missing, malformed, or reversed time interval parameters should return a client error.
    def test_invalid_messages_between_times_parameters_return_400(self):
        now = timezone.now()
        start = (now - timedelta(minutes=5)).isoformat()
        end = (now + timedelta(minutes=5)).isoformat()
        invalid_params = (
            {},
            {"chat_id": "not-a-uuid", "from": start, "to": end},
            {"chat_id": str(self.chat.chat_id), "from": "not-a-time", "to": end},
            {"chat_id": str(self.chat.chat_id), "from": end, "to": start},
            {"chat_id": "' OR 1=1 --", "from": start, "to": end},
        )

        for params in invalid_params:
            with self.subTest(params=params):
                client = self.as_user(self.alice)
                client.raise_request_exception = False
                response = client.get(
                    reverse("api-get-interval-messages"), params)
                self.assertEqual(response.status_code, 400)

    # Bug #122: Only chat members may read messages from a time interval.
    def test_non_member_cannot_read_messages_between_times(self):
        self.make_messages()
        now = timezone.now()
        response = self.as_user(self.outsider).get(reverse("api-get-interval-messages"), {
            "chat_id": str(self.chat.chat_id),
            "from": (now - timedelta(days=1)).isoformat(),
            "to": (now + timedelta(minutes=5)).isoformat(),
        })
        self.assertEqual(response.status_code, 403)

    # Bug #122: An interval whose endpoints are equal is a valid boundary.
    def test_messages_between_equal_times(self):
        message = Message.objects.create(chat_id=self.chat, sender=self.bob, content="exact")
        timestamp = message.time_sent.isoformat()
        response = self.as_user(self.alice).get(reverse("api-get-interval-messages"), {
            "chat_id": str(self.chat.chat_id), "from": timestamp, "to": timestamp,
        })
        self.assertEqual(response.status_code, 200)
        self.assertEqual([item["content"] for item in response.data["messages"]], ["exact"])

    def test_chats_and_metadata(self):
        self.make_messages()
        empty = Chat.objects.create(name="empty")
        empty.members.add(self.alice)
        Chat.objects.create(name="not mine").members.add(self.bob)

        chats = self.as_user(self.alice).get(reverse("api-get-user-chats")).data
        self.assertEqual(sorted(c["name"] for c in chats), ["alice, bob, carol", "empty"])

        metadata = self.as_user(self.alice).get(reverse("api-get-all-chat-metadata")).data
        self.assertEqual(metadata[str(self.chat.chat_id)]["num_unread_messages"], 2)
        self.assertEqual(metadata[str(empty.chat_id)], {"latest_message_time": -1, "num_unread_messages": 0})

        ChatAccessHistory.objects.create(user=self.alice, chat=self.chat,
                                         last_access_time=timezone.now() - timedelta(hours=1))
        metadata = self.as_user(self.alice).get(reverse("api-get-all-chat-metadata")).data
        self.assertEqual(metadata[str(self.chat.chat_id)]["num_unread_messages"], 1)

    def test_chat_list_query_count_does_not_scale_with_chat_count(self):
        client = self.as_user(self.alice)
        url = reverse("api-get-user-chats")

        with CaptureQueriesContext(connection) as single_chat_queries:
            response = client.get(url)
        self.assertEqual(response.status_code, 200)

        chats = Chat.objects.bulk_create(
            [Chat(name=f"chat {index}") for index in range(99)]
        )
        membership = Chat.members.through
        membership.objects.bulk_create(
            [
                membership(chat_id=chat.chat_id, user_id=user.pk)
                for chat in chats
                for user in (self.alice, self.bob)
            ]
        )

        with CaptureQueriesContext(connection) as multiple_chat_queries:
            response = client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.data), 100)
        self.assertLessEqual(
            len(multiple_chat_queries),
            len(single_chat_queries) + 2,
            "Loading 100 chats should use a near-constant number of database queries.",
        )

    def test_chat_metadata_query_count_does_not_scale_with_chat_count(self):
        client = self.as_user(self.alice)
        url = reverse("api-get-all-chat-metadata")

        with CaptureQueriesContext(connection) as single_chat_queries:
            response = client.get(url)
        self.assertEqual(response.status_code, 200)

        chats = Chat.objects.bulk_create(
            [Chat(name=f"empty chat {index}") for index in range(99)]
        )
        membership = Chat.members.through
        membership.objects.bulk_create(
            [membership(chat_id=chat.chat_id, user_id=self.alice.pk) for chat in chats]
        )

        with CaptureQueriesContext(connection) as multiple_chat_queries:
            response = client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.data), 100)
        self.assertLessEqual(
            len(multiple_chat_queries),
            len(single_chat_queries) + 2,
            "Loading metadata for 100 chats should use a near-constant number of database queries.",
        )

    def test_chat_members(self):
        self.chat.admins.add(self.bob)
        response = self.as_user(self.carol).get(reverse("api-get-chat-members", args=[self.chat.chat_id]))
        admins = {m["username"]: m["is_admin"] for m in response.data["members"]}
        self.assertEqual(admins, {"alice": True, "bob": True, "carol": False})
        self.assertEqual(self.as_user(self.outsider).get(
            reverse("api-get-chat-members", args=[self.chat.chat_id])).status_code, 403)

    def test_chat_members_of_missing_chat(self):
        import uuid
        self.assertEqual(self.as_user(self.alice).get(
            reverse("api-get-chat-members", args=[uuid.uuid4()])).status_code, 404)

    def test_clear_chat_by_non_member(self):
        self.make_messages()
        self.assertEqual(self.as_user(self.outsider).post(
            reverse("api-clear-chat", args=[self.chat.chat_id])).status_code, 400)
        self.assertEqual(Message.objects.count(), 3)

    def test_clear_chat_notifies_members(self):
        self.as_user(self.alice).post(reverse("api-clear-chat", args=[self.chat.chat_id]))
        self.assertEqual(self.pushed_to(), ["ExponentPushToken[bob]", "ExponentPushToken[carol]"])


class ShareQuestMessageTests(ChatTestCase):

    def setUp(self):
        super().setUp()
        self.quest = make_quest("Walk")
        self.submitted = SubmittedQuest.objects.create(name="Mine", description="D", email="a", user_name="alice")
        self.ai = AIGeneratedUserQuest.objects.create(user_name="alice", name="AI walk", description="D")

    def share(self, name, user, **data):
        return self.as_user(user).post(reverse(name), dict({"chat_id": self.chat.chat_id}, **data))

    def test_share_each_quest_kind(self):
        self.share("api-send-quest-messages", self.alice, quest_id=self.quest.id, response="Loved it")
        self.share("api-send-submitted-quest-messages", self.alice, quest_id=self.submitted.id)
        # The old AI quest share route is retired: AI quests are personal
        self.assertEqual(self.share("api-send-ai-generated-user-quest-messages", self.alice,
                                    quest_id=self.ai.id, response="Fun").status_code, 400)
        messages = {m.content.split("\n")[0]: m for m in Message.objects.all()}
        self.assertEqual(messages["alice has successfully completed Walk!"].quest, self.quest)
        self.assertIn("alice's response was: \nLoved it",
                      messages["alice has successfully completed Walk!"].content)
        self.assertEqual(messages["alice has successfully completed Mine!"].submitted_quest, self.submitted)
        self.assertNotIn("alice has successfully completed AI walk!", messages)
        self.assertEqual(len(push_messages()), 4)

    def test_share_without_response(self):
        self.share("api-send-quest-messages", self.alice, quest_id=self.quest.id)
        self.share("api-send-ai-generated-user-quest-messages", self.alice, quest_id=self.ai.id)
        self.share("api-send-submitted-quest-messages", self.alice, quest_id=self.submitted.id, response="Ok")
        self.assertEqual(Message.objects.filter(content__contains="response was").count(), 1)

    def test_non_member_cannot_share(self):
        for name, quest_id in [("api-send-quest-messages", self.quest.id),
                               ("api-send-submitted-quest-messages", self.submitted.id)]:
            self.assertEqual(self.share(name, self.outsider, quest_id=quest_id).status_code, 403, name)
        # The retired AI quest share route refuses everyone
        self.assertEqual(self.share("api-send-ai-generated-user-quest-messages", self.outsider,
                                    quest_id=self.ai.id).status_code, 400)
        self.assertFalse(Message.objects.exists())

    def test_bad_requests_send_nothing(self):
        for name in ["api-send-quest-messages", "api-send-submitted-quest-messages"]:
            response = self.share(name, self.alice, quest_id=999999)
            self.assertIn("error_message", response.data, name)
        self.assertEqual(self.share("api-send-ai-generated-user-quest-messages", self.alice,
                                    quest_id=999999).status_code, 400)
        self.assertFalse(Message.objects.exists())

    def test_failed_share_returns_400(self):
        self.assertEqual(self.share("api-send-quest-messages", self.alice, quest_id=999999).status_code, 400)


class ShareJourneyMessageTests(ChatTestCase):

    def setUp(self):
        super().setUp()
        self.walk, self.stretch = make_quest("Walk"), make_quest("Stretch")
        # Built-in and user-made journeys can have the same ID
        self.journey = make_journey("Calm", quests=[self.walk, self.stretch])
        self.submitted = SubmittedJourney.objects.create(id=self.journey.id, name="Mine", description="D",
                                                         email="alice@example.invalid", user_name="alice")
        SubmittedJourneyQuests.objects.create(journey=self.submitted, quest=self.stretch, order=0)
        SubmittedJourneyQuests.objects.create(journey=self.submitted, quest=self.walk, order=1)

    def share(self, message_type, journey_id):
        return self.as_user(self.alice).post(reverse("api-send-messages"), {
            "chat_id": self.chat.chat_id, "content": "Check out this journey!",
            "message_type": message_type, "journey_id": journey_id})

    def test_share_each_journey_kind(self):
        self.assertEqual(self.share("share journey", self.journey.id).status_code, 201)
        self.assertEqual(self.share("share submitted journey", self.submitted.id).status_code, 201)

        response = self.as_user(self.bob).get(reverse("api-get-messages", args=[self.chat.chat_id]))
        messages = {m["message_type"]: m for m in response.data["messages"]}
        builtin = messages["Share Journey"]
        self.assertEqual((builtin["journey"]["name"], builtin["submitted_journey"]), ("Calm", None))
        self.assertEqual([q["name"] for q in builtin["journey"]["quests"]], ["Walk", "Stretch"])
        submitted = messages["Share Submitted Journey"]
        self.assertEqual((submitted["submitted_journey"]["name"], submitted["journey"]), ("Mine", None))
        self.assertEqual([q["name"] for q in submitted["submitted_journey"]["quests"]], ["Stretch", "Walk"])
        self.assertNotIn("email", submitted["submitted_journey"])

    def test_sharing_a_missing_journey_sends_nothing(self):
        self.assertEqual(self.share("share journey", 999999).status_code, 400)
        self.assertEqual(self.share("share submitted journey", 999999).status_code, 400)
        self.assertFalse(Message.objects.exists())
