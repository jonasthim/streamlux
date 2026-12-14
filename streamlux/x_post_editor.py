"""GTK fields for X posting and its account connection."""

from gi.repository import Gtk

from .classic_layout import CLASSIC_X_POST
from .x_post import (
    REDIRECT_URI,
    X_ACCOUNT,
    X_COMPOSE,
    X_POST_ACTIONS,
    X_PUBLISH,
    XLogin,
    compose_url,
    post_text,
    valid_account_id,
)


class XPostField(Gtk.Box):
    def __init__(self, account, binding):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.account = account
        self.selected = binding.settings.get(X_ACCOUNT, "") if binding.kind == X_PUBLISH else ""
        draft = ""
        if binding.kind in X_POST_ACTIONS:
            draft = binding.value
        elif binding.kind == "unavailable" and binding.value == CLASSIC_X_POST:
            draft = binding.settings.get("msg", "")
        self.append(Gtk.Label(label="Post text", xalign=0, css_classes=["field-label"]))
        self.text = Gtk.TextView(wrap_mode=Gtk.WrapMode.WORD_CHAR, top_margin=6, bottom_margin=6,
                                 left_margin=8, right_margin=8)
        self.text.update_property([Gtk.AccessibleProperty.LABEL], ["Post text"])
        if isinstance(draft, str):
            self.text.get_buffer().set_text(draft)
        self.append(Gtk.ScrolledWindow(child=self.text, min_content_height=90,
                                       hscrollbar_policy=Gtk.PolicyType.NEVER))
        self.account_label = Gtk.Label(xalign=0, wrap=True, css_classes=["muted"])
        self.choose = Gtk.Button(css_classes=["quiet"], halign=Gtk.Align.START)
        self.choose.connect("clicked", self.select_account)
        self.append(self.account_label)
        self.append(self.choose)
        self.kind = ""
        self.connect("map", lambda _: self.refresh_account())

    def show_kind(self, kind):
        self.kind = kind
        self.set_visible(kind in X_POST_ACTIONS)
        self.refresh_account()

    def refresh_account(self):
        publish = self.kind == X_PUBLISH
        current = self.account.session
        self.account_label.set_visible(publish)
        self.choose.set_visible(bool(publish and current and current.account_id != self.selected))
        if current:
            handle = f"@{current.username}"
            self.choose.set_label(f"Publish as {handle}")
            self.account_label.set_label(f"This key publishes as {handle}" if current.account_id == self.selected
                                         else "Choose the connected account for this action.")
        else:
            self.account_label.set_label("Connect an X account in Settings to publish from Streamlux.")

    def select_account(self, _button):
        if current := self.account.session:
            self.selected = current.account_id
            self.refresh_account()

    def read(self, kind, *, validate=False):
        buffer = self.text.get_buffer()
        text = buffer.get_text(buffer.get_start_iter(), buffer.get_end_iter(), True)
        if kind == X_COMPOSE:
            if validate:
                compose_url(text)
            return text, {}
        if validate:
            post_text(text)
            if not valid_account_id(self.selected):
                raise ValueError("Choose the X account for this action")
        return text, {X_ACCOUNT: self.selected}


class XSettingsCard(Gtk.Box):
    def __init__(self, account):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=12, css_classes=["settings-card"])
        self.account = account
        self.login = None
        self.append(Gtk.Label(label="X", xalign=0, css_classes=["section-title"]))
        self.append(Gtk.LinkButton(uri="https://console.x.com/", label="Register an X Native App"))
        self.append(Gtk.Label(label="OAuth redirect URL", xalign=0, css_classes=["field-label"]))
        redirect = Gtk.Entry(text=REDIRECT_URI, editable=False)
        redirect.update_property([Gtk.AccessibleProperty.LABEL], ["X OAuth redirect URL"])
        self.append(redirect)
        self.append(Gtk.Label(label="X OAuth 2.0 client ID", xalign=0, css_classes=["field-label"]))
        self.client_id = Gtk.Entry(text=account.session.client_id if account.session else "")
        self.client_id.update_property([Gtk.AccessibleProperty.LABEL], ["X OAuth 2.0 client ID"])
        self.append(self.client_id)
        controls = Gtk.Box(spacing=8)
        self.append(controls)
        self.connect_button = Gtk.Button(label="Connect X", css_classes=["quiet"])
        self.disconnect = Gtk.Button(label="Disconnect X", css_classes=["quiet"])
        self.cancel = Gtk.Button(label="Cancel sign-in", css_classes=["quiet"], visible=False)
        self.connect_button.connect("clicked", self.start_login)
        self.disconnect.connect("clicked", self.disconnect_account)
        self.cancel.connect("clicked", lambda _: self.close_login())
        for control in (self.connect_button, self.disconnect, self.cancel):
            controls.append(control)
        self.link = Gtk.LinkButton(label="Open X sign-in", visible=False)
        self.append(self.link)
        self.status = Gtk.Label(xalign=0, wrap=True, css_classes=["subtle"])
        self.append(self.status)
        self.update_status()

    def update_status(self, error=None):
        session = self.account.session
        self.status.set_text(error or self.account.error or (f"Connected as @{session.username}" if session else ""))
        self.disconnect.set_sensitive(self.login is None and session is not None)

    def start_login(self, _button):
        try:
            self.login = XLogin(self.account.client, self.client_id.get_text().strip(), self.login_finished)
        except ValueError as error:
            self.update_status(str(error))
            return
        self.link.set_uri(self.login.url)
        self.set_login_visible(True)
        self.disconnect.set_sensitive(False)
        self.status.set_text("Complete X sign-in in your browser")

    def set_login_visible(self, visible):
        self.client_id.set_sensitive(not visible)
        self.connect_button.set_sensitive(not visible)
        self.cancel.set_visible(visible)
        self.link.set_visible(visible)
        if not visible:
            self.link.set_uri("")

    def login_finished(self, session, error):
        self.login = None
        if session is not None:
            try:
                self.account.connect(session)
            except OSError:
                error = "Could not save your X account"
        self.set_login_visible(False)
        self.update_status(error)

    def disconnect_account(self, _button):
        try:
            self.account.connect(None)
        except OSError:
            self.update_status("Could not clear the local X account settings")
            return
        self.update_status("X account disconnected from Streamlux")

    def close_login(self):
        if self.login is not None:
            self.login.close()
            self.login = None
        self.set_login_visible(False)
        self.update_status()
