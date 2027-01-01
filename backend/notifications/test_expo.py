"""Tests for sending Expo push notifications (notifications/expo.py).

The test runner already replaces Expo's PushClient with a mock. These tests
patch it again locally so each one can make it fail in a different way without
affecting other tests.

Pushes are best-effort: every failure is reported to rollbar and swallowed, so
callers (most of them views) never fail because a notification did.
"""

from unittest import mock

from django.db import DatabaseError
from django.test import TestCase
from exponent_server_sdk import DeviceNotRegisteredError, PushServerError, PushTicketError
from requests.exceptions import ConnectionError, HTTPError, ReadTimeout

from notifications import expo
from users.models import User


class SendPushMessageTests(TestCase):

    def setUp(self):
        push_client = mock.patch.object(expo, "PushClient")
        self.PushClient = push_client.start()
        self.addCleanup(push_client.stop)
        rollbar = mock.patch.object(expo, "rollbar")
        self.rollbar = rollbar.start()
        self.addCleanup(rollbar.stop)

    @property
    def publish(self):
        return self.PushClient.return_value.publish

    def test_sends_the_message_and_checks_the_response(self):
        expo.send_push_message("ExponentPushToken[abc]", "Hello", extra={"chat": 1})

        message = self.publish.call_args.args[0]
        self.assertEqual((message.to, message.body, message.data), ("ExponentPushToken[abc]", "Hello", {"chat": 1}))
        self.publish.return_value.validate_response.assert_called_once_with()
        self.rollbar.report_exc_info.assert_not_called()

    def test_server_error_is_reported_and_not_raised(self):
        self.publish.side_effect = PushServerError("bad request", mock.Mock(), response_data={"x": 1},
                                                   errors=["invalid"])
        expo.send_push_message("token", "Hello")
        extra = self.rollbar.report_exc_info.call_args.kwargs["extra_data"]
        self.assertEqual((extra["token"], extra["errors"], extra["response_data"]), ("token", ["invalid"], {"x": 1}))

    def test_connection_error_is_reported_and_not_raised(self):
        for error in (ConnectionError("offline"), HTTPError("502")):
            self.publish.side_effect = error
            expo.send_push_message("token", "Hello")
        self.assertEqual(self.rollbar.report_exc_info.call_count, 2)

    def test_ticket_error_is_reported_and_not_raised(self):
        ticket = mock.Mock()
        ticket._asdict.return_value = {"status": "error"}
        self.publish.return_value.validate_response.side_effect = PushTicketError(ticket)
        expo.send_push_message("token", "Hello")
        self.assertEqual(self.rollbar.report_exc_info.call_args.kwargs["extra_data"]["push_response"],
                         {"status": "error"})

    def test_unregistered_device_clears_the_token(self):
        user = User.objects.create_user(username="gone", password="pw", expo_token="ExponentPushToken[old]")
        self.publish.return_value.validate_response.side_effect = DeviceNotRegisteredError(mock.Mock())
        expo.send_push_message("ExponentPushToken[old]", "Hello")
        user.refresh_from_db()
        self.assertIsNone(user.expo_token)

    # #168: anything else that goes wrong must not escape either, or the view that sent
    # the push reports failure after its change was already saved, and a retry duplicates it
    def test_unexpected_send_error_is_reported_and_not_raised(self):
        for error in (ReadTimeout("slow"), ValueError("bad token")):
            self.publish.side_effect = error
            expo.send_push_message("token", "Hello")
        self.assertEqual(self.rollbar.report_exc_info.call_count, 2)

    def test_unexpected_response_error_is_reported_and_not_raised(self):
        self.publish.return_value.validate_response.side_effect = KeyError("status")
        expo.send_push_message("token", "Hello")
        self.rollbar.report_exc_info.assert_called_once()

    # Review on #209: clearing the token is a database update, and if it failed the error
    # escaped to the view, which then reported a saved message or rename as failed (#168)
    def test_failed_token_cleanup_is_reported_and_not_raised(self):
        self.publish.return_value.validate_response.side_effect = DeviceNotRegisteredError(mock.Mock())
        with mock.patch.object(User.objects, "filter") as filtered:
            filtered.return_value.update.side_effect = DatabaseError("connection dropped")
            expo.send_push_message("ExponentPushToken[old]", "Hello")
        self.rollbar.report_exc_info.assert_called_once()
