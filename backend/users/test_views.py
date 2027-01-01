"""API tests for the users app (accounts, buddies, playlists and profile settings).

Tests marked @expectedFailure describe the correct behaviour for a known bug,
named in the comment above them. They pass once the bug is fixed; then remove
the decorator.
"""

import io
import json
import re
from datetime import time, timedelta
from smtplib import SMTPException
from unittest import expectedFailure, mock

from django.contrib.auth.tokens import default_token_generator
from django.core import mail
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.db.models import F
from django.urls import reverse
from django.utils import timezone
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode
from PIL import Image
from rest_framework.authtoken.models import Token

from HappinessAppApi.test_helpers import (ApiTestCase, give_push_token, PASSWORD, client_for, make_journey, make_quest, make_user,
                                          push_messages)
from inbox.models import Chat
from journeys.models import (AccessibleBy, Journey, JourneyQuests, SubmittedJourney, SubmittedJourneyQuests,
                             SubmittedQuest)
from progress.models import Progress, SubmittedProgress
from users.models import (Buddy_Request, Journey_Playlist_Object, Playlist_Object, User, User_Playlist_Object,
                          UserMeta)
from users.tokens import account_activation_token


def uid(user):
    return urlsafe_base64_encode(force_bytes(user.pk))


def png_upload(name="photo.png"):
    buffer = io.BytesIO()
    Image.new("RGB", (2, 2), "purple").save(buffer, format="PNG")
    return SimpleUploadedFile(name, buffer.getvalue(), content_type="image/png")


def make_submitted_quest(owner, name="My quest", **fields):
    defaults = dict(description="Desc", email=owner.email, user_name=owner.username, created_by=owner)
    defaults.update(fields)
    return SubmittedQuest.objects.create(name=name, **defaults)


class RegisterTests(ApiTestCase):

    def register(self, **fields):
        data = {"firstname": "Ada", "lastname": "Lovelace", "username": "ada", "email": "ada@example.invalid",
                "password": PASSWORD, "age": 30, "sex": "F"}
        data.update(fields)
        return client_for().post(reverse("api-user-register"), data, format="json")

    def test_register_creates_inactive_user_and_sends_activation_email(self):
        response = self.register(phone_number="4165550100")
        self.assertEqual(response.status_code, 200)
        user = User.objects.get(username="ada")
        self.assertFalse(user.is_active)
        self.assertTrue(user.check_password(PASSWORD))
        meta = UserMeta.objects.get(user=user)
        self.assertEqual((meta.firstname, meta.lastname, meta.age, meta.phone_number),
                         ("Ada", "Lovelace", 30, "4165550100"))
        self.assertTrue(Token.objects.filter(user=user).exists())
        self.assertEqual(mail.outbox[0].to, ["ada@example.invalid"])
        self.assertIn(f"emailVerification/{uid(user)}/", mail.outbox[0].body)

    def test_phone_number_is_optional(self):
        self.assertEqual(self.register().status_code, 200)
        self.assertIsNone(UserMeta.objects.get(user__username="ada").phone_number)

    def test_duplicate_username_email_or_phone(self):
        make_user("ada", phone_number="4165550100")
        self.assertEqual(self.register(email="new@example.invalid").status_code, 400)
        self.assertEqual(self.register(username="new").data["response"],
                         "An account is already registered with this email address.")
        self.assertEqual(self.register(username="new", email="new@example.invalid",
                                       phone_number="4165550100").status_code, 400)
        self.assertEqual(User.objects.count(), 1)

    def test_activation_link_activates_account(self):
        self.register()
        user = User.objects.get(username="ada")
        token = account_activation_token.make_token(user)
        response = self.client.get(reverse("emailActivate", args=[uid(user), token]))
        self.assertTemplateUsed(response, "confirmed.html")
        user.refresh_from_db()
        self.assertTrue(user.is_active)
        # The link only works once, because the token includes is_active
        self.assertTemplateUsed(self.client.get(reverse("emailActivate", args=[uid(user), token])), "timeout.html")

    def test_bad_activation_links(self):
        self.register()
        user = User.objects.get(username="ada")
        self.assertTemplateUsed(self.client.get(reverse("emailActivate", args=[uid(user), "bad-token"])),
                                "timeout.html")
        self.assertTemplateUsed(self.client.get(reverse("emailActivate", args=["bad-uid", "bad-token"])),
                                "timeout.html")
        user.refresh_from_db()
        self.assertFalse(user.is_active)

    # Known bug: a missing field raises KeyError (500) instead of returning 400
    @expectedFailure
    def test_missing_field_returns_400(self):
        client = client_for()
        client.raise_request_exception = False
        response = client.post(reverse("api-user-register"), {"username": "ada", "email": "ada@example.invalid"},
                               format="json")
        self.assertEqual(response.status_code, 400)

    def test_invalid_email_is_rejected(self):
        self.assertEqual(self.register(email="not-an-email").status_code, 400)

    def test_failed_activation_email_does_not_leave_a_stuck_account(self):
        client = client_for()
        client.raise_request_exception = False
        with mock.patch("users.views.send_mail", side_effect=SMTPException("530 Authentication Required")):
            client.post(reverse("api-user-register"), {
                "firstname": "Ada", "lastname": "L", "username": "ada", "email": "ada@example.invalid",
                "password": PASSWORD, "age": 30, "sex": "F"}, format="json")
        self.assertEqual(self.register().status_code, 200)

    def test_failed_activation_email_returns_a_message_the_app_can_show(self):
        for error in (SMTPException("530 Authentication Required"), ConnectionRefusedError("mail server down")):
            with mock.patch("users.views.send_mail", side_effect=error):
                response = self.register()
            self.assertEqual(response.status_code, 503)
            self.assertIn("try again", response.data["response"])
            self.assertFalse(User.objects.filter(username="ada").exists())
            self.assertFalse(UserMeta.objects.exists())
            self.assertFalse(Token.objects.exists())


