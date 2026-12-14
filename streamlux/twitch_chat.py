"""Send a Twitch message or toggle a channel's current chat settings."""

import re
from time import time

from .twitch import Gio, channel_login
from .twitch_compat import TWITCH_SLOW, TWITCH_SUBSCRIBERS

TWITCH_MESSAGE = "twitch_message"
TWITCH_CHAT_ACTIONS = (TWITCH_MESSAGE, TWITCH_SLOW, TWITCH_SUBSCRIBERS)
SEND_SCOPE = "user:write:chat"
MODERATE_SCOPE = "moderator:manage:chat_settings"
CHAT_PERMISSIONS = {
    SEND_SCOPE: "Send chat messages",
    MODERATE_SCOPE: "Change slow and subscriber-only chat",
}
MESSAGE_SETTING = "twitch_message"
SLOW_SETTING = "twitch_slow_seconds"
MODE_FIELDS = {TWITCH_SLOW: "slow_mode", TWITCH_SUBSCRIBERS: "subscriber_mode"}


def chat_settings(kind, settings):
    if kind == TWITCH_MESSAGE:
        message = settings.get(MESSAGE_SETTING)
        if (not isinstance(message, str) or not message.strip() or len(message) > 500
                or any(char in message for char in "\x00\r\n")):
            raise ValueError("Enter a single Twitch chat message of 1–500 characters")
        return {MESSAGE_SETTING: message}
    if kind == TWITCH_SLOW:
        seconds = settings.get(SLOW_SETTING)
        if type(seconds) is not int or not 3 <= seconds <= 120:
            raise ValueError("Choose a slow chat delay of 3–120 seconds")
        return {SLOW_SETTING: seconds}
    return {}


def response_item(document):
    items = document.get("data")
    if not isinstance(items, list) or len(items) != 1 or not isinstance(items[0], dict):
        raise ValueError("Twitch returned an unexpected response")
    return items[0]


class TwitchChatRequest:
    def __init__(self, owner, binding, callback):
        self.owner = owner
        self.kind = binding.kind
        self.channel = channel_login(binding.value)
        self.settings = chat_settings(binding.kind, binding.settings)
        self.callback = callback
        self.cancellable = Gio.Cancellable.new()
        self.revision = owner.monitor.account_revision
        self.scope = SEND_SCOPE if self.kind == TWITCH_MESSAGE else MODERATE_SCOPE
        self.field = MODE_FIELDS.get(self.kind)
        self.target = None

    def session(self):
        monitor = self.owner.monitor
        session = monitor.session
        if session is None or self.revision != monitor.account_revision:
            raise ValueError("Connect your Twitch account in Settings")
        if monitor.validated_at is None or session.expires_at <= time():
            monitor.recheck()
            raise ValueError("Twitch is checking your sign-in. Try again shortly")
        if self.scope not in session.scopes:
            raise ValueError(f"Reconnect Twitch in Settings with “{CHAT_PERMISSIONS[self.scope]}” enabled")
        return session

    def start(self):
        session = self.session()
        if self.channel and self.channel != session.login:
            self.request("users", self.channel_received, params={"login": self.channel})
        else:
            self.channel = session.login
            self.run_for(session.account_id)

    def request(self, path, follow, *, method="GET", **options):
        session = self.session()

        def received(document, status, error):
            if self.owner.active is not self:
                return
            if self.revision != self.owner.monitor.account_revision:
                self.finish(None, "The Twitch account changed")
                return
            if status == 401:
                self.owner.monitor.recheck()
            if error:
                if method != "GET" and (status == 0 or status == 200 or status >= 500):
                    error = f"Twitch did not confirm the action. {error}"
                self.finish(None, error)
                return
            try:
                follow(response_item(document))
            except ValueError as invalid:
                self.finish(None, str(invalid))

        self.owner.monitor.client.helix(session, path, self.cancellable, received, method=method, **options)

    def channel_received(self, item):
        target = item.get("id")
        if item.get("login") != self.channel or not isinstance(target, str) or not re.fullmatch(r"[0-9]{1,32}", target):
            raise ValueError("Twitch could not find the requested channel")
        self.run_for(target)

    def run_for(self, target):
        self.target = target
        if self.kind == TWITCH_MESSAGE:
            self.request("chat/messages", self.message_received, method="POST", body={
                "broadcaster_id": target,
                "sender_id": self.session().account_id,
                "message": self.settings[MESSAGE_SETTING],
            })
        else:
            self.request("chat/settings", self.settings_received, params={"broadcaster_id": target})

    def message_received(self, item):
        if item.get("is_sent") is False:
            raise ValueError("Twitch did not deliver the chat message")
        message_id = item.get("message_id")
        if item.get("is_sent") is not True or not isinstance(message_id, str) or not message_id:
            raise ValueError("Twitch did not confirm chat message delivery")
        self.finish(f"Twitch chat message sent to {self.channel}", None)

    def settings_received(self, item):
        enabled = item.get(self.field)
        if item.get("broadcaster_id") != self.target or type(enabled) is not bool:
            raise ValueError("Twitch returned unexpected chat settings")
        changes = {self.field: not enabled}
        if self.kind == TWITCH_SLOW and not enabled:
            changes["slow_mode_wait_time"] = self.settings[SLOW_SETTING]

        def changed(updated):
            if (updated.get("broadcaster_id") != self.target
                    or updated.get(self.field) is not changes[self.field]
                    or ("slow_mode_wait_time" in changes
                        and updated.get("slow_mode_wait_time") != changes["slow_mode_wait_time"])):
                raise ValueError("Twitch did not confirm the new chat settings")
            setting = "Slow chat" if self.kind == TWITCH_SLOW else "Subscriber-only chat"
            state = "off" if enabled else "on"
            if self.owner.confirmed is not None:
                self.owner.confirmed(self.channel, self.kind, not enabled)
            self.finish(f"{setting} is {state} in {self.channel}", None)

        self.request("chat/settings", changed, method="PATCH", params={
            "broadcaster_id": self.target, "moderator_id": self.session().account_id,
        }, body=changes)

    def finish(self, result, error):
        callback = self.callback
        self.cancel()
        if callback is not None:
            callback(result, error)

    def cancel(self):
        self.cancellable.cancel()
        self.callback = None
        if self.owner.active is self:
            self.owner.active = None


class TwitchChat:
    def __init__(self, monitor, confirmed=None):
        self.monitor = monitor
        self.confirmed = confirmed
        self.active = None

    def run(self, binding, callback):
        if self.active is not None:
            raise ValueError("Wait for the current Twitch chat action to finish")
        request = TwitchChatRequest(self, binding, callback)
        self.active = request
        try:
            request.start()
        except ValueError:
            request.cancel()
            raise
        return request

    def close(self):
        if self.active is not None:
            self.active.cancel()
