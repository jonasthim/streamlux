"""Authorize a public Twitch client in the user's browser."""

from .oauth_loopback import LoopbackLogin
from .twitch import AUTH_ORIGIN, valid_client_id, valid_token, validated_session

CALLBACK_PORT = 17563
CALLBACK_PATH = "/twitch/callback"


class TwitchLogin(LoopbackLogin):
    def __init__(self, client, client_id, done, *, scopes=()):
        if not valid_client_id(client_id):
            raise ValueError("Enter your Twitch public client ID")
        super().__init__(client, client_id, done, service="Twitch", authorize_url=f"{AUTH_ORIGIN}/oauth2/authorize",
                         port=CALLBACK_PORT, path=CALLBACK_PATH, scopes=scopes)

    def token_received(self, data, status, error):
        if error:
            self.finish(None, error)
            return
        access, refresh = data.get("access_token"), data.get("refresh_token")
        if not all(valid_token(value) for value in (access, refresh)):
            self.finish(None, "Twitch returned invalid account credentials")
            return

        def verify(data, status, error):
            session = None
            if not error:
                try:
                    session = validated_session(self.client_id, access, refresh, data)
                except (TypeError, ValueError):
                    error = "Twitch could not validate the current account"
            self.finish(session, error)

        self.client.validate(access, self.cancellable, verify)