class LoginAndAccountStatusTests(ApiTestCase):

    def setUp(self):
        super().setUp()
        self.user = make_user()

    def test_login_returns_token(self):
        response = client_for().post(reverse("api-user-login"), {"username": "alice", "password": PASSWORD})
        self.assertEqual(response.data["token"], Token.objects.get(user=self.user).key)

    def test_login_fails_for_wrong_password_and_inactive_user(self):
        self.assertEqual(client_for().post(reverse("api-user-login"),
                                           {"username": "alice", "password": "wrong"}).status_code, 400)
        self.user.is_active = False
        self.user.save()
        self.assertEqual(client_for().post(reverse("api-user-login"),
                                           {"username": "alice", "password": PASSWORD}).status_code, 400)

    def test_is_active_does_not_reveal_which_usernames_exist(self):
        # Kept only for older app versions, which call it before logging in
        self.user.is_active = False
        self.user.save()
        for username in ("alice", "nobody"):
            self.assertEqual(client_for().get(reverse("api-user-is-active"), {"username": username}).data,
                             {"active": True})

    def test_inactive_user_with_right_password_is_told_to_activate(self):
        self.user.is_active = False
        self.user.save()
        response = client_for().post(reverse("api-user-login"), {"username": "alice", "password": PASSWORD})
        self.assertEqual((response.status_code, response.data), (400, {"response": "NotActivated"}))

    def test_inactive_user_with_wrong_password_gets_the_usual_error(self):
        self.user.is_active = False
        self.user.save()
        response = client_for().post(reverse("api-user-login"), {"username": "alice", "password": "wrong"})
        self.assertEqual(response.status_code, 400)
        self.assertNotIn("response", response.data)

    def test_login_works_with_an_old_token_in_the_header(self):
        client = client_for()
        client.credentials(HTTP_AUTHORIZATION="Token not-a-real-token")
        response = client.post(reverse("api-user-login"), {"username": "alice", "password": PASSWORD})
        self.assertEqual(response.status_code, 200)

    # Bug #122: Invalid username query values are rejected, and SQL-like text gets the same
    # answer as any other username (see test_is_active_does_not_reveal_which_usernames_exist).
    def test_is_active_validates_username_query(self):
        url = reverse("api-user-is-active")
        self.assertEqual(client_for().get(url).status_code, 400)
        self.assertEqual(client_for().get(url, {"username": " "}).status_code, 400)
        self.assertEqual(client_for().get(url, {"username": "a" * 100}).status_code, 200)
        self.assertEqual(client_for().get(url, {"username": "a" * 101}).status_code, 400)
        self.assertEqual(client_for().get(url, {"username": "' OR 1=1 --"}).data,
                         {"active": True})

    def test_is_valid_token(self):
        self.assertEqual(client_for(self.user).get(reverse("api-user-is-valid-token")).data, {"valid": True})
        self.assertEqual(client_for().get(reverse("api-user-is-valid-token")).status_code, 401)
        bad_token = client_for()
        bad_token.credentials(HTTP_AUTHORIZATION="Token not-a-real-token")
        self.assertEqual(bad_token.get(reverse("api-user-is-valid-token")).status_code, 401)

    def test_is_admin(self):
        self.assertEqual(client_for(self.user).get(reverse("api-user-is-admin")).data, {"status": False})
        self.user.is_staff = True
        self.user.save()
        self.assertEqual(client_for(self.user).get(reverse("api-user-is-admin")).data, {"status": True})

    def test_get_user_email(self):
        self.assertEqual(client_for(self.user).get(reverse("api-get-user-email")).data,
                         {"email": "alice@example.invalid"})


