from exponent_server_sdk import (
    DeviceNotRegisteredError,
    PushClient,
    PushMessage,
    PushServerError,
    PushTicketError,
)
from requests.exceptions import ConnectionError, HTTPError
import rollbar

# Basic arguments. You should extend this function with the push features you
# want to use, or simply pass in a `PushMessage` object.
# Pushes are best-effort: errors are reported to rollbar, never raised, so a
# failed notification can't fail the request (e.g. creating a chat) that sent it.
def send_push_message(token, message, extra=None):
    try:
        response = PushClient().publish(
            PushMessage(to=token,
                        body=message,
                        data=extra))
    except PushServerError as exc:
        # Encountered some likely formatting/validation error.
        rollbar.report_exc_info(
            extra_data={
                'token': token,
                'message': message,
                'extra': extra,
                'errors': exc.errors,
                'response_data': exc.response_data,
            })
        # A failed push should never fail the request that triggered it
        return
    except (ConnectionError, HTTPError) as exc:
        # Encountered some Connection or HTTP error
        rollbar.report_exc_info(
            extra_data={'token': token, 'message': message, 'extra': extra})
        return
    except Exception:
        # Anything else, e.g. a timeout (ReadTimeout isn't a ConnectionError). The caller has
        # usually saved its change already, so raising would report a failure and invite a
        # retry that duplicates it (#168)
        rollbar.report_exc_info(
            extra_data={'token': token, 'message': message, 'extra': extra})
        return

    try:
        # We got a response back, but we don't know whether it's an error yet.
        # This call raises errors so we can handle them with normal exception
        # flows.
        response.validate_response()
    except DeviceNotRegisteredError:
        # The app was uninstalled or the token expired, so stop sending to it
        from django.contrib.auth import get_user_model
        from django.db import transaction
        try:
            # A savepoint, so a failed update can't break a transaction the caller is in
            with transaction.atomic():
                get_user_model().objects.filter(expo_token=token).update(expo_token=None)
        except Exception:
            # Like the other branches: the caller's change is already saved, so a failed
            # cleanup must not reach the view and be reported as a failure (#168)
            rollbar.report_exc_info(
                extra_data={'token': token, 'message': message, 'extra': extra})
    except PushTicketError as exc:
        # Encountered some other per-notification error.
        rollbar.report_exc_info(
            extra_data={
                'token': token,
                'message': message,
                'extra': extra,
                'push_response': exc.push_response._asdict(),
            })
    except Exception:
        # Same as above: never let an unexpected error escape after the push was sent
        rollbar.report_exc_info(
            extra_data={'token': token, 'message': message, 'extra': extra})
