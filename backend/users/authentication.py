from datetime import timedelta

from django.utils import timezone
from rest_framework.authentication import TokenAuthentication
from rest_framework.authtoken.models import Token
from rest_framework.exceptions import AuthenticationFailed

# A login token stops working after this long without being used
TOKEN_IDLE_LIFETIME = timedelta(days=30)
# How often a token's last use is saved, so not every request writes to the database
TOKEN_TOUCH_INTERVAL = timedelta(days=1)


def token_expired(token):
    return timezone.now() - token.created > TOKEN_IDLE_LIFETIME


class ExpiringTokenAuthentication(TokenAuthentication):
    """TokenAuthentication where a token expires after 30 days without use.

    DRF's Token only has a `created` field, so it's used as "last used": it moves
    forward (at most once a day) whenever the token is used. Active users stay
    logged in, and a token from a lost or abandoned phone stops working.
    """

    def authenticate_credentials(self, key):
        user, token = super().authenticate_credentials(key)

        if token_expired(token):
            token.delete()
            raise AuthenticationFailed("Your login has expired. Please log in again.")

        now = timezone.now()
        if now - token.created > TOKEN_TOUCH_INTERVAL:
            Token.objects.filter(pk=token.pk).update(created=now)
        return user, token
