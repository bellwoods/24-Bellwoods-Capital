"""Test runner that keeps the test suite away from real external services.

The settings use Cloudinary for uploaded files, Expo for push notifications and
OpenAI for the chatbot and AI quests. A test that reached any of them would
upload files, push notifications to real devices or spend API credits, so this
runner replaces all three for the whole run:

- Uploaded files are written to a temporary folder instead of Cloudinary.
- Expo's PushClient is a mock. Tests can check what would have been sent with
  ``notifications.expo.PushClient.return_value.publish``.
- Any OpenAI call raises ``RuntimeError`` unless the test patches it itself,
  e.g. ``mock.patch.object(client, 'responses')``.

Email is already safe: Django's test runner swaps in an in-memory backend, and
sent emails can be read from ``django.core.mail.outbox``.
"""

import shutil
import tempfile
from unittest import mock

from django.test.runner import DiscoverRunner
from django.test.utils import override_settings


def _unmocked_openai_call(*args, **kwargs):
    raise RuntimeError("Tests must not call OpenAI. Patch chatbot.services.clients.client in the test.")


class SafeTestRunner(DiscoverRunner):

    def setup_test_environment(self, **kwargs):
        super().setup_test_environment(**kwargs)

        from chatbot.services.clients import client

        self._media_root = tempfile.mkdtemp(prefix="thrive-test-media-")
        self._patches = [
            override_settings(
                DEFAULT_FILE_STORAGE='django.core.files.storage.FileSystemStorage',
                MEDIA_ROOT=self._media_root,
            ),
            mock.patch('notifications.expo.PushClient'),
            mock.patch.object(client, 'responses', mock.Mock(**{
                'create.side_effect': _unmocked_openai_call,
                'parse.side_effect': _unmocked_openai_call,
            })),
            mock.patch.object(client, 'images', mock.Mock(**{
                'generate.side_effect': _unmocked_openai_call,
            })),
        ]
        for patch in self._patches:
            patch.enable() if isinstance(patch, override_settings) else patch.start()

    def teardown_test_environment(self, **kwargs):
        for patch in reversed(self._patches):
            patch.disable() if isinstance(patch, override_settings) else patch.stop()
        shutil.rmtree(self._media_root, ignore_errors=True)
        super().teardown_test_environment(**kwargs)

    def suite_result(self, suite, result, **kwargs):
        # Django 3.0 ignores unexpected successes. Counting them makes a fixed
        # known bug fail the run, so its @expectedFailure gets removed
        return super().suite_result(suite, result, **kwargs) + len(result.unexpectedSuccesses)
