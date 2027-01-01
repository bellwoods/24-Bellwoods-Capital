"""Tests for how long login tokens last: logout, expiry, password changes and login rate limits."""

from datetime import timedelta

from django.urls import reverse
from django.utils import timezone
from rest_framework.authtoken.models import Token

from HappinessAppApi.test_helpers import ApiTestCase, PASSWORD, client_for, make_user
from users.authentication import TOKEN_IDLE_LIFETIME
from users.views import LOGIN_IP_MAX_FAILURES, LOGIN_USER_MAX_FAILURES, REGISTER_IP_MAX_REQUESTS


def with_token(token):
    """A client that sends token the way the app does."""
    client = client_for()
    client.credentials(HTTP_AUTHORIZATION="Token " + token.key)
    return client


def age_token(token, by):
    Token.objects.filter(pk=token.pk).update(created=timezone.now() - by)
    token.refresh_from_db()


class LogoutTests(ApiTestCase):

    def setUp(self):
        super().setUp()
        self.user = make_user()
        self.token = Token.objects.get(user=self.user)

    def test_logout_stops_the_token_working(self):
        client = with_token(self.token)
        self.assertEqual(client.post(reverse("api-user-logout")).status_code, 200)
        self.assertFalse(Token.objects.filter(user=self.user).exists())
        self.assertEqual(client.get(reverse("api-user-is-valid-token")).status_code, 401)

    def test_logout_requires_login(self):
        self.assertEqual(client_for().post(reverse("api-user-logout")).status_code, 401)

    def test_logging_in_again_after_logout_gives_a_new_token(self):
        with_token(self.token).post(reverse("api-user-logout"))
        response = client_for().post(reverse("api-user-login"), {"username": "alice", "password": PASSWORD})
        self.assertEqual(response.status_code, 200)
        self.assertNotEqual(response.data["token"], self.token.key)


class TokenExpiryTests(ApiTestCase):

    def setUp(self):
        super().setUp()
        self.user = make_user()
        self.token = Token.objects.get(user=self.user)

    def test_token_unused_for_too_long_stops_working(self):
        age_token(self.token, TOKEN_IDLE_LIFETIME + timedelta(minutes=1))
        response = with_token(self.token).get(reverse("api-user-is-valid-token"))
        self.assertEqual(response.status_code, 401)
        self.assertFalse(Token.objects.filter(pk=self.token.pk).exists())

    def test_using_a_token_keeps_it_alive(self):
        age_token(self.token, timedelta(days=20))
        self.assertEqual(with_token(self.token).get(reverse("api-user-is-valid-token")).status_code, 200)
        self.token.refresh_from_db()
        self.assertLess(timezone.now() - self.token.created, timedelta(minutes=1))

    def test_token_used_recently_is_not_saved_on_every_request(self):
        age_token(self.token, timedelta(hours=1))
        before = self.token.created
        with_token(self.token).get(reverse("api-user-is-valid-token"))
        self.token.refresh_from_db()
        self.assertEqual(self.token.created, before)

    def test_login_replaces_an_expired_token(self):
        age_token(self.token, TOKEN_IDLE_LIFETIME + timedelta(minutes=1))
        response = client_for().post(reverse("api-user-login"), {"username": "alice", "password": PASSWORD})
        self.assertNotEqual(response.data["token"], self.token.key)
        new_token = Token.objects.get(user=self.user)
        self.assertEqual(with_token(new_token).get(reverse("api-user-is-valid-token")).status_code, 200)


class PasswordChangeTests(ApiTestCase):

    def setUp(self):
        super().setUp()
        self.user = make_user()
        self.token = Token.objects.get(user=self.user)

    def test_changing_password_logs_out_everywhere(self):
        self.user.set_password("New-pass-456")
        self.user.save()
        self.assertFalse(Token.objects.filter(user=self.user).exists())
        self.assertEqual(with_token(self.token).get(reverse("api-user-is-valid-token")).status_code, 401)

    def test_saving_other_fields_keeps_the_login(self):
        self.user.expo_token = "ExponentPushToken[x]"
        self.user.save()
        self.assertTrue(Token.objects.filter(pk=self.token.pk).exists())


class LoginRateLimitTests(ApiTestCase):

    def setUp(self):
        super().setUp()
        self.user = make_user()

    def login(self, password, username="alice", ip="10.0.0.1"):
        return client_for().post(reverse("api-user-login"), {"username": username, "password": password},
                                 HTTP_X_FORWARDED_FOR=ip)

    def test_too_many_wrong_passwords_for_one_account(self):
        # Spread over many IPs, so only the per-username limit applies
        for i in range(LOGIN_USER_MAX_FAILURES):
            self.assertEqual(self.login("wrong", ip=f"10.0.1.{i}").status_code, 400)
        response = self.login(PASSWORD, ip="10.0.2.1")
        self.assertEqual(response.status_code, 429)
        self.assertEqual(response.json()["response"], "RateLimited")

    def test_too_many_failures_from_one_ip(self):
        # Different usernames, so only the per-IP limit applies
        for i in range(LOGIN_IP_MAX_FAILURES):
            self.login("wrong", username=f"nobody{i}")
        self.assertEqual(self.login(PASSWORD).status_code, 429)
        # Other people can still log in
        self.assertEqual(self.login(PASSWORD, ip="10.0.9.9").status_code, 200)

    def test_successful_logins_are_not_limited(self):
        for _ in range(LOGIN_USER_MAX_FAILURES + 1):
            self.assertEqual(self.login(PASSWORD).status_code, 200)


class RegisterRateLimitTests(ApiTestCase):

    def test_too_many_registrations_from_one_ip(self):
        def register(i):
            return client_for().post(reverse("api-user-register"), {"username": f"user{i}"},
                                     HTTP_X_FORWARDED_FOR="10.0.0.1")

        for i in range(REGISTER_IP_MAX_REQUESTS):
            self.assertNotEqual(register(i).status_code, 429)
        self.assertEqual(register(REGISTER_IP_MAX_REQUESTS).status_code, 429)
