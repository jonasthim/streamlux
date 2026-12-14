"""Read current Twitch chat settings for visible moderation keys."""

import re
from time import time

from .action_status import TwitchStatus
from .twitch import BATCH_SIZE, Gio, GLib, channel_login
from .twitch_chat import MODE_FIELDS, chat_settings, response_item
from .twitch_compat import TWITCH_SLOW, TWITCH_SUBSCRIBERS

POLL_SECONDS = 10
MODE_STATUS = {
    TWITCH_SLOW: (TwitchStatus.SLOW_OFF, TwitchStatus.SLOW_ON),
    TWITCH_SUBSCRIBERS: (TwitchStatus.SUBSCRIBERS_OFF, TwitchStatus.SUBSCRIBERS_ON),
}


def moderation_channel(binding):
    if binding is not None and binding.kind in MODE_FIELDS:
        try:
            chat_settings(binding.kind, binding.settings)
            return channel_login(binding.value)
        except ValueError:
            pass


class TwitchModeration:
    def __init__(self, monitor, changed):
        self.monitor = monitor
        self.changed = changed
        self.channels = set()
        self.readings = {}
        self.account = None
        self.pending = None
        self.source = None

    def status(self, binding):
        if binding is not None and binding.kind in MODE_FIELDS:
            login = moderation_channel(binding)
            if login == "" and self.account:
                login = self.account[1]
            return self.readings.get((login, binding.kind), TwitchStatus.UNAVAILABLE)

    def names(self):
        return {login or self.account[1] for login in self.channels} if self.account else set()

    def account_changed(self):
        monitor = self.monitor
        session = monitor.session
        account = None
        if session is not None and monitor.validated_at is not None and session.expires_at > time():
            account = (monitor.account_revision, session.login)
        if account != self.account:
            self.account = account
            self.cancel()
            self.publish({})
            self.refresh()

    def watch(self, channels):
        if channels == self.channels:
            return
        self.channels = set(channels)
        self.cancel()
        names = self.names()
        self.publish({key: reading for key, reading in self.readings.items() if key[0] in names})
        if self.channels:
            if self.source is None:
                self.source = GLib.timeout_add_seconds(POLL_SECONDS, self.tick)
            self.tick()
        else:
            self.close()

    def tick(self):
        self.account_changed()
        self.refresh()
        return GLib.SOURCE_CONTINUE

    def refresh(self):
        names = self.names()
        if not names or self.pending is not None:
            return
        monitor = self.monitor
        session = monitor.session
        revision = self.account[0]
        request = self.pending = Gio.Cancellable.new()
        targets = {session.login: session.account_id} if session.login in names else {}
        other_names = sorted(names - {session.login})
        readings = {}

        def send(path, params, receive):
            def received(document, status, error):
                if request is not self.pending or revision != monitor.account_revision:
                    return
                if status in {401, 429}:
                    self.pending = None
                    self.publish({})
                    if status == 401:
                        monitor.recheck()
                else:
                    receive(document if not error else {})

            monitor.client.helix(session, path, request, received, params=params)

        def fetch_users(start):
            batch = other_names[start:start + BATCH_SIZE]
            if not batch:
                fetch_modes(iter(sorted(targets.items())))
                return

            def received(document):
                items = document.get("data")
                if isinstance(items, list):
                    for item in items:
                        if isinstance(item, dict):
                            login, target = item.get("login"), item.get("id")
                            if login in batch and isinstance(target, str) and re.fullmatch(r"[0-9]{1,32}", target):
                                targets[login] = target
                fetch_users(start + len(batch))

            send("users", [("login", login) for login in batch], received)

        def fetch_modes(remaining):
            pair = next(remaining, None)
            if pair is None:
                self.pending = None
                self.publish(readings)
                return
            login, target = pair

            def received(document):
                try:
                    item = response_item(document)
                except ValueError:
                    item = {}
                if item.get("broadcaster_id") == target:
                    for kind, field in MODE_FIELDS.items():
                        enabled = item.get(field)
                        if type(enabled) is bool:
                            readings[login, kind] = MODE_STATUS[kind][enabled]
                fetch_modes(remaining)

            send("chat/settings", {"broadcaster_id": target}, received)

        fetch_users(0)

    def confirmed(self, login, kind, enabled):
        if login in self.names():
            # A read started before the PATCH can contain the previous setting.
            self.cancel()
            self.publish({**self.readings, (login, kind): MODE_STATUS[kind][enabled]})

    def publish(self, readings):
        if readings != self.readings:
            self.readings = readings
            self.changed()

    def cancel(self):
        if self.pending is not None:
            self.pending.cancel()
            self.pending = None

    def close(self):
        self.cancel()
        if self.source is not None:
            GLib.source_remove(self.source)
            self.source = None