class ProfileSettingsTests(ApiTestCase):

    def setUp(self):
        super().setUp()
        self.user = make_user()
        self.client = client_for(self.user)

    def meta(self):
        return UserMeta.objects.get(user=self.user)

    # get_user_meta reuses the name api-user-set-notification-time, so reverse() can't find the
    # set view and these tests use its path
    def test_notification_time(self):
        self.assertEqual(self.client.get(reverse("api-user-get-notification-time")).data["time"], time(9, 0))
        response = self.client.post("/api/auth/set_notification_time/", {"time": "07:30:00"})
        self.assertEqual(response.data["time"], time(7, 30))
        self.assertEqual(self.meta().pref_alert_time, time(7, 30))

    # Known bug: a badly formatted time raises ValueError (500) instead of returning 400
    @expectedFailure
    def test_bad_notification_time_returns_400(self):
        self.client.raise_request_exception = False
        self.assertEqual(self.client.post("/api/auth/set_notification_time/", {"time": "7am"}).status_code, 400)

    def test_get_user_meta(self):
        response = self.client.get("/api/auth/get_user_meta/")
        self.assertEqual(response.data["firstname"], "Alice")
        self.assertEqual(response.data["level_xp_requirement"], 100)
        self.assertIsNone(response.data["profile_picture"])

    def test_set_display_name(self):
        response = self.client.patch(reverse("set-display-name"), {"firstname": " Ada ", "lastname": "Byron"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual((self.meta().firstname, self.meta().lastname), ("Ada", "Byron"))

    def test_set_display_name_needs_both_names(self):
        self.assertEqual(self.client.patch(reverse("set-display-name"), {"firstname": "Ada"}).status_code, 400)
        self.assertEqual(self.client.patch(reverse("set-display-name"),
                                           {"firstname": " ", "lastname": "B"}).status_code, 400)
        self.assertEqual(self.meta().firstname, "Alice")

    def test_set_interests_replaces_them(self):
        response = self.client.post(reverse("api-set-user-interests"), {"interests": ["coding", " reading ", "coding"]},
                                    format="json")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["interests"], ["coding", "reading"])
        self.client.post(reverse("api-set-user-interests"), {"interests": ["art"]}, format="json")
        self.assertEqual(sorted(self.meta().interests.names()), ["art"])

    def test_set_interests_needs_a_list_of_text(self):
        for body in ({}, {"interests": "coding"}, {"interests": [1, 2]}):
            self.assertEqual(self.client.post(reverse("api-set-user-interests"), body, format="json").status_code,
                             400, body)

    def test_set_bio(self):
        # Trailing spaces are removed; leading ones are kept, as people may indent on purpose
        self.client.post(reverse("set-user-bio"), {"bio": "  Hi there  "})
        self.assertEqual(self.meta().bio, "  Hi there")
        self.client.post(reverse("set-user-bio"), {})
        self.assertEqual(self.meta().bio, "")

    def test_set_phone_number(self):
        response = self.client.post(reverse("set-phone-number"), {"phone_number": "4165550100"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.meta().phone_number, "4165550100")

    def test_set_phone_number_rejects_missing_or_non_numeric(self):
        self.assertEqual(self.client.post(reverse("set-phone-number"), {}).status_code, 400)
        self.assertEqual(self.client.post(reverse("set-phone-number"), {"phone_number": "416-555"}).status_code, 400)
        self.assertEqual(self.client.post(reverse("set-phone-number"), {"phone_number": "1" * 16}).status_code, 400)

    def test_phone_number_keeps_leading_zero(self):
        self.client.post(reverse("set-phone-number"), {"phone_number": "0412345678"})
        self.assertEqual(self.meta().phone_number, "0412345678")

    # Known bug: a number that another account already has fails the unique
    # constraint (500) instead of returning 400
    @expectedFailure
    def test_phone_number_already_in_use_returns_400(self):
        make_user("bob", phone_number="4165550100")
        self.client.raise_request_exception = False
        self.assertEqual(self.client.post(reverse("set-phone-number"), {"phone_number": "4165550100"}).status_code,
                         400)

    def test_set_expo_token(self):
        self.client.post(reverse("api-set-expo-token"), {"expo_token": "ExponentPushToken[test]"})
        self.user.refresh_from_db()
        self.assertEqual(self.user.expo_token, "ExponentPushToken[test]")

    def test_get_interests(self):
        self.meta().interests.set(["art", "music"])
        self.assertEqual(sorted(self.client.get(reverse("api-get-user-interests")).data), ["art", "music"])

    def test_coins(self):
        UserMeta.objects.filter(user=self.user).update(coins=42)
        self.assertEqual(self.client.get(reverse("api-get-coins")).data, {"coins": 42})
        self.assertEqual(client_for(make_user("nometa", with_meta=False)).get(reverse("api-get-coins")).status_code,
                         400)

    def test_upload_profile_picture(self):
        response = self.client.post(reverse("upload-profile-picture"), {"profile_picture": png_upload()},
                                    format="multipart")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(self.meta().profile_picture.name.startswith("assets/profile_pics/photo"))
        self.assertIn("assets/profile_pics/photo", response.data["profile_picture"])

    def test_upload_profile_picture_without_file(self):
        self.assertEqual(self.client.post(reverse("upload-profile-picture"), {}).status_code, 400)

    def test_settings_require_login(self):
        for name in ["api-user-get-notification-time", "api-get-coins", "api-get-user-email"]:
            self.assertEqual(client_for().get(reverse(name)).status_code, 401, name)
        self.assertEqual(client_for().patch(reverse("set-display-name"), {}).status_code, 401)


class UsernameChangeTests(ApiTestCase):

    def setUp(self):
        super().setUp()
        self.alice = make_user("alice")
        self.bob = make_user("bob")
        self.client = client_for(self.alice)

    def test_change_username_updates_default_chat_names(self):
        default_name = Chat.objects.create(name="alice, bob")
        custom_name = Chat.objects.create(name="Book club")
        for chat in (default_name, custom_name):
            chat.members.add(self.alice, self.bob)

        response = self.client.patch(reverse("set-username"), {"username": "zed"})
        self.assertEqual(response.data["username"], "zed")
        self.alice.refresh_from_db()
        self.assertEqual(self.alice.username, "zed")
        default_name.refresh_from_db()
        custom_name.refresh_from_db()
        self.assertEqual(default_name.name, "bob, zed")
        self.assertEqual(custom_name.name, "Book club")

    def test_username_must_be_new_and_non_empty(self):
        self.assertEqual(self.client.patch(reverse("set-username"), {"username": "bob"}).status_code, 400)
        self.assertEqual(self.client.patch(reverse("set-username"), {"username": "  "}).status_code, 400)
        self.alice.refresh_from_db()
        self.assertEqual(self.alice.username, "alice")


class UserLookupTests(ApiTestCase):

    def setUp(self):
        super().setUp()
        self.ada = make_user("ada", firstname="Ada", lastname="Lovelace", phone_number="4165550100")
        self.grace = make_user("grace", firstname="Grace", lastname="Hopper")
        self.client = client_for(self.ada)

    def search(self, text):
        return sorted(self.client.post(reverse("get-users-with-search"), {"to": text}).data["response"])

    def test_search_by_username_name_reverse_name_and_phone(self):
        self.assertEqual(self.search("GRA"), ["grace"])
        self.assertEqual(self.search("ada love"), ["ada"])
        self.assertEqual(self.search("hopper g"), ["grace"])
        self.assertEqual(self.search("416"), ["ada"])
        self.assertEqual(self.search("zzz"), [])

    def test_each_user_appears_once(self):
        make_user("adam", firstname="Ada", lastname="Smith")
        self.assertEqual(self.search("ada"), ["ada", "adam"])

    def test_search_requires_login(self):
        self.assertEqual(client_for().post(reverse("get-users-with-search"), {"to": "416"}).status_code, 401)

    # #212: these used to answer logged-out requests
    def test_lookups_require_login(self):
        for name, data in [("get-name-with-username", {"username": "grace"}),
                           ("api-fetch-users", {}),
                           ("api-fetch-user-by-username", {"username": "grace"})]:
            self.assertEqual(client_for().post(reverse(name), data).status_code, 401, name)

    # #212: phone number -> username lookup is gone (Add Friend uses match-phone-numbers)
    def test_user_with_phone_number_is_removed(self):
        self.assertEqual(self.client.post("/api/auth/get-user-with-phone-number/",
                                          {"phone_number": "4165550100"}).status_code, 404)

    def test_name_with_username(self):
        self.assertEqual(self.client.post(reverse("get-name-with-username"), {"username": "grace"}).data,
                         {"response": "Grace Hopper"})
        self.assertEqual(self.client.post(reverse("get-name-with-username"), {"username": "x"}).status_code, 404)

    # Known bug: a user without UserMeta raises DoesNotExist (500) instead of 404
    @expectedFailure
    def test_name_with_username_without_meta(self):
        make_user("nometa", with_meta=False)
        self.client.raise_request_exception = False
        self.assertEqual(self.client.post(reverse("get-name-with-username"), {"username": "nometa"}).status_code,
                         404)

    def test_fetch_all_users(self):
        make_user("nometa", with_meta=False)
        users = {u["username"]: u for u in self.client.post(reverse("api-fetch-users")).data["users"]}
        self.assertEqual(set(users), {"ada", "grace", "nometa"})
        self.assertEqual(users["ada"]["firstname"], "Ada")
        self.assertEqual(users["nometa"]["interests"], [])
        self.assertIsNone(users["nometa"]["level"])

    # #212: other users' phone numbers, ages and sex stay private
    def test_fetch_all_users_hides_personal_details(self):
        for user in self.client.post(reverse("api-fetch-users")).data["users"]:
            for field in ("phone_number", "age", "sex"):
                self.assertNotIn(field, user, user["username"])

    def test_fetch_all_users_error(self):
        with mock.patch.object(User.objects, "select_related", side_effect=RuntimeError("db down")):
            response = self.client.post(reverse("api-fetch-users"))
        self.assertEqual(response.status_code, 500)
        self.assertEqual(response.data["users"], [])

    def test_fetch_user_by_username(self):
        make_user("nometa", with_meta=False)
        response = self.client.post(reverse("api-fetch-user-by-username"), {"username": "grace"})
        self.assertEqual(response.data["user"]["firstname"], "Grace")
        self.assertEqual(response.data["user"]["level_xp_requirement"], 100)
        response = self.client.post(reverse("api-fetch-user-by-username"), {"username": "nometa"})
        self.assertIsNone(response.data["user"]["level"])
        self.assertEqual(self.client.post(reverse("api-fetch-user-by-username"), {}).status_code, 400)
        self.assertEqual(self.client.post(reverse("api-fetch-user-by-username"),
                                          {"username": "nobody"}).status_code, 404)

    def test_fetch_user_by_username_error(self):
        with mock.patch.object(User.objects, "filter", side_effect=RuntimeError("db down")):
            response = self.client.post(reverse("api-fetch-user-by-username"), {"username": "grace"})
        self.assertEqual(response.status_code, 500)

    def test_random_non_buddy(self):
        self.ada.buddy.add(self.grace)
        self.assertEqual(self.client.get(reverse("api-get-random-user")).data, {"details": "No random buddy match."})
        make_user("carol")
        self.assertEqual(self.client.get(reverse("api-get-random-user")).data, {"username": "carol"})


class BuddyTests(ApiTestCase):

    def setUp(self):
        super().setUp()
        self.alice = make_user("alice")
        self.bob = make_user("bob")
        give_push_token(self.bob)
        self.client = client_for(self.alice)

    def send(self, frm, to):
        return self.client.post(reverse("api-send-buddy-request"), {"from": frm, "to": to}).data["response"]

    def are_buddies(self, a, b):
        return a.buddy.filter(pk=b.pk).exists() and b.buddy.filter(pk=a.pk).exists()

    def test_send_request_notifies_recipient(self):
        self.assertEqual(self.send("alice", "bob"), "Buddy request sent!")
        self.assertTrue(Buddy_Request.objects.filter(from_user=self.alice, to_user=self.bob).exists())
        self.assertEqual(push_messages(), [("ExponentPushToken[bob]", "You got a buddy request from alice!")])

    def test_no_push_without_token(self):
        client_for(self.bob).post(reverse("api-send-buddy-request"), {"to": "alice"})
        self.assertEqual(push_messages(), [])

    def test_send_request_edge_cases(self):
        self.assertEqual(self.send("alice", "alice"), "Same User")
        self.assertEqual(self.send("alice", "nobody"), "No such user")
        self.send("alice", "bob")
        self.assertEqual(self.send("alice", "bob"), "Buddy request already sent!")
        self.assertEqual(Buddy_Request.objects.count(), 1)

    def test_request_to_someone_who_already_asked_makes_buddies(self):
        Buddy_Request.objects.create(from_user=self.bob, to_user=self.alice)
        self.assertEqual(self.send("alice", "bob"), "Buddies!")
        self.assertTrue(self.are_buddies(self.alice, self.bob))
        self.assertFalse(Buddy_Request.objects.exists())
        self.assertEqual(self.send("alice", "bob"), "Already buddy!")

    def test_accept_request(self):
        Buddy_Request.objects.create(from_user=self.bob, to_user=self.alice)
        Buddy_Request.objects.create(from_user=self.alice, to_user=self.bob)
        response = self.client.post(reverse("api-accept-buddy-request"), {"from": "bob", "to": "alice"})
        self.assertEqual(response.data["response"], "Buddy Request Accepted!")
        self.assertTrue(self.are_buddies(self.alice, self.bob))
        self.assertFalse(Buddy_Request.objects.exists())

    def test_reject_request(self):
        Buddy_Request.objects.create(from_user=self.bob, to_user=self.alice)
        self.client.post(reverse("api-reject-buddy-request"), {"from": "bob", "to": "alice"})
        self.assertFalse(Buddy_Request.objects.exists())
        self.assertFalse(self.are_buddies(self.alice, self.bob))

    def test_fetch_requests(self):
        Buddy_Request.objects.create(from_user=self.bob, to_user=self.alice)
        self.assertEqual(self.client.post(reverse("api-fetch-buddy-request")).data, {"requests": ["bob"]})
        self.assertEqual(client_for(self.bob).post(reverse("api-fetch-buddy-request")).data, {"requests": []})

    def test_fetch_buddies(self):
        no_meta = make_user("nometa", with_meta=False)
        self.alice.buddy.add(self.bob, no_meta)
        buddies = {b["username"]: b for b in self.client.post(reverse("api-fetch-buddy")).data["requests"]}
        self.assertEqual(set(buddies), {"bob", "nometa"})
        self.assertEqual(buddies["bob"]["firstname"], "Bob")
        self.assertEqual(buddies["bob"]["level_xp_requirement"], 100)
        self.assertIsNone(buddies["nometa"]["level"])
        self.assertEqual(client_for(self.bob).post(reverse("api-fetch-buddy")).data, {"requests": []})

    # #212: friends' phone numbers, ages and sex stay private
    def test_fetch_buddies_hides_personal_details(self):
        self.alice.buddy.add(self.bob)
        bob = self.client.post(reverse("api-fetch-buddy")).data["requests"][0]
        for field in ("phone_number", "age", "sex"):
            self.assertNotIn(field, bob)

    def test_fetch_buddy_by_username(self):
        self.alice.buddy.add(self.bob)
        url = reverse("api-fetch-buddy-by-username")
        self.assertTrue(self.client.post(url, {"buddy_username": "bob"}).data["is_buddy"])
        self.assertFalse(client_for(self.bob).post(url, {"buddy_username": "alice"}).data["is_buddy"])
        self.assertFalse(self.client.post(url, {}).data["is_buddy"])
        self.assertFalse(self.client.post(url, {"buddy_username": "nobody"}).data["is_buddy"])

    # #212: these used to answer logged-out requests
    def test_buddy_lookups_require_login(self):
        Buddy_Request.objects.create(from_user=self.bob, to_user=self.alice)
        self.alice.buddy.add(self.bob)
        for name, data in [("api-fetch-buddy-request", {"user": "alice"}),
                           ("api-fetch-buddy", {"user": "alice"}),
                           ("api-fetch-buddy-by-username", {"username": "alice", "buddy_username": "bob"})]:
            self.assertEqual(client_for().post(reverse(name), data).status_code, 401, name)

    # #212: sending someone else's username used to return their requests and friends
    def test_cannot_read_someone_elses_requests_or_buddies(self):
        carol = make_user("carol")
        Buddy_Request.objects.create(from_user=carol, to_user=self.bob)
        self.bob.buddy.add(carol)
        # Naming someone else in the body is refused outright
        for name, data in [("api-fetch-buddy-request", {"user": "bob"}), ("api-fetch-buddy", {"user": "bob"}),
                           ("api-fetch-buddy-by-username", {"username": "bob", "buddy_username": "carol"})]:
            self.assertEqual(self.client.post(reverse(name), data).status_code, 403, name)

    def test_remove_buddy(self):
        self.alice.buddy.add(self.bob)
        self.bob.buddy.add(self.alice)
        self.assertEqual(self.client.post(reverse("api-remove-buddy"), {"to_remove": "bob"}).status_code, 200)
        self.assertFalse(self.alice.buddy.exists())
        self.assertFalse(self.bob.buddy.exists())
        self.assertEqual(self.client.post(reverse("api-remove-buddy"), {"to_remove": "nobody"}).status_code, 404)

    def test_cannot_send_request_as_someone_else(self):
        carol = make_user("carol")
        client_for(carol).post(reverse("api-send-buddy-request"), {"from": "alice", "to": "bob"})
        self.assertFalse(Buddy_Request.objects.filter(from_user=self.alice).exists())

    def test_cannot_reject_request_for_someone_else(self):
        Buddy_Request.objects.create(from_user=self.bob, to_user=self.alice)
        carol = client_for(make_user("carol"))
        # carol has no request from bob, which currently errors (see test_accept_missing_request_returns_404)
        carol.raise_request_exception = False
        carol.post(reverse("api-reject-buddy-request"), {"from": "bob", "to": "alice"})
        self.assertTrue(Buddy_Request.objects.filter(from_user=self.bob, to_user=self.alice).exists())

    def test_cannot_accept_request_for_someone_else(self):
        Buddy_Request.objects.create(from_user=self.bob, to_user=self.alice)
        client_for().post(reverse("api-accept-buddy-request"), {"from": "bob", "to": "alice"})
        self.assertFalse(self.are_buddies(self.alice, self.bob))

    # Accepting a request that doesn't exist used to raise DoesNotExist (500)
    def test_accept_missing_request_returns_404(self):
        self.client.raise_request_exception = False
        response = self.client.post(reverse("api-accept-buddy-request"), {"from": "bob", "to": "alice"})
        self.assertEqual(response.status_code, 404)

    # get_profile's other cases (strangers, buddies, missing or unknown username) are
    # tested in users/tests.py
    def test_get_profile_shows_your_own_friends_only_quests(self):
        for name, access in [("Public", AccessibleBy.EVERYONE), ("Friends", AccessibleBy.FRIENDS),
                             ("Private", AccessibleBy.PRIVATE)]:
            make_submitted_quest(self.alice, name, access=access)
        response = self.client.post(reverse("api-get-user-profile"), {"username": "alice"})
        self.assertEqual({q["name"] for q in response.data["public_quests"]}, {"Public", "Friends"})

    # A quest shared with everyone is only shown to strangers after staff approve it, but
    # its creator sees it on their own profile straight away
    def test_get_profile_shows_unreviewed_public_quests_only_to_the_creator(self):
        quest = make_submitted_quest(self.alice, "Unreviewed", access=AccessibleBy.EVERYONE)
        stranger = client_for(make_user("stranger"))

        def names(client):
            response = client.post(reverse("api-get-user-profile"), {"username": "alice"})
            return {q["name"] for q in response.data["public_quests"]}

        self.assertEqual(names(self.client), {"Unreviewed"})
        self.assertEqual(names(stranger), set())

        quest.approved = True
        quest.save()
        self.assertEqual(names(stranger), {"Unreviewed"})


class ActiveJourneyTests(ApiTestCase):

    def setUp(self):
        super().setUp()
        self.user = make_user()
        self.client = client_for(self.user)
        self.quests = [make_quest("One"), make_quest("Two")]
        self.journey = make_journey("Calm", quests=self.quests)

    def make_submitted_journey(self, first_order=1):
        journey = SubmittedJourney.objects.create(name="Mine", description="D", email="a@example.invalid",
                                                  user_name="alice", created_by=self.user)
        for order, quest in enumerate(self.quests, start=first_order):
            journey.quests.add(quest)
            SubmittedJourneyQuests.objects.create(journey=journey, quest=quest, order=order)
        return journey

    def test_start_and_drop_builtin_journey(self):
        response = self.client.post(reverse("api-active-journeys", args=[self.journey.id]))
        self.assertEqual(response.data, {"response": "Success"})
        self.assertEqual(list(self.user.active_journeys.all()), [self.journey])
        self.assertEqual(Progress.objects.filter(user=self.user, journey=self.journey, progress=0).count(), 2)

        # Starting again doesn't duplicate progress
        self.client.post(reverse("api-active-journeys", args=[self.journey.id]))
        self.assertEqual(Progress.objects.filter(user=self.user).count(), 2)

        self.client.delete(reverse("api-active-journeys", args=[self.journey.id]))
        self.assertFalse(self.user.active_journeys.exists())

    def test_start_and_drop_submitted_journey(self):
        journey = self.make_submitted_journey()
        self.client.post(reverse("api-active-journeys", args=[journey.id]))
        self.assertEqual(list(self.user.active_subjourneys.all()), [journey])
        self.assertEqual(SubmittedProgress.objects.filter(user=self.user, journey=journey).count(), 2)
        self.client.post(reverse("api-active-journeys", args=[journey.id]))
        self.assertEqual(SubmittedProgress.objects.filter(user=self.user).count(), 2)
        self.client.delete(reverse("api-active-journeys", args=[journey.id]))
        self.assertFalse(self.user.active_subjourneys.exists())

    def test_unknown_journey(self):
        self.assertEqual(self.client.post(reverse("api-active-journeys", args=[999999])).data,
                         {"response": "Failure"})

    def test_get_active_journeys_in_quest_order(self):
        self.user.active_journeys.add(self.journey)
        self.user.active_subjourneys.add(self.make_submitted_journey())
        response = self.client.get(reverse("api-get-active-journeys"))
        self.assertEqual([[q["name"] for q in j["quests"]] for j in response.data], [["One", "Two"], ["One", "Two"]])

    def test_submitted_journey_with_missing_order_skips_quest(self):
        journey = self.make_submitted_journey()
        SubmittedJourneyQuests.objects.filter(journey=journey, order=2).delete()
        self.user.active_subjourneys.add(journey)
        response = self.client.get(reverse("api-get-active-journeys"))
        self.assertEqual([q["name"] for q in response.data[0]["quests"]], ["One"])

    # #131: journeys made in the app number their quests from 0 (CreateNewJourneyView)
    def test_active_user_made_journey_includes_first_quest(self):
        self.user.active_subjourneys.add(self.make_submitted_journey(first_order=0))
        response = self.client.get(reverse("api-get-active-journeys"))
        self.assertEqual([q["name"] for q in response.data[0]["quests"]], ["One", "Two"])

    def test_starting_user_made_journey_keeps_quest_order(self):
        self.quests.append(make_quest("Three"))
        journey = self.make_submitted_journey(first_order=0)
        self.client.post(reverse("api-active-journeys", args=[journey.id]))
        progress = SubmittedProgress.objects.filter(user=self.user, journey=journey).order_by("id")
        self.assertEqual([p.quest.name for p in progress], ["One", "Two", "Three"])

    def test_starting_reordered_builtin_journey_keeps_quest_order(self):
        JourneyQuests.objects.filter(journey=self.journey).update(order=F("order") - 1)
        self.client.post(reverse("api-active-journeys", args=[self.journey.id]))
        progress = Progress.objects.filter(user=self.user, journey=self.journey).order_by("id")
        self.assertEqual([p.quest.name for p in progress], ["One", "Two"])


class PlaylistTests(ApiTestCase):

    def setUp(self):
        super().setUp()
        self.user = make_user()
        self.client = client_for(self.user)
        self.quest = make_quest("Builtin")
        self.mine = make_submitted_quest(self.user, "Mine", is_shared=True)
        self.journey = make_journey("Calm")

    def test_add_and_list_quests(self):
        self.assertIn("Sucess", self.client.post(reverse("api-add-user-quest-to-playlist", args=[self.quest.id])).data)
        self.assertIn("Success", self.client.post(
            reverse("api-add-user-submitted-quest-playlist", args=[self.mine.id])).data)
        playlist = {q["name"]: q for q in self.client.get(reverse("api-get-user-playlist")).data}
        self.assertFalse(playlist["Builtin"]["is_user_quest"])
        self.assertTrue(playlist["Mine"]["is_user_quest"])
        self.assertTrue(playlist["Mine"]["is_shared"])
        self.assertTrue(all(q["is_playlist"] for q in playlist.values()))

    def test_adding_twice(self):
        self.client.post(reverse("api-add-user-quest-to-playlist", args=[self.quest.id]))
        self.assertIn("error", self.client.post(reverse("api-add-user-quest-to-playlist", args=[self.quest.id])).data)
        self.client.post(reverse("api-add-user-submitted-quest-playlist", args=[self.mine.id]))
        self.assertIn("error", self.client.post(
            reverse("api-add-user-submitted-quest-playlist", args=[self.mine.id])).data)
        self.assertEqual(Playlist_Object.objects.count() + User_Playlist_Object.objects.count(), 2)

    def test_adding_missing_quest(self):
        self.assertEqual(self.client.post(reverse("api-add-user-quest-to-playlist", args=[999999])).status_code, 404)

    def delete_quest(self, quest_id, is_user_quest):
        return self.client.delete(reverse("api-delete-playlist-quest", args=[quest_id]),
                                  json.dumps({"is_user_quest": is_user_quest}), content_type="application/json")

    def test_delete_quests(self):
        self.client.post(reverse("api-add-user-quest-to-playlist", args=[self.quest.id]))
        self.client.post(reverse("api-add-user-submitted-quest-playlist", args=[self.mine.id]))
        self.delete_quest(self.quest.id, False)
        self.delete_quest(self.mine.id, True)
        self.assertEqual(Playlist_Object.objects.count() + User_Playlist_Object.objects.count(), 0)

    def test_delete_quest_not_in_playlist(self):
        self.assertIn("error", self.delete_quest(self.quest.id, False).data)

    def test_journey_playlist(self):
        url = reverse("api-add-user-journey-to-playlist", args=[self.journey.id])
        self.assertIn("success", self.client.post(url).data)
        self.assertIn("error", self.client.post(url).data)
        self.assertEqual([j["name"] for j in self.client.get(reverse("api-get-user-journey-playlist")).data],
                         ["Calm"])
        delete_url = reverse("api-delete-playlist-journey", args=[self.journey.id])
        self.assertIn("success", self.client.delete(delete_url).data)
        self.assertIn("error", self.client.delete(delete_url).data)
        self.assertFalse(Journey_Playlist_Object.objects.exists())

    def test_playlist_is_per_user(self):
        self.client.post(reverse("api-add-user-quest-to-playlist", args=[self.quest.id]))
        self.assertEqual(client_for(make_user("bob")).get(reverse("api-get-user-playlist")).data, [])

    def test_requires_login(self):
        self.assertEqual(client_for().get(reverse("api-get-user-playlist")).status_code, 401)


class UserQuestManagementTests(ApiTestCase):

    def setUp(self):
        super().setUp()
        self.alice = make_user("alice")
        self.bob = make_user("bob")
        self.client = client_for(self.alice)

    def test_add_shared_quest_copies_it(self):
        original = make_submitted_quest(self.bob, "Bob's quest", difficulty=4, is_shared=True, access=1)
        self.assertIn("success", self.client.post(reverse("api-add-shared-user-quest", args=[original.id])).data)
        copy = SubmittedQuest.objects.get(user_name="alice")
        self.assertEqual((copy.name, copy.difficulty, copy.created_by, copy.is_shared), ("Bob's quest", 4,
                                                                                          self.alice, True))
        self.assertIn("error", self.client.post(reverse("api-add-shared-user-quest", args=[original.id])).data)

    def test_add_shared_quest_save_error(self):
        original = make_submitted_quest(self.bob, "Bob's quest")
        with mock.patch.object(SubmittedQuest, "save", side_effect=RuntimeError("db down")):
            response = self.client.post(reverse("api-add-shared-user-quest", args=[original.id]))
        self.assertIn("error", response.data)

    def test_delete_own_submitted_quest_and_journey(self):
        quest = make_submitted_quest(self.alice)
        journey = SubmittedJourney.objects.create(name="J", description="D", email="a", user_name="alice")
        self.client.delete(reverse("api-delete-user-submitted-quest", args=[quest.id]))
        self.client.delete(reverse("api-delete-user-submitted-journey", args=[journey.id]))
        self.assertFalse(SubmittedQuest.objects.exists())
        self.assertFalse(SubmittedJourney.objects.exists())

    def test_cannot_delete_someone_elses_quest_or_journey(self):
        quest = make_submitted_quest(self.bob)
        journey = SubmittedJourney.objects.create(name="J", description="D", email="b", user_name="bob")
        self.assertIn("Unsuccessful", self.client.delete(
            reverse("api-delete-user-submitted-quest", args=[quest.id])).data["response"])
        self.assertIn("Unsuccessful", self.client.delete(
            reverse("api-delete-user-submitted-journey", args=[journey.id])).data["response"])
        self.assertTrue(SubmittedQuest.objects.exists())
        self.assertTrue(SubmittedJourney.objects.exists())


class PasswordResetTests(ApiTestCase):

    def setUp(self):
        super().setUp()
        self.user = make_user()

    def test_reset_email_contains_working_link(self):
        response = self.client.post(reverse("api-reset_password"), json.dumps({"email": "alice@example.invalid"}),
                                    content_type="application/json")
        self.assertEqual(response.json(), {"response": "Successful"})
        link = re.search(r"/api/auth/reset/(\S+)/(\S+)/", mail.outbox[0].body)
        self.assertEqual(link.group(1), uid(self.user))
        self.assertTrue(default_token_generator.check_token(self.user, link.group(2)))

    def test_reset_link_points_at_the_server_that_got_the_request(self):
        # The token only works against this server's database, so the link must not point
        # at another deployment. Behind Heroku's router the original request was HTTPS.
        self.client.post(reverse("api-reset_password"), json.dumps({"email": "alice@example.invalid"}),
                         content_type="application/json", HTTP_HOST="thrive-dev.herokuapp.com",
                         HTTP_X_FORWARDED_PROTO="https")
        self.assertIn("https://thrive-dev.herokuapp.com/api/auth/reset/", mail.outbox[0].body)

    def test_unknown_email(self):
        # Unknown emails get the same response as registered ones, so the endpoint can't
        # be used to check who has an account, but no email is sent
        response = self.client.post(reverse("api-reset_password"), json.dumps({"email": "x@example.invalid"}),
                                    content_type="application/json")
        self.assertEqual(response.json(), {"response": "Successful"})
        self.assertEqual(len(mail.outbox), 0)

    def test_get_does_nothing(self):
        self.assertEqual(self.client.get(reverse("api-reset_password")).json(), {"response": "Unsuccessful"})


class DeleteAccountTests(ApiTestCase):

    def setUp(self):
        super().setUp()
        self.user = make_user()
        make_submitted_quest(self.user)
        SubmittedJourney.objects.create(name="J", description="D", email="a", user_name="alice")
        make_submitted_quest(make_user("bob"), "Bob's")

    def assert_deleted(self):
        self.assertFalse(User.objects.filter(username="alice").exists())
        self.assertEqual(list(SubmittedQuest.objects.values_list("name", flat=True)), ["Bob's"])
        self.assertFalse(SubmittedJourney.objects.exists())

    def test_delete_own_account(self):
        self.assertEqual(client_for(self.user).delete(reverse("api-delete-user")).status_code, 200)
        self.assert_deleted()

    def test_delete_page(self):
        self.assertTemplateUsed(self.client.get(reverse("delete-user-page")), "delete_user.html")

    def test_external_delete_by_email_link(self):
        response = self.client.post(reverse("api-external-delete-user"), json.dumps({"username": "alice"}),
                                    content_type="application/json")
        self.assertEqual(response.json(), {"response": "Successful"})
        self.assertTrue(User.objects.filter(username="alice").exists())
        link = re.search(r"/api/auth/delete/(\S+)/(\S+)/", mail.outbox[0].body)
        response = self.client.get(reverse("confirm-delete", args=[link.group(1), link.group(2)]))
        self.assertTemplateUsed(response, "successfully_deleted.html")
        self.assert_deleted()

    def test_external_delete_unknown_user(self):
        response = self.client.post(reverse("api-external-delete-user"), json.dumps({"username": "nobody"}),
                                    content_type="application/json")
        self.assertEqual(response.status_code, 404)

    def test_bad_delete_links(self):
        self.assertTemplateUsed(self.client.get(reverse("confirm-delete", args=[uid(self.user), "bad"])),
                                "expired.html")
        self.assertTemplateUsed(self.client.get(reverse("confirm-delete", args=["bad", "bad"])), "expired.html")
        self.assertTrue(User.objects.filter(username="alice").exists())


class EmailChangeTests(ApiTestCase):

    def setUp(self):
        super().setUp()
        self.user = make_user()
        self.client = client_for(self.user)

    def test_change_email_by_link(self):
        response = self.client.post(reverse("request-email-change"), {"new_email": "new@example.invalid"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(mail.outbox[0].to, ["new@example.invalid"])
        self.assertEqual(UserMeta.objects.get(user=self.user).pending_email, "new@example.invalid")

        link = re.search(r"/confirm-email-change/(\S+)/(\S+)/", mail.outbox[0].body)
        response = self.client.get(reverse("confirm-email-change", args=[link.group(1), link.group(2)]))
        self.assertTemplateUsed(response, "email_change_success.html")
        self.user.refresh_from_db()
        self.assertEqual(self.user.email, "new@example.invalid")
        self.assertEqual(UserMeta.objects.get(user=self.user).pending_email, "")

    def test_request_needs_new_unused_email(self):
        make_user("bob")
        self.assertEqual(self.client.post(reverse("request-email-change"), {}).status_code, 400)
        self.assertEqual(self.client.post(reverse("request-email-change"),
                                          {"new_email": "bob@example.invalid"}).status_code, 400)
        self.assertEqual(len(mail.outbox), 0)

    def test_confirm_without_pending_email_or_with_bad_link(self):
        token = default_token_generator.make_token(self.user)
        self.assertTemplateUsed(self.client.get(reverse("confirm-email-change", args=[uid(self.user), token])),
                                "expired_confirm.html")
        self.assertTemplateUsed(self.client.get(reverse("confirm-email-change", args=[uid(self.user), "bad"])),
                                "expired_confirm.html")
        self.assertTemplateUsed(self.client.get(reverse("confirm-email-change", args=["bad", "bad"])),
                                "expired_confirm.html")
        self.user.refresh_from_db()
        self.assertEqual(self.user.email, "alice@example.invalid")


class ResetMonthlyXpCommandTests(ApiTestCase):

    def run_command(self, *args):
        out = io.StringIO()
        call_command("reset_monthly_xp", *args, stdout=out)
        return out.getvalue()

    def test_resets_users_due_for_reset_and_skips_recent_ones(self):
        never = make_user("never", monthly_xp=50)
        old = make_user("old", monthly_xp=30, last_reset=timezone.now() - timedelta(days=25))
        recent = make_user("recent", monthly_xp=10, last_reset=timezone.now() - timedelta(days=3))

        output = self.run_command()
        self.assertIn("Successfully reset XP for 2 users", output)
        self.assertIn("Skipped 1 users", output)
        for user, monthly, last_month in [(never, 0, 50), (old, 0, 30), (recent, 10, 0)]:
            meta = UserMeta.objects.get(user=user)
            self.assertEqual((meta.monthly_xp, meta.last_month_xp), (monthly, last_month), user.username)

    def test_force_resets_everyone(self):
        make_user("recent", monthly_xp=10, last_reset=timezone.now())
        output = self.run_command("--force")
        self.assertIn("Successfully reset XP for 1 users", output)
        self.assertNotIn("Skipped", output)
        self.assertEqual(UserMeta.objects.get().last_month_xp, 10)


class MatchPhoneNumbersTests(ApiTestCase):
    """Add Friend checks all of a user's contacts in one request (#201)."""

    def setUp(self):
        super().setUp()
        self.me = make_user("me", phone_number="4165550000")
        self.client = client_for(self.me)
        make_user("bob", phone_number="4165551111")
        make_user("carol", phone_number="0412345678")

    def match(self, phone_numbers):
        return self.client.post(reverse("match-phone-numbers"), {"phone_numbers": phone_numbers}, format="json")

    def test_returns_only_numbers_that_have_an_account(self):
        response = self.match(["4165551111", "4165559999", "0412345678"])
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["matches"], {"4165551111": "bob", "0412345678": "carol"})

    def test_matches_formatted_numbers_and_returns_them_as_sent(self):
        response = self.match(["(416) 555-1111", "+1 416", ""])
        self.assertEqual(response.data["matches"], {"(416) 555-1111": "bob"})

    def test_own_number_is_not_a_match(self):
        self.assertEqual(self.match(["4165550000"]).data["matches"], {})

    def test_requires_login(self):
        response = client_for(None).post(reverse("match-phone-numbers"), {"phone_numbers": ["4165551111"]},
                                         format="json")
        self.assertEqual(response.status_code, 401)

    def test_rejects_bad_input(self):
        for body in ({}, {"phone_numbers": "4165551111"}, {"phone_numbers": [4165551111]}):
            response = self.client.post(reverse("match-phone-numbers"), body, format="json")
            self.assertEqual(response.status_code, 400, body)

    def test_rejects_too_many_numbers(self):
        self.assertEqual(self.match(["1"] * 1001).status_code, 400)
        self.assertEqual(self.match(["1"] * 1000).status_code, 200)

    def test_query_count_does_not_grow_with_the_number_of_contacts(self):
        def queries_for(count):
            with CaptureQueriesContext(connection) as queries:
                self.match([f"416555{i:04d}" for i in range(count)])
            return len(queries)
        self.assertEqual(queries_for(5), queries_for(500))
